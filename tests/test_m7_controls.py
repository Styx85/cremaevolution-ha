"""Settings selects, the profile select and the custom-amount brew service."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cremalink_ha.const import DOMAIN
from custom_components.cremalink_ha.services import custom_beverages
from tests.conftest import V2_DATA
from tests.fakes.fake_machine import FakeMachine

# lodzen's Soul captures (anonymised names), same as in aioecam's tests
D034_PROFILES_1_3 = (
    "0Eek8AEDAEEAbABpAGMAZQAAAAAAAAAAAAAQAEIAbwBiAAAAAAAAAAAAAAAAAAAF"
    "AFAAcgBvAGYAaQBsACAAMwAAAAAJAKhz"
)
D039_RECIPE_ESPRESSO_P1 = "0BSm8AEBCAABACgbAQIEBAAZAaPq"


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, version=2, title="Soul", data=V2_DATA, unique_id=V2_DATA["dsn"])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _select(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("select", DOMAIN, f"{entry.entry_id}_{suffix}")
    assert entity_id, suffix
    return entity_id


async def _eventually(check: Callable[[], bool], timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.05)


async def _power_on(hass: HomeAssistant, entry: MockConfigEntry, machine: FakeMachine) -> None:
    switch = er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{entry.entry_id}_power")
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    await _eventually(lambda: machine.status == 7)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_setting_selects_read_and_write(hass: HomeAssistant, machine: FakeMachine) -> None:
    entry = await _setup(hass)
    auto_off = _select(hass, entry, "setting_auto_off")
    hardness = _select(hass, entry, "setting_water_hardness")
    await _eventually(lambda: hass.states.get(auto_off).state == "1_h")
    assert hass.states.get(hardness).state == "level_2"
    # settings are writable in standby; aioecam announces the session and reads back
    await hass.services.async_call(
        "select", "select_option", {"entity_id": auto_off, "option": "30_min"}, blocking=True
    )
    assert machine.settings[0x3E] == 1
    assert hass.states.get(auto_off).state == "30_min"


async def test_setting_select_unconfirmed_value_is_unknown(
    hass: HomeAssistant, machine: FakeMachine
) -> None:
    machine.settings[0x3E] = 4  # "3 h" only in the app's non-Wi-Fi branch: not offered
    entry = await _setup(hass)
    auto_off = _select(hass, entry, "setting_auto_off")
    await _eventually(lambda: hass.states.get(auto_off).attributes.get("raw_value") == 4)
    state = hass.states.get(auto_off)
    assert state.state == "unknown"
    assert "4" not in state.attributes["options"]


async def test_setting_auto_off_3_h(hass: HomeAssistant, machine: FakeMachine) -> None:
    # Measured 2026-10-20: 3 h set at the display reads back as raw 3.
    machine.settings[0x3E] = 3
    entry = await _setup(hass)
    auto_off = _select(hass, entry, "setting_auto_off")
    await _eventually(lambda: hass.states.get(auto_off).state == "3_h")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": auto_off, "option": "15_min"}, blocking=True
    )
    assert machine.settings[0x3E] == 0


async def test_settings_poll_faster_while_awake(hass: HomeAssistant, machine: FakeMachine) -> None:
    from custom_components.cremalink_ha.settings_coordinator import (
        SETTINGS_INTERVAL_AWAKE,
        SETTINGS_INTERVAL_STANDBY,
    )

    entry = await _setup(hass)
    settings = entry.runtime_data.settings_coordinator
    await settings.async_refresh()
    assert settings.update_interval == SETTINGS_INTERVAL_STANDBY
    await _power_on(hass, entry, machine)
    await settings.async_refresh()
    assert settings.update_interval == SETTINGS_INTERVAL_AWAKE
    machine.settings[0x3E] = 1  # changed at the display
    await settings.async_refresh()
    await hass.async_block_till_done()
    # Just woke up: the read waits until the machine has been quiet for a while.
    assert settings.settle_reads_skipped >= 1
    assert hass.states.get(_select(hass, entry, "setting_auto_off")).state != "30_min"
    entry.runtime_data.coordinator._active_at = None  # SETTLE_SECONDS later
    await settings.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(_select(hass, entry, "setting_auto_off")).state == "30_min"


async def test_profile_select_needs_awake_machine(hass: HomeAssistant, machine: FakeMachine) -> None:
    machine.profile_names_value = D034_PROFILES_1_3
    entry = await _setup(hass)
    profile = _select(hass, entry, "profile")
    assert hass.states.get(profile).state == "unknown"
    with pytest.raises(HomeAssistantError, match="Switch the machine on"):
        await hass.services.async_call(
            "select", "select_option", {"entity_id": profile, "option": "2"}, blocking=True
        )
    assert machine.profile == 1 and not any(f.opcode == 0xA9 for f in machine.received)

    await _power_on(hass, entry, machine)
    # names are only answered while awake, so they appear after waking
    await _eventually(lambda: "2: Bob" in hass.states.get(profile).attributes["options"])
    await hass.services.async_call(
        "select", "select_option", {"entity_id": profile, "option": "2: Bob"}, blocking=True
    )
    assert machine.profile == 2
    state = hass.states.get(profile)
    assert state.state == "2: Bob" and state.attributes["slot"] == 2


def _device_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def test_brew_custom_sends_only_the_changed_amount(
    hass: HomeAssistant, machine: FakeMachine
) -> None:
    machine.recipes[(1, 1)] = D039_RECIPE_ESPRESSO_P1
    entry = await _setup(hass)
    await _power_on(hass, entry, machine)
    machine.step = 1.5  # a brew must outlast aioecam's 3 s confirmation poll
    await hass.services.async_call(
        DOMAIN,
        "brew_custom",
        {"device_id": _device_id(hass, entry), "beverage": "espresso", "coffee_ml": 30},
        blocking=True,
    )
    sent = [f for f in machine.received if f.opcode == 0x83][-1]
    # coffee 30 ml (0x001e), everything else as the machine's own recipe
    assert sent.payload.hex() == "0101" + "01001e" + "1b01" + "0204" + "0400" + "06"


async def test_brew_custom_refuses_invalid_requests(hass: HomeAssistant, machine: FakeMachine) -> None:
    machine.recipes[(1, 1)] = D039_RECIPE_ESPRESSO_P1
    entry = await _setup(hass)
    device_id = _device_id(hass, entry)

    with pytest.raises(ServiceValidationError, match="cannot be brewed"):
        await hass.services.async_call(
            DOMAIN, "brew_custom", {"device_id": device_id, "beverage": "doppio_plus"}, blocking=True
        )
    with pytest.raises(ServiceValidationError, match="no parameter"):
        await hass.services.async_call(
            DOMAIN, "brew_custom", {"device_id": device_id, "beverage": "espresso", "milk": 100},
            blocking=True,
        )  # fmt: skip
    with pytest.raises(ServiceValidationError, match="not a CremaEvolution"):
        await hass.services.async_call(
            DOMAIN, "brew_custom", {"device_id": "nope", "beverage": "espresso"}, blocking=True
        )
    assert not any(f.opcode == 0x83 for f in machine.received)


async def test_custom_beverages_excludes_unknown_start_byte(
    hass: HomeAssistant, machine: FakeMachine
) -> None:
    entry = await _setup(hass)
    names = custom_beverages(entry.runtime_data.device.profile)
    assert "espresso" in names and "hot_water" in names
    assert "doppio_plus" not in names


async def test_brew_custom_has_no_temperature_field(hass: HomeAssistant, machine: FakeMachine) -> None:
    # Tag 0x1B is the app's INDEX_LENGTH, not a temperature (Coffee Link 4.9.6).
    import voluptuous as vol

    machine.recipes[(1, 1)] = D039_RECIPE_ESPRESSO_P1
    entry = await _setup(hass)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "brew_custom",
            {"device_id": _device_id(hass, entry), "beverage": "espresso", "temperature": 2},
            blocking=True,
        )
    assert not any(f.opcode == 0x83 for f in machine.received)



async def test_brew_custom_refuses_pre_ground_intensity(hass: HomeAssistant, machine: FakeMachine) -> None:
    # TASTE 0 means pre-ground coffee in the app; milk is tenths of a second
    import voluptuous as vol

    machine.recipes[(1, 1)] = D039_RECIPE_ESPRESSO_P1
    entry = await _setup(hass)
    for extra in ({"intensity": 0}, {"milk": 2000}):
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN,
                "brew_custom",
                {"device_id": _device_id(hass, entry), "beverage": "espresso", **extra},
                blocking=True,
            )
    assert not any(f.opcode == 0x83 for f in machine.received)


async def test_settings_poll_cannot_overwrite_a_confirmed_write(
    hass: HomeAssistant, machine: FakeMachine
) -> None:
    # Codex review A6: a poll that had read the old auto-off value published it
    # after a confirmed write had already changed it.
    entry = await _setup(hass)
    settings = entry.runtime_data.settings_coordinator
    await settings.async_refresh()
    device = entry.runtime_data.device
    original = device.read_setting
    hold = asyncio.Event()

    async def slow_read(key: str, **kwargs):
        value = await original(key, **kwargs)
        if key == "water_hardness":
            await hold.wait()  # the poll is still running, auto-off already read
        return value

    device.read_setting = slow_read  # type: ignore[method-assign]
    poll = hass.async_create_task(settings.async_refresh())
    await asyncio.sleep(0.5)
    write = hass.async_create_task(settings.async_write("auto_off", 1))
    await asyncio.sleep(0.2)
    hold.set()
    await poll
    await write
    assert machine.settings[0x3E] == 1
    assert settings.data["auto_off"] == 1  # the write wins, not the older read


async def test_waking_up_switches_settings_to_fast_polling_at_once(
    hass: HomeAssistant, machine: FakeMachine
) -> None:
    # Codex review A7: the fast interval only took effect at the next scheduled
    # standby poll, up to 15 minutes after the machine woke up.
    from custom_components.cremalink_ha.settings_coordinator import SETTINGS_INTERVAL_AWAKE

    entry = await _setup(hass)
    settings = entry.runtime_data.settings_coordinator
    await settings.async_refresh()
    reads_before = sum(1 for f in machine.received if f.opcode == 0x95)
    machine.settings[0x3E] = 1  # will be changed at the display after waking
    await _power_on(hass, entry, machine)  # no manual settings refresh
    await _eventually(lambda: settings.update_interval == SETTINGS_INTERVAL_AWAKE)
    # The round at the wake-up is skipped until the machine settled; the next
    # one (a minute later) reads.
    await _eventually(lambda: settings.settle_reads_skipped >= 1)
    entry.runtime_data.coordinator._active_at = None
    await settings.async_refresh()
    await _eventually(lambda: sum(1 for f in machine.received if f.opcode == 0x95) > reads_before)
    await _eventually(lambda: (settings.data or {}).get("auto_off") == 1)


async def test_profile_name_request_is_cancelled_on_reload(
    hass: HomeAssistant, machine: FakeMachine
) -> None:
    # Codex review A8: the name request belonged to hass, not to the entity, and
    # kept running against the removed link after a reload.
    entry = await _setup(hass)
    device = entry.runtime_data.device
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def hanging_profiles(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    device.profiles = hanging_profiles  # type: ignore[method-assign]
    await _power_on(hass, entry, machine)  # names are only requested while awake
    await asyncio.wait_for(started.wait(), 5)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await asyncio.wait_for(cancelled.wait(), 2)
    # The new entity's own request is cancelled on unload as well.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

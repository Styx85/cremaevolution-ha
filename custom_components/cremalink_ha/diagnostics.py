"""Diagnostics: link health and machine state; secrets redacted."""

from __future__ import annotations

import time
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from aioecam.cloud.link import CloudLink
from aioecam.lan.link import LanLink
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import CremalinkConfigEntry
from .const import (
    CONF_DEVICE_IP,
    CONF_EMAIL,
    CONF_LAN_KEY,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
)

REDACT_KEYS = {CONF_EMAIL, CONF_PASSWORD, CONF_REFRESH_TOKEN, CONF_LAN_KEY, CONF_DEVICE_IP, "access_token", "dsn", "advertise_ip"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: CremalinkConfigEntry
) -> dict[str, Any]:
    runtime = entry.runtime_data
    view = runtime.coordinator.data
    statistics = runtime.statistics_coordinator
    device = runtime.device

    def stamp(value: float | None) -> str | None:
        return None if value is None else datetime.fromtimestamp(value, UTC).isoformat()

    now = time.time()
    settings = runtime.settings_coordinator
    return {
        "settings": None if settings is None else {
            "values": dict(settings.data or {}),
            "last_update_success": settings.last_update_success,
            "update_interval_seconds": settings.update_interval.total_seconds()
            if settings.update_interval else None,
            "standby_reads_skipped": settings.standby_reads_skipped,
            "busy_reads_skipped": settings.busy_reads_skipped,
            "settle_reads_skipped": settings.settle_reads_skipped,
            "retried_reads": settings.retried_reads,
        },
        "identity": {
            "transport": "ayla_lan",
            "model": device.machine_info.get("d561_machine_model"),
            "firmware": device.machine_info.get("software_version")
            or device.machine_info.get("d560_versione_sw"),
            "sku": None if device.serial_info is None else device.serial_info.sku,
            "variant": None if device.serial_info is None else device.serial_info.variant,
            "production_date": None if device.serial_info is None
            else device.serial_info.production_date.isoformat(),
            "configured_protocol_family": device.profile.family,
            "oem_model": entry.data.get("oem_model"),
            "oem_model_source": "onboarding" if entry.data.get("oem_model") else None,
            "observed_machine_properties": dict(device.machine_info),
            "scope": "available_metadata_only; protocol family is not an exact model",
        },
        "freshness": {
            "last_datapoint_received_at": stamp(device.last_datapoint_at),
            "last_valid_monitor_received_at": stamp(device.last_monitor_at),
            "monitor_receive_age_seconds": None if device.last_monitor_at is None
            else max(0, now - device.last_monitor_at),
            "monitor_payload_timestamp": None if device.state is None else device.state.timestamp,
            "monitor_query_started_at": stamp(device.monitor_query_started_at),
            "monitor_query_finished_at": stamp(device.monitor_query_finished_at),
            "monitor_query_result": device.monitor_query_result,
            "monitor_query_error": device.monitor_query_error,
            "last_monitor_error_at": stamp(device.last_monitor_error_at),
            "last_monitor_error": device.last_monitor_error,
            "consecutive_query_failures": runtime.coordinator.monitor_consecutive_failures,
            "monitor_requests": runtime.coordinator.monitor_requests,
            "plain_reads": runtime.coordinator.plain_reads,
            "monitor_requests_deferred": runtime.coordinator.monitor_requests_deferred,
            "settled": runtime.coordinator.settled(),
            "semantics": "receipt/query success does not prove new machine state; standby may cache",
        },
        "recipe_catalog": device.catalog.snapshot(),
        "recipe_read": None if runtime.recipe_reader is None else runtime.recipe_reader.snapshot(),
        "entry_data": async_redact_data(dict(entry.data), REDACT_KEYS),
        "entry_options": async_redact_data(dict(entry.options), REDACT_KEYS),
        "profile": runtime.device.profile.family,
        "connection": "cloud" if isinstance(runtime.link, CloudLink) else "lan",
        "link": {"state": runtime.link.state, **_link_stats(runtime.link)},
        # Eletta: whose session id signs the requests (configured / app / default).
        "session_id_source": runtime.device.app_id_source,
        "cloud_fallback_configured": runtime.cloud is not None,
        "cloud_fallbacks_used": runtime.device.cloud_fallbacks,
        "monitor": None
        if view is None
        else {
            **view.parsed,
            "status_name": view.status_name,
            "is_busy": view.is_busy,
            "received_at": stamp(device.last_monitor_at),
            "view_created_at": view.received_at.isoformat(),
        },
        "statistics": None
        if statistics is None or not statistics.data
        else {
            "known": statistics.data.get("known"),
            "unknown_count": len(statistics.data.get("unknown", {})),
            "snapshot_fetched_at": statistics.data.get("snapshot_fetched_at"),
            "standby_reads_skipped": statistics.standby_reads_skipped,
            "settle_reads_skipped": statistics.settle_reads_skipped,
        },
    }


def _link_stats(link: LanLink | CloudLink) -> dict[str, Any]:
    """Link counters; error texts can name the serial or the address."""
    stats = asdict(link.stats)
    error = stats.get("last_error")
    if isinstance(error, str):
        for secret in (link.dsn, link.device_ip):
            if secret and secret != "cloud":  # a cloud link without an address
                error = error.replace(secret, "**REDACTED**")
        stats["last_error"] = error
    return stats

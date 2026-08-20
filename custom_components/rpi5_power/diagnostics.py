"""Everything the integration knows, for a bug report."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import Rpi5PowerConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: Rpi5PowerConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data
    return {
        "options": dict(entry.options),
        "hardware": {
            "model": coordinator.hardware.model,
            "firmware": coordinator.hardware.firmware,
            "supports_rails": coordinator.hardware.supports_rails,
            "device_name": coordinator.hardware.device_name,
            "boot_time": coordinator.hardware.boot_time.isoformat()
            if coordinator.hardware.boot_time
            else None,
        },
        "undervoltage_counter_available": coordinator.undervoltage_counter_available,
        "data": asdict(coordinator.data) if coordinator.data else None,
    }

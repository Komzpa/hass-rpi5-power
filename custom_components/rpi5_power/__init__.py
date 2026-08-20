"""Raspberry Pi 5 power rails, read from the firmware mailbox."""

from __future__ import annotations

import asyncio

import voluptuous as vol
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import Rpi5PowerConfigEntry, Rpi5PowerCoordinator
from .ramp import async_run_ramp

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]

SERVICE_MEASURE = "measure_source_resistance"
MEASURE_SCHEMA = vol.Schema(
    {
        vol.Optional("levels", default=4): vol.All(cv.positive_int, vol.Range(min=2, max=6)),
        vol.Optional("seconds_per_level", default=6): vol.All(
            cv.positive_int, vol.Range(min=3, max=30)
        ),
    }
)
_RAMP_LOCK = asyncio.Lock()


async def async_setup_entry(hass: HomeAssistant, entry: Rpi5PowerConfigEntry) -> bool:
    coordinator = Rpi5PowerCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    _async_register_services(hass)
    return True


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_MEASURE):
        return

    async def _measure(call: ServiceCall) -> ServiceResponse:
        """Refuse to overlap: two ramps at once measure each other's load."""
        if _RAMP_LOCK.locked():
            raise HomeAssistantError("a measurement is already running")
        async with _RAMP_LOCK:
            return await async_run_ramp(
                hass, call.data["levels"], float(call.data["seconds_per_level"])
            )

    hass.services.async_register(
        DOMAIN,
        SERVICE_MEASURE,
        _measure,
        schema=MEASURE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


async def async_unload_entry(hass: HomeAssistant, entry: Rpi5PowerConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: Rpi5PowerConfigEntry) -> None:
    """Changing the intervals changes both timers, so rebuild the coordinator."""
    await hass.config_entries.async_reload(entry.entry_id)

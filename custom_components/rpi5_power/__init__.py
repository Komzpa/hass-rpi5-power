"""Raspberry Pi 5 power rails, read from the firmware mailbox."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import Rpi5PowerConfigEntry, Rpi5PowerCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: Rpi5PowerConfigEntry) -> bool:
    coordinator = Rpi5PowerCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: Rpi5PowerConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: Rpi5PowerConfigEntry) -> None:
    """Changing the intervals changes both timers, so rebuild the coordinator."""
    await hass.config_entries.async_reload(entry.entry_id)

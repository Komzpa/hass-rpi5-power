"""Everything here belongs to one device: the board itself."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Rpi5PowerCoordinator


class Rpi5PowerEntity(CoordinatorEntity[Rpi5PowerCoordinator]):
    """Base class carrying the device identity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: Rpi5PowerCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=coordinator.hardware.device_name,
            manufacturer="Raspberry Pi Ltd",
            model=coordinator.hardware.model,
            sw_version=coordinator.hardware.firmware,
        )

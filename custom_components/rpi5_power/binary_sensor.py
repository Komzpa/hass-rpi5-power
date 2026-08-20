"""The get_throttled bitmask, one bit per entity."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import THROTTLE_BITS, THROTTLE_SINCE_BOOT_SHIFT
from .coordinator import Rpi5PowerConfigEntry, Rpi5PowerCoordinator
from .entity import Rpi5PowerEntity

NAMES = {
    "undervoltage": "Undervoltage",
    "arm_frequency_capped": "ARM frequency capped",
    "throttled": "Throttled",
    "soft_temperature_limit": "Soft temperature limit",
}
#: The two that mean "your power supply is not good enough" are on by default;
#: the frequency/temperature pair is a different conversation.
ENABLED = {"undervoltage", "throttled"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Rpi5PowerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        Rpi5ThrottleBinarySensor(coordinator, flag, bit, since_boot)
        for flag, bit in THROTTLE_BITS.items()
        for since_boot in (False, True)
    )


class Rpi5ThrottleBinarySensor(Rpi5PowerEntity, BinarySensorEntity):
    """One bit of get_throttled.

    The since-boot half is latched by the firmware and never clears, which makes
    it the useful one: a dip lasting a few milliseconds will not be caught by
    any poll of the live bit, but the latch remembers it until reboot.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self,
        coordinator: Rpi5PowerCoordinator,
        flag: str,
        bit: int,
        since_boot: bool,
    ) -> None:
        key = f"{flag}_since_boot" if since_boot else f"{flag}_now"
        super().__init__(coordinator, key)
        self._mask = 1 << ((bit + THROTTLE_SINCE_BOOT_SHIFT) if since_boot else bit)
        self._attr_name = NAMES[flag] + (" since boot" if since_boot else "")
        self._attr_entity_registry_enabled_default = flag in ENABLED
        if since_boot:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.throttled & self._mask)

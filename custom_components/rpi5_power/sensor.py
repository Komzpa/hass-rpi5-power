"""Rails, aggregates and the undervoltage counter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import DEFAULT_ENABLED_RAILS
from .coordinator import Rpi5PowerConfigEntry, Rpi5PowerCoordinator
from .entity import Rpi5PowerEntity


@dataclass(frozen=True, kw_only=True)
class Rpi5PowerSensorDescription(SensorEntityDescription):
    """A sensor reading straight off the coordinator."""

    value_fn: Callable[[Rpi5PowerCoordinator], StateType | datetime]
    attrs_fn: Callable[[Rpi5PowerCoordinator], dict[str, Any]] | None = None


BASE_SENSORS: tuple[Rpi5PowerSensorDescription, ...] = (
    Rpi5PowerSensorDescription(
        key="soc_temperature",
        name="SoC temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.data.temperature,
    ),
    Rpi5PowerSensorDescription(
        key="throttled_raw",
        name="Throttle flags",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        icon="mdi:speedometer-slow",
        value_fn=lambda c: f"0x{c.data.throttled:x}",
    ),
    Rpi5PowerSensorDescription(
        key="last_boot",
        name="Last boot",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.hardware.boot_time,
    ),
)

RAIL_SENSORS: tuple[Rpi5PowerSensorDescription, ...] = (
    Rpi5PowerSensorDescription(
        key="input_voltage",
        name="Input voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda c: c.data.input_voltage,
    ),
    Rpi5PowerSensorDescription(
        key="input_voltage_min",
        name="Input voltage minimum",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda c: c.data.input_voltage_min,
    ),
    Rpi5PowerSensorDescription(
        key="input_voltage_max",
        name="Input voltage maximum",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.data.input_voltage_max,
    ),
    Rpi5PowerSensorDescription(
        key="input_voltage_mean",
        name="Input voltage mean",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_registry_enabled_default=False,
        value_fn=lambda c: c.data.input_voltage_mean,
    ),
    Rpi5PowerSensorDescription(
        key="board_power",
        name="Board power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda c: c.data.board_power,
    ),
    Rpi5PowerSensorDescription(
        key="samples",
        name="Samples per window",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        icon="mdi:counter",
        value_fn=lambda c: c.data.samples,
    ),
    Rpi5PowerSensorDescription(
        key="input_current",
        name="Input current (estimated)",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda c: c.data.input_current,
    ),
    Rpi5PowerSensorDescription(
        key="source_resistance",
        name="Supply source resistance",
        native_unit_of_measurement="mΩ",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        icon="mdi:resistor",
        value_fn=lambda c: (
            round(c.data.source.resistance * 1000, 1)
            if c.data.source.resistance is not None
            else None
        ),
        attrs_fn=lambda c: {
            "r_squared": round(c.data.source.r_squared, 3)
            if c.data.source.r_squared is not None
            else None,
            "points": c.data.source.points,
            "current_span_a": round(c.data.source.current_span, 3),
            "volts_lost_per_amp": round(c.data.source.resistance, 3)
            if c.data.source.resistance is not None
            else None,
        },
    ),
    Rpi5PowerSensorDescription(
        key="open_circuit_voltage",
        name="Supply open-circuit voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        value_fn=lambda c: c.data.source.open_circuit,
    ),
    Rpi5PowerSensorDescription(
        key="voltage_drop",
        name="Voltage lost in the supply path",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=3,
        entity_registry_enabled_default=False,
        value_fn=lambda c: (
            round(c.data.source.open_circuit - c.data.input_voltage, 4)
            if c.data.source.open_circuit is not None and c.data.input_voltage is not None
            else None
        ),
    ),
)

UNDERVOLTAGE_EVENTS = Rpi5PowerSensorDescription(
    key="undervoltage_events",
    name="Undervoltage events",
    state_class=SensorStateClass.TOTAL_INCREASING,
    icon="mdi:flash-alert",
    value_fn=lambda c: c.data.undervoltage_events,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Rpi5PowerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        Rpi5PowerSensor(coordinator, description) for description in BASE_SENSORS
    ]
    if coordinator.hardware.supports_rails:
        entities.extend(
            Rpi5PowerSensor(coordinator, description) for description in RAIL_SENSORS
        )
    if coordinator.undervoltage_counter_available:
        entities.append(Rpi5PowerSensor(coordinator, UNDERVOLTAGE_EVENTS))
    if coordinator.hardware.supports_rails:
        entities.extend(
            Rpi5RailSensor(coordinator, rail) for rail in sorted(coordinator.data.rails)
        )
    async_add_entities(entities)


class Rpi5PowerSensor(Rpi5PowerEntity, SensorEntity):
    """One number off the coordinator."""

    entity_description: Rpi5PowerSensorDescription

    def __init__(
        self, coordinator: Rpi5PowerCoordinator, description: Rpi5PowerSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator)


class Rpi5RailSensor(Rpi5PowerEntity, SensorEntity):
    """One PMIC rail, named the way the firmware names it.

    Twenty-five of these exist and most of them never move, so all but the four
    interesting ones arrive disabled — visible in the device page, absent from
    the recorder until someone asks for them.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator: Rpi5PowerCoordinator, rail: str) -> None:
        super().__init__(coordinator, rail.lower())
        self._rail = rail
        name, kind = rail[:-2], rail[-1]
        self._attr_name = f"{name} {'voltage' if kind == 'V' else 'current'}"
        if kind == "V":
            self._attr_device_class = SensorDeviceClass.VOLTAGE
            self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
        else:
            self._attr_device_class = SensorDeviceClass.CURRENT
            self._attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
        self._attr_entity_registry_enabled_default = name in DEFAULT_ENABLED_RAILS

    @property
    def native_value(self) -> StateType:
        return self.coordinator.data.rails.get(self._rail)

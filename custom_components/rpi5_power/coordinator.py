"""Sample the PMIC quickly, publish it slowly."""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SAMPLE_INTERVAL,
    CONF_SCAN_INTERVAL,
    DEFAULT_SAMPLE_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .kmsg import UndervoltageLog
from .mailbox import (
    MailboxError,
    board_power,
    read_firmware,
    read_rails,
    read_temperature,
    read_throttled,
)

_LOGGER = logging.getLogger(__name__)

MODEL_PATH = "/proc/device-tree/model"


@dataclass(frozen=True)
class Hardware:
    """What the board says about itself. Read once, at setup."""

    model: str = "Raspberry Pi"
    firmware: str | None = None
    boot_time: datetime | None = None
    supports_rails: bool = False
    device_name: str = "Raspberry Pi power"


@dataclass
class Rpi5PowerData:
    """One published window."""

    rails: dict[str, float] = field(default_factory=dict)
    input_voltage: float | None = None
    input_voltage_min: float | None = None
    input_voltage_max: float | None = None
    input_voltage_mean: float | None = None
    samples: int = 0
    board_power: float | None = None
    throttled: int = 0
    temperature: float | None = None
    undervoltage_events: int | None = None


class Rpi5PowerCoordinator(DataUpdateCoordinator[Rpi5PowerData]):
    """Reads the mailbox on a fast timer, hands Home Assistant a summary."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        options = {**entry.data, **entry.options}
        self._sample_interval = timedelta(
            seconds=options.get(CONF_SAMPLE_INTERVAL, DEFAULT_SAMPLE_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(
                seconds=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.hardware = Hardware()
        self._undervoltage = UndervoltageLog()
        self._window: list[float] = []
        self._rails: dict[str, float] = {}

    # -- setup ------------------------------------------------------------- #

    async def _async_setup(self) -> None:
        self.hardware = await self.hass.async_add_executor_job(self._read_hardware)
        await self.hass.async_add_executor_job(self._undervoltage.open)
        self.config_entry.async_on_unload(self._undervoltage.close)
        self.config_entry.async_on_unload(
            async_track_time_interval(self.hass, self._async_sample, self._sample_interval)
        )

    @staticmethod
    def _read_hardware() -> Hardware:
        model = "Raspberry Pi"
        with suppress(OSError):
            # Device tree strings are NUL-terminated.
            raw = Path(MODEL_PATH).read_bytes().decode(errors="replace")
            model = raw.strip("\0 \n")
        try:
            uptime = float(Path("/proc/uptime").read_text().split()[0])
            boot_time = dt_util.utcnow() - timedelta(seconds=uptime)
        except (OSError, ValueError, IndexError):
            boot_time = None
        try:
            read_rails()
        except MailboxError as err:
            _LOGGER.debug("board has no PMIC rails: %s", err)
            supports_rails = False
        else:
            supports_rails = True
        return Hardware(
            model=model,
            firmware=read_firmware(),
            boot_time=boot_time,
            supports_rails=supports_rails,
            device_name=f"{model} power" if supports_rails else "Raspberry Pi power",
        )

    # -- sampling ---------------------------------------------------------- #

    @callback
    def _async_sample(self, now: datetime) -> None:
        self.hass.async_add_executor_job(self._sample)

    def _sample(self) -> None:
        """One PMIC read, ~25 ms. Failures are not fatal: the window survives."""
        if not self.hardware.supports_rails:
            return
        try:
            rails = read_rails()
        except MailboxError as err:
            _LOGGER.debug("PMIC sample failed: %s", err)
            return
        self._rails = rails
        if (ext5v := rails.get("EXT5V_V")) is not None:
            self._window.append(ext5v)

    # -- publishing -------------------------------------------------------- #

    async def _async_update_data(self) -> Rpi5PowerData:
        return await self.hass.async_add_executor_job(self._collect)

    def _collect(self) -> Rpi5PowerData:
        try:
            throttled = read_throttled()
        except MailboxError as err:
            raise UpdateFailed(str(err)) from err

        rails: dict[str, float] = {}
        window: list[float] = []
        if self.hardware.supports_rails:
            try:
                rails = read_rails()
            except MailboxError as err:
                raise UpdateFailed(str(err)) from err
            self._rails = rails
            if (ext5v := rails.get("EXT5V_V")) is not None:
                self._window.append(ext5v)
            window, self._window = self._window, []
        else:
            self._rails = {}
            self._window = []

        return Rpi5PowerData(
            rails=rails,
            input_voltage=window[-1] if window else None,
            input_voltage_min=min(window) if window else None,
            input_voltage_max=max(window) if window else None,
            input_voltage_mean=sum(window) / len(window) if window else None,
            samples=len(window),
            board_power=board_power(rails),
            throttled=throttled,
            temperature=read_temperature(),
            undervoltage_events=self._undervoltage.drain(),
        )

    @property
    def undervoltage_counter_available(self) -> bool:
        return self._undervoltage.available


type Rpi5PowerConfigEntry = ConfigEntry[Rpi5PowerCoordinator]

"""Sample the PMIC quickly, publish it slowly."""

from __future__ import annotations

import logging
from collections import deque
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
    SOURCE_WINDOW_SECONDS,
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
from .resistance import (
    MIN_POINTS,
    SourceFit,
    estimate_input_current,
    fit_source,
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
    input_current: float | None = None
    source: SourceFit = field(default_factory=SourceFit)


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
        # One (current, voltage) pair per sample. The window is sized in wall
        # clock rather than in samples so the fit means the same thing however
        # often the user has it sampling.
        self._fit_window: deque[tuple[float, float]] = deque(
            maxlen=max(
                MIN_POINTS,
                int(SOURCE_WINDOW_SECONDS / max(1.0, self._sample_interval.total_seconds())),
            )
        )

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
            # The device NAME stays generic on purpose: Home Assistant builds
            # entity ids from it, and "Raspberry Pi 5 Model B Rev 1.0 power"
            # makes every id unwieldy and, worse, different on the next board
            # revision. The full device-tree string belongs in the model field,
            # which is where the device page already shows it.
            device_name="Raspberry Pi power",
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
        self._record(rails)

    def _record(self, rails: dict[str, float]) -> None:
        """File one reading into both windows.

        The voltage window answers "how low did it go". The fit window pairs the
        same reading with the current that caused it, which is what turns a list
        of voltages into a statement about the supply feeding them.
        """
        self._rails = rails
        ext5v = rails.get("EXT5V_V")
        if ext5v is None:
            return
        self._window.append(ext5v)
        current = estimate_input_current(board_power(rails), ext5v)
        if current is not None:
            self._fit_window.append((current, ext5v))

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
            self._record(rails)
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
            board_power=board_power(rails) if rails else None,
            throttled=throttled,
            temperature=read_temperature(),
            undervoltage_events=self._undervoltage.drain(),
            input_current=self._fit_window[-1][0] if self._fit_window else None,
            source=fit_source(list(self._fit_window)),
        )

    @property
    def undervoltage_counter_available(self) -> bool:
        return self._undervoltage.available


type Rpi5PowerConfigEntry = ConfigEntry[Rpi5PowerCoordinator]

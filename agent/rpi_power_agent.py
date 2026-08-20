"""Publish a Raspberry Pi's power telemetry to a Home Assistant somewhere else.

The integration in this repository runs *inside* Home Assistant and reads the
board Home Assistant itself runs on. That covers exactly one Pi. Every other Pi
in the house has the same firmware mailbox and the same undervoltage problem,
and no way to say so.

This agent is the other half. It runs on any Pi, reads the same mailbox through
the same code, and publishes MQTT discovery so the entities look and behave the
way the integration's do. It speaks to Home Assistant's ``mqtt.publish`` service
over the REST API rather than to the broker directly, because the broker in this
house authenticates against Home Assistant users, and a long-lived token is both
narrower than a user account and revocable on its own.

What a board can report depends on what it has:

* Every Pi with a mailbox reports ``get_throttled`` (live bits and the latched
  since-boot bits), SoC temperature, the ``measure_volts`` domains and the ARM
  clock, plus the kernel's own undervoltage count from ``/dev/kmsg``.
* Only a Pi 5 has the PMIC, so only a Pi 5 reports rail voltages and currents,
  input voltage, board power, and the source-resistance fit derived from them.
  On anything older those entities are simply not created — a missing entity is
  honest, a zero would not be.

No LWT is available through a service call, so freshness is enforced from the
Home Assistant side with ``expire_after``: if the agent stops, the entities go
unavailable on their own.

Requires nothing outside the standard library.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import socket
import sys
import time
import types
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

_LOGGER = logging.getLogger("rpi_power_agent")


# -- borrowing the integration's modules ---------------------------------- #
#
# These four modules are deliberately free of Home Assistant imports so that
# both halves can share them. They are loaded by path rather than imported by
# name because one of them is called ``mailbox``, which is also a standard
# library module; a plain import would be a coin toss over which one wins.


def _load(name: str, filename: str) -> types.ModuleType:
    here = Path(__file__).resolve().parent
    for candidate in (
        here.parent / "custom_components" / "rpi5_power" / filename,
        here / filename,
    ):
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location(name, candidate)
            module = importlib.util.module_from_spec(spec)
            # dataclass() resolves annotations through sys.modules, so the
            # module has to be registered before it executes, not after.
            sys.modules[name] = module
            spec.loader.exec_module(module)
            return module
    raise SystemExit(f"cannot find {filename} next to the agent or in the integration")


_const = _load("_rpi_power_const", "const.py")
_mailbox = _load("_rpi_power_mailbox", "mailbox.py")
_kmsg = _load("_rpi_power_kmsg", "kmsg.py")
_resistance = _load("_rpi_power_resistance", "resistance.py")

MailboxError = _mailbox.MailboxError
THROTTLE_BITS = _const.THROTTLE_BITS
THROTTLE_SINCE_BOOT_SHIFT = _const.THROTTLE_SINCE_BOOT_SHIFT
DEFAULT_ENABLED_RAILS = _const.DEFAULT_ENABLED_RAILS
SOURCE_WINDOW_SECONDS = _const.SOURCE_WINDOW_SECONDS

DISCOVERY_PREFIX = "homeassistant"
VOLTAGE_DOMAINS = ("core", "sdram_c", "sdram_i", "sdram_p")
THROTTLE_NAMES = {
    "undervoltage": "Undervoltage",
    "arm_frequency_capped": "ARM frequency capped",
    "throttled": "Throttled",
    "soft_temperature_limit": "Soft temperature limit",
}
THROTTLE_ENABLED = {"undervoltage", "throttled"}


# -- talking to Home Assistant -------------------------------------------- #


class HomeAssistant:
    """Just enough REST to call ``mqtt.publish``."""

    def __init__(self, url: str, token: str, timeout: float = 15.0, attempts: int = 3) -> None:
        self._url = url.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._attempts = attempts

    def publish(self, topic: str, payload: object, *, retain: bool = True) -> None:
        """Publish once, retrying a transient failure before giving up.

        Measured on the board this was written for: 850 to 1900 ms round trips on a
        100 Mbit LAN, because the Pi itself is saturated. One dropped packet
        should cost a second, not a cycle.
        """
        for attempt in range(1, self._attempts + 1):
            try:
                self._publish_once(topic, payload, retain=retain)
            except (urllib.error.URLError, OSError, TimeoutError):
                if attempt == self._attempts:
                    raise
                time.sleep(attempt)
            else:
                return

    def _publish_once(self, topic: str, payload: object, *, retain: bool) -> None:
        body = json.dumps(
            {
                "topic": topic,
                "payload": payload if isinstance(payload, str) else json.dumps(payload),
                "retain": retain,
                "qos": 0,
            }
        ).encode()
        request = urllib.request.Request(
            f"{self._url}/api/services/mqtt/publish",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            response.read()


# -- what this particular board can say ------------------------------------ #


class Board:
    """Reads the board once, then samples whatever it turned out to have."""

    def __init__(self, sample_interval: float) -> None:
        self.model = self._read_model()
        self.firmware = _mailbox.read_firmware()
        self.boot_time = self._read_boot_time()
        self.supports_rails = self._probe_rails()
        self.undervoltage = _kmsg.UndervoltageLog()
        self.undervoltage.open()
        self._window: list[float] = []
        self._fit_window: list[tuple[float, float]] = []
        self._fit_capacity = max(
            _resistance.MIN_POINTS,
            int(SOURCE_WINDOW_SECONDS / max(1.0, sample_interval)),
        )

    @staticmethod
    def _read_model() -> str:
        try:
            # Device tree strings are NUL-terminated.
            return (
                Path("/proc/device-tree/model")
                .read_bytes()
                .decode(errors="replace")
                .strip("\0 \n")
            )
        except OSError:
            return "Raspberry Pi"

    @staticmethod
    def _read_boot_time() -> datetime | None:
        try:
            uptime = float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None
        return datetime.now(UTC) - timedelta(seconds=uptime)

    @staticmethod
    def _probe_rails() -> bool:
        try:
            _mailbox.read_rails()
        except MailboxError:
            return False
        return True

    def sample(self) -> None:
        """One fast PMIC read. A no-op on boards without a PMIC."""
        if not self.supports_rails:
            return
        try:
            rails = _mailbox.read_rails()
        except MailboxError as err:
            _LOGGER.debug("PMIC sample failed: %s", err)
            return
        ext5v = rails.get("EXT5V_V")
        if ext5v is None:
            return
        self._window.append(ext5v)
        current = _resistance.estimate_input_current(_mailbox.board_power(rails), ext5v)
        if current is not None:
            self._fit_window.append((current, ext5v))
            del self._fit_window[: -self._fit_capacity]

    def _measure_volts(self) -> dict[str, float]:
        volts: dict[str, float] = {}
        for domain in VOLTAGE_DOMAINS:
            try:
                raw = _mailbox.gencmd(f"measure_volts {domain}")
            except MailboxError:
                continue
            # "volt=1.3188V"
            try:
                volts[domain] = float(raw.split("=", 1)[1].rstrip("V\0 \n"))
            except (IndexError, ValueError):
                continue
        return volts

    def _measure_clock(self) -> int | None:
        try:
            raw = _mailbox.gencmd("measure_clock arm")
        except MailboxError:
            return None
        try:
            # "frequency(48)=1200126000"
            return int(raw.split("=", 1)[1].strip("\0 \n"))
        except (IndexError, ValueError):
            return None

    def collect(self) -> dict:
        """Everything worth publishing this cycle."""
        state: dict = {
            "throttled": _mailbox.read_throttled(),
            "temperature": _mailbox.read_temperature(),
            "volts": self._measure_volts(),
            "arm_clock": self._measure_clock(),
            "undervoltage_events": self.undervoltage.drain(),
            "last_boot": self.boot_time.isoformat() if self.boot_time else None,
        }
        state["throttled_hex"] = f"0x{state['throttled']:x}"

        if not self.supports_rails:
            return state

        rails = _mailbox.read_rails()
        self.sample()
        window, self._window = self._window, []
        fit = _resistance.fit_source(list(self._fit_window))
        state.update(
            {
                "rails": rails,
                "input_voltage": window[-1] if window else None,
                "input_voltage_min": min(window) if window else None,
                "input_voltage_max": max(window) if window else None,
                "input_voltage_mean": sum(window) / len(window) if window else None,
                "samples": len(window),
                "board_power": round(_mailbox.board_power(rails), 4),
                "input_current": self._fit_window[-1][0] if self._fit_window else None,
                "source": {
                    "resistance_mohm": round(fit.resistance * 1000, 1)
                    if fit.resistance is not None
                    else None,
                    "volts_lost_per_amp": round(fit.resistance, 4)
                    if fit.resistance is not None
                    else None,
                    "open_circuit": round(fit.open_circuit, 4)
                    if fit.open_circuit is not None
                    else None,
                    "r_squared": round(fit.r_squared, 3)
                    if fit.r_squared is not None
                    else None,
                    "points": fit.points,
                    "current_span_a": round(fit.current_span, 3),
                },
            }
        )
        drop = None
        if fit.open_circuit is not None and state["input_voltage"] is not None:
            drop = round(fit.open_circuit - state["input_voltage"], 4)
        state["voltage_drop"] = drop
        return state


# -- discovery ------------------------------------------------------------- #


def _sensor(key: str, name: str, template: str, **extra) -> dict:
    return {
        "_platform": "sensor",
        "_key": key,
        "name": name,
        "value_template": template,
        **extra,
    }


def _binary(key: str, name: str, template: str, **extra) -> dict:
    return {
        "_platform": "binary_sensor",
        "_key": key,
        "name": name,
        "value_template": template,
        "device_class": "problem",
        "payload_on": "True",
        "payload_off": "False",
        **extra,
    }


def _base_entities() -> list[dict]:
    entities = [
        _sensor(
            "soc_temperature",
            "SoC temperature",
            "{{ value_json.temperature }}",
            device_class="temperature",
            unit_of_measurement="°C",
            state_class="measurement",
            suggested_display_precision=1,
        ),
        _sensor(
            "throttled_raw",
            "Throttle flags",
            "{{ value_json.throttled_hex }}",
            entity_category="diagnostic",
            icon="mdi:speedometer-slow",
            enabled_by_default=False,
        ),
        _sensor(
            "last_boot",
            "Last boot",
            "{{ value_json.last_boot }}",
            device_class="timestamp",
            entity_category="diagnostic",
            enabled_by_default=False,
        ),
        _sensor(
            "undervoltage_events",
            "Undervoltage events",
            "{{ value_json.undervoltage_events }}",
            state_class="total_increasing",
            icon="mdi:flash-alert",
        ),
        _sensor(
            "arm_clock",
            "ARM clock",
            "{{ value_json.arm_clock }}",
            device_class="frequency",
            unit_of_measurement="Hz",
            state_class="measurement",
            entity_category="diagnostic",
            enabled_by_default=False,
        ),
    ]
    for domain in VOLTAGE_DOMAINS:
        entities.append(
            _sensor(
                f"volts_{domain}",
                f"{domain.replace('_', ' ').upper()} voltage",
                f"{{{{ value_json.volts.{domain} }}}}",
                device_class="voltage",
                unit_of_measurement="V",
                state_class="measurement",
                suggested_display_precision=4,
                # The core rail moves with the governor and is worth a graph.
                # The three SDRAM domains are constants on every board seen so
                # far, so they arrive present but off.
                enabled_by_default=domain == "core",
            )
        )
    for flag, bit in THROTTLE_BITS.items():
        for since_boot in (False, True):
            mask = 1 << ((bit + THROTTLE_SINCE_BOOT_SHIFT) if since_boot else bit)
            entities.append(
                _binary(
                    f"{flag}_since_boot" if since_boot else f"{flag}_now",
                    THROTTLE_NAMES[flag] + (" since boot" if since_boot else ""),
                    f"{{{{ value_json.throttled | int | bitwise_and({mask}) > 0 }}}}",
                    enabled_by_default=flag in THROTTLE_ENABLED,
                    **({"entity_category": "diagnostic"} if since_boot else {}),
                )
            )
    return entities


def _rail_entities(rails: dict[str, float]) -> list[dict]:
    entities = [
        _sensor(
            "input_voltage",
            "Input voltage",
            "{{ value_json.input_voltage }}",
            device_class="voltage",
            unit_of_measurement="V",
            state_class="measurement",
            suggested_display_precision=3,
        ),
        _sensor(
            "input_voltage_min",
            "Input voltage minimum",
            "{{ value_json.input_voltage_min }}",
            device_class="voltage",
            unit_of_measurement="V",
            state_class="measurement",
            suggested_display_precision=3,
        ),
        _sensor(
            "input_voltage_max",
            "Input voltage maximum",
            "{{ value_json.input_voltage_max }}",
            device_class="voltage",
            unit_of_measurement="V",
            state_class="measurement",
            suggested_display_precision=3,
            enabled_by_default=False,
        ),
        _sensor(
            "input_voltage_mean",
            "Input voltage mean",
            "{{ value_json.input_voltage_mean }}",
            device_class="voltage",
            unit_of_measurement="V",
            state_class="measurement",
            suggested_display_precision=3,
            enabled_by_default=False,
        ),
        _sensor(
            "board_power",
            "Board power",
            "{{ value_json.board_power }}",
            device_class="power",
            unit_of_measurement="W",
            state_class="measurement",
            suggested_display_precision=2,
        ),
        _sensor(
            "samples",
            "Samples per window",
            "{{ value_json.samples }}",
            state_class="measurement",
            entity_category="diagnostic",
            icon="mdi:counter",
            enabled_by_default=False,
        ),
        _sensor(
            "input_current",
            "Input current (estimated)",
            "{{ value_json.input_current }}",
            device_class="current",
            unit_of_measurement="A",
            state_class="measurement",
            suggested_display_precision=3,
        ),
        _sensor(
            "source_resistance",
            "Supply source resistance",
            "{{ value_json.source.resistance_mohm }}",
            unit_of_measurement="mΩ",
            state_class="measurement",
            suggested_display_precision=0,
            icon="mdi:resistor",
            # The fit is only as good as the current span it was made over, and
            # a reading with no r² next to it invites exactly the wrong kind of
            # confidence. The attributes ride along on the same state topic.
            json_attributes_template="{{ value_json.source | tojson }}",
        ),
        _sensor(
            "open_circuit_voltage",
            "Supply open-circuit voltage",
            "{{ value_json.source.open_circuit }}",
            device_class="voltage",
            unit_of_measurement="V",
            state_class="measurement",
            suggested_display_precision=3,
        ),
        _sensor(
            "voltage_drop",
            "Voltage lost in the supply path",
            "{{ value_json.voltage_drop }}",
            device_class="voltage",
            unit_of_measurement="V",
            state_class="measurement",
            suggested_display_precision=3,
            enabled_by_default=False,
        ),
    ]
    for rail in sorted(rails):
        name, kind = rail[:-2], rail[-1]
        entities.append(
            _sensor(
                rail.lower(),
                f"{name} {'voltage' if kind == 'V' else 'current'}",
                f"{{{{ value_json.rails['{rail}'] }}}}",
                device_class="voltage" if kind == "V" else "current",
                unit_of_measurement="V" if kind == "V" else "A",
                state_class="measurement",
                suggested_display_precision=4,
                enabled_by_default=name in DEFAULT_ENABLED_RAILS,
            )
        )
    return entities


class Publisher:
    """Turns a board into retained MQTT discovery and one state topic."""

    def __init__(self, ha: HomeAssistant, board: Board, node: str, expire_after: int) -> None:
        self._ha = ha
        self._board = board
        self._node = node
        self._expire_after = expire_after
        self._state_topic = f"rpi_power/{node}/state"
        self._device = {
            "identifiers": [f"rpi_power_{node}"],
            "name": f"{node} power",
            "model": board.model,
            "manufacturer": "Raspberry Pi",
            **({"sw_version": board.firmware} if board.firmware else {}),
        }

    def announce(self, rails: dict[str, float]) -> int:
        """Publish every discovery config. Retained, so this is idempotent.

        Idempotence is what makes it safe to retry: an announcement that dies
        halfway leaves correct retained configs for the topics it reached, and
        the next attempt simply writes them all again.
        """
        entities = _base_entities()
        if self._board.supports_rails:
            entities += _rail_entities(rails)
        for entity in entities:
            platform = entity.pop("_platform")
            key = entity.pop("_key")
            config = {
                **entity,
                "state_topic": self._state_topic,
                "unique_id": f"rpi_power_{self._node}_{key}",
                # A hint, not a guarantee: with a device name present Home
                # Assistant builds the entity_id from device name plus entity
                # name and this is ignored. It costs nothing and it is what
                # decides the id on any setup where that is not true.
                "object_id": f"{self._node}_power_{key}",
                "device": self._device,
                # There is no last-will through a service call, so staleness is
                # detected on the Home Assistant side instead: miss a few cycles
                # and the entity goes unavailable by itself.
                "expire_after": self._expire_after,
            }
            if "json_attributes_template" in config:
                config["json_attributes_topic"] = self._state_topic
            self._ha.publish(
                f"{DISCOVERY_PREFIX}/{platform}/rpi_power_{self._node}/{key}/config", config
            )
        return len(entities)

    def state(self, payload: dict) -> None:
        # Not retained: a retained state topic would resurrect a stale reading
        # after a Home Assistant restart and dress it up as current.
        self._ha.publish(self._state_topic, payload, retain=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--ha-url",
        default=os.environ.get("HA_URL"),
        help="Home Assistant base URL, e.g. http://192.168.100.128:8123",
    )
    parser.add_argument(
        "--node",
        default=os.environ.get("RPI_POWER_NODE") or socket.gethostname().split(".")[0],
        help="short name for this board; seeds entity ids (default: hostname)",
    )
    parser.add_argument(
        "--sample-interval",
        type=float,
        default=float(os.environ.get("RPI_POWER_SAMPLE_INTERVAL", 2)),
        help="seconds between PMIC samples (Pi 5 only; ignored elsewhere)",
    )
    parser.add_argument(
        "--scan-interval",
        type=float,
        default=float(os.environ.get("RPI_POWER_SCAN_INTERVAL", 30)),
        help="seconds between publishes",
    )
    parser.add_argument("--once", action="store_true", help="publish one cycle and exit")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    token = os.environ.get("HA_TOKEN")
    if not args.ha_url or not token:
        parser.error("HA_URL and HA_TOKEN must be set (HA_TOKEN is never a CLI argument)")

    board = Board(args.sample_interval)
    _LOGGER.info(
        "%s, firmware %s, PMIC rails: %s, undervoltage counter: %s",
        board.model,
        board.firmware or "unknown",
        "yes" if board.supports_rails else "no",
        "yes" if board.undervoltage.available else "no",
    )

    ha = HomeAssistant(args.ha_url, token)
    publisher = Publisher(ha, board, args.node, expire_after=int(args.scan_interval * 4))

    # The announcement lives inside the loop rather than before it. Discovery is
    # seventeen sequential round-trips, and the machines that most need this
    # agent are the ones whose network is worst — an agent that exits because
    # Home Assistant was restarting, or because the link was slow for ten
    # seconds, is an agent that is down exactly when the fault it exists to
    # record is happening.
    announced = False
    next_publish = 0.0
    failures = 0
    while True:
        now = time.monotonic()
        if now >= next_publish:
            next_publish = now + args.scan_interval
            try:
                if not announced:
                    rails = _mailbox.read_rails() if board.supports_rails else {}
                    count = publisher.announce(rails)
                    _LOGGER.info("announced %d entities as %s_power_*", count, args.node)
                    announced = True
                publisher.state(board.collect())
            except MailboxError as err:
                _LOGGER.error("mailbox read failed: %s", err)
            except (urllib.error.URLError, OSError, TimeoutError) as err:
                failures += 1
                # Home Assistant restarts, and this link drops. Say so once, then
                # stay quiet until it is back, so a ten-minute outage is not ten
                # minutes of log on a board that is already struggling.
                if failures in (1, 10) or failures % 100 == 0:
                    _LOGGER.warning("publish failed (%d in a row): %s", failures, err)
            else:
                if failures:
                    _LOGGER.info("publishing again after %d failures", failures)
                failures = 0
            if args.once:
                return 0 if announced and not failures else 1
        else:
            board.sample()
        time.sleep(min(args.sample_interval, max(0.05, next_publish - time.monotonic())))


if __name__ == "__main__":
    sys.exit(main())

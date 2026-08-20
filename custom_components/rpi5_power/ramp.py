"""Force the load to move, for a machine too idle to answer on its own.

The passive fit needs the board's current to vary, and a Raspberry Pi sitting in
a cupboard doing nothing may not vary enough for hours. This walks the CPU up
through a few load levels and measures the rail at each, which produces the
spread the fit needs in about half a minute.

It is deliberately a manual action rather than something the integration does on
a schedule: it pegs the cores of the machine running Home Assistant, and doing
that unasked to somebody's home automation would be rude.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .mailbox import MailboxError, board_power, read_rails
from .resistance import estimate_input_current, fit_source

_LOGGER = logging.getLogger(__name__)

SAMPLE_PERIOD = 0.3
SETTLE_SECONDS = 2.0
BUSY_LOOP = "while :; do :; done"


def _load_for(step: int) -> int:
    """0, 1, 2, 4, 8 ... - doubling, so a few steps cover a wide span."""
    return 0 if step == 0 else 2 ** (step - 1)


async def _sample_once(hass: HomeAssistant) -> tuple[float, float] | None:
    try:
        rails = await hass.async_add_executor_job(read_rails)
    except MailboxError as err:
        _LOGGER.debug("ramp sample failed: %s", err)
        return None
    voltage = rails.get("EXT5V_V")
    if voltage is None:
        return None
    current = estimate_input_current(board_power(rails), voltage)
    return None if current is None else (current, voltage)


async def async_run_ramp(
    hass: HomeAssistant, levels: int, seconds_per_level: float
) -> dict[str, Any]:
    """Walk the load up, measure at each step, fit the line through all of it."""
    points: list[tuple[float, float]] = []
    summary: list[dict[str, Any]] = []

    for step in range(levels):
        load = _load_for(step)
        workers = [
            await asyncio.create_subprocess_exec(
                "sh",
                "-c",
                BUSY_LOOP,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            for _ in range(load)
        ]
        try:
            await asyncio.sleep(SETTLE_SECONDS)
            level_points: list[tuple[float, float]] = []
            deadline = asyncio.get_running_loop().time() + seconds_per_level
            while asyncio.get_running_loop().time() < deadline:
                if (sample := await _sample_once(hass)) is not None:
                    level_points.append(sample)
                await asyncio.sleep(SAMPLE_PERIOD)
        finally:
            for worker in workers:
                worker.kill()
            await asyncio.gather(*(w.wait() for w in workers), return_exceptions=True)

        if not level_points:
            continue
        points.extend(level_points)
        volts = [v for _, v in level_points]
        amps = [i for i, _ in level_points]
        summary.append(
            {
                "busy_loops": load,
                "samples": len(level_points),
                "voltage_mean": round(sum(volts) / len(volts), 4),
                "voltage_min": round(min(volts), 4),
                "current_mean": round(sum(amps) / len(amps), 3),
            }
        )

    fit = fit_source(points)
    result: dict[str, Any] = {
        "levels": summary,
        "points": fit.points,
        "current_span_a": round(fit.current_span, 3),
        "r_squared": round(fit.r_squared, 3) if fit.r_squared is not None else None,
    }
    if fit.usable:
        result["source_resistance_mohm"] = round(fit.resistance * 1000, 1)
        result["volts_lost_per_amp"] = round(fit.resistance, 3)
        result["open_circuit_voltage"] = round(fit.open_circuit, 4)
        # The number that ends the "buy a bigger supply" conversation.
        result["voltage_at_5a"] = round(fit.open_circuit - fit.resistance * 5.0, 2)
    else:
        result["source_resistance_mohm"] = None
        result["reason"] = (
            "not enough spread in the load - try more levels or longer per level"
        )
    return result

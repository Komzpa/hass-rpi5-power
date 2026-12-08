"""Exercise ramp responses without HA, hardware calls, CPU load or real sleeps."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

_ROOT = pathlib.Path(__file__).parent.parent / "custom_components/rpi5_power"
_PACKAGE = ModuleType("rpi5_power_ramp_tests")
_PACKAGE.__path__ = [str(_ROOT)]
_CORE = ModuleType("homeassistant.core")
_CORE.HomeAssistant = object
_SPEC = importlib.util.spec_from_file_location(f"{_PACKAGE.__name__}.ramp", _ROOT / "ramp.py")
ramp = importlib.util.module_from_spec(_SPEC)
# HomeAssistant is only a type annotation. Load the real ramp and its stdlib
# dependencies without executing the integration's HA setup module.
with patch.dict(sys.modules, {_PACKAGE.__name__: _PACKAGE, "homeassistant.core": _CORE}):
    sys.modules[_SPEC.name] = ramp
    _SPEC.loader.exec_module(ramp)

_MEASURED = json.loads(
    (pathlib.Path(__file__).parent / "fixtures/supply_model_rising_voltage.json").read_text()
)


def run_ramp(monkeypatch, points):
    clock = SimpleNamespace(now=0.0)

    async def sleep(seconds):
        clock.now += seconds

    create_worker = AsyncMock()
    monkeypatch.setattr(
        ramp,
        "asyncio",
        SimpleNamespace(
            sleep=sleep,
            get_running_loop=lambda: SimpleNamespace(time=lambda: clock.now),
            create_subprocess_exec=create_worker,
            gather=asyncio.gather,
            subprocess=asyncio.subprocess,
        ),
    )
    monkeypatch.setattr(ramp, "SAMPLE_PERIOD", 1.0)
    monkeypatch.setattr(ramp, "_sample_once", AsyncMock(side_effect=points))
    result = asyncio.run(ramp.async_run_ramp(None, levels=1, seconds_per_level=len(points)))
    create_worker.assert_not_called()
    return result


def test_measured_voltage_rise_does_not_request_more_cpu_load(monkeypatch):
    """The recorded run has enough points and spread, but the wrong slope."""
    result = run_ramp(monkeypatch, _MEASURED)
    assert result["points"] == 43
    assert result["current_span_a"] == pytest.approx(0.953)
    assert result["r_squared"] == pytest.approx(0.414)
    assert result["source_resistance_mohm"] is None
    assert result["reason"] == (
        "voltage did not decrease as current increased - "
        "a passive-resistance supply model cannot be fitted"
    )


@pytest.mark.parametrize(
    ("points", "reason"),
    [
        ([(0.5, 5.0), (1.0, 4.9)], "not enough samples - try longer per level"),
        (
            [(0.6, 5.0)] * 40,
            "not enough spread in the load - try more levels or longer per level",
        ),
    ],
)
def test_insufficient_data_keeps_the_appropriate_advice(monkeypatch, points, reason):
    result = run_ramp(monkeypatch, points)
    assert result["source_resistance_mohm"] is None
    assert result["reason"] == reason


def test_valid_fit_response_is_unchanged(monkeypatch):
    points = [(0.5 + n * 0.01, 5.13 - 0.3 * (0.5 + n * 0.01)) for n in range(80)]
    result = run_ramp(monkeypatch, points)
    assert result["source_resistance_mohm"] == 300.0
    assert result["open_circuit_voltage"] == 5.13
    assert "reason" not in result

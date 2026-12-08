"""The fit, without a Raspberry Pi.

resistance.py is stdlib-only on purpose, so it loads standalone.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "rpi5_power_resistance",
    pathlib.Path(__file__).parent.parent / "custom_components/rpi5_power/resistance.py",
)
resistance = importlib.util.module_from_spec(_SPEC)
# dataclass() resolves annotations through sys.modules, so the module has to
# be registered before it executes, not after.
sys.modules[_SPEC.name] = resistance
_SPEC.loader.exec_module(resistance)


def line(r_ohms: float, v_oc: float, currents):
    return [(i, v_oc - r_ohms * i) for i in currents]


def test_recovers_a_clean_line():
    points = line(0.30, 5.13, [0.5 + n * 0.01 for n in range(80)])
    fit = resistance.fit_source(points)
    assert fit.usable
    assert fit.resistance == pytest.approx(0.30)
    assert fit.open_circuit == pytest.approx(5.13)
    assert fit.r_squared == pytest.approx(1.0)
    assert fit.reason is None


def test_matches_the_measured_board():
    """The 2026-08-20 load ramp: four levels, about 300 mOhm."""
    measured = [(0.502, 4.9820), (0.764, 4.8992), (0.935, 4.8628), (1.292, 4.7445)]
    fit = resistance.fit_source(measured * 10)  # the fit needs points, not new physics
    assert fit.resistance == pytest.approx(0.30, abs=0.03)
    assert fit.open_circuit == pytest.approx(5.13, abs=0.03)


def test_refuses_a_window_with_no_current_spread():
    """A machine sitting still has no gradient to offer, and must not invent one."""
    points = [(0.500 + (n % 3) * 0.001, 4.98) for n in range(120)]
    fit = resistance.fit_source(points)
    assert not fit.usable
    assert fit.resistance is None
    assert fit.current_span < resistance.MIN_CURRENT_SPAN
    assert fit.points == 120
    assert fit.reason == "not enough spread in the load - try more levels or longer per level"


def test_refuses_too_few_points():
    fit = resistance.fit_source(line(0.3, 5.1, [0.5, 1.0, 1.5]))
    assert not fit.usable
    assert fit.points == 3
    assert fit.reason == "not enough samples - try longer per level"


def test_refuses_a_rail_that_rises_under_load():
    """A positive slope cannot describe passive series resistance."""
    points = line(-0.2, 4.5, [0.5 + n * 0.01 for n in range(80)])
    fit = resistance.fit_source(points)
    assert not fit.usable
    assert fit.r_squared is not None  # quality is still reported
    assert fit.reason == (
        "voltage did not decrease as current increased - "
        "a passive-resistance supply model cannot be fitted"
    )


def test_refuses_a_flat_voltage_with_enough_current_spread():
    points = [(0.5 + n / 64, 5.0) for n in range(64)]
    fit = resistance.fit_source(points)
    assert not fit.usable
    assert fit.current_span >= resistance.MIN_CURRENT_SPAN
    assert "voltage did not decrease" in fit.reason


def test_explains_a_numerically_degenerate_fit():
    """Large, nearly identical currents lose variance to float cancellation."""
    points = [(2**40, 5.0)] * 16 + [(2**40 + 0.5, 4.9)] * 16
    fit = resistance.fit_source(points)
    assert not fit.usable
    assert fit.current_span >= resistance.MIN_CURRENT_SPAN
    assert fit.reason == (
        "current samples have zero numerical variance - cannot fit supply resistance"
    )


def test_noise_lowers_r_squared_but_keeps_the_gradient():
    clean = line(0.30, 5.13, [0.5 + n * 0.01 for n in range(80)])
    noisy = [(i, v + (0.02 if n % 2 else -0.02)) for n, (i, v) in enumerate(clean)]
    fit = resistance.fit_source(noisy)
    assert fit.resistance == pytest.approx(0.30, abs=0.02)
    assert fit.r_squared < 0.99


def test_a_constant_unmetered_load_moves_the_intercept_not_the_gradient():
    """The reason an incomplete current estimate is still good enough.

    Loads the PMIC cannot see - USB, the HAT header, an NVMe - are missing from
    every point equally, which shifts the whole line along the current axis.
    """
    currents = [0.5 + n * 0.01 for n in range(80)]
    truth = line(0.30, 5.13, currents)
    hidden = 0.4  # amps the PMIC never reports
    observed = [(i - hidden, v) for i, v in truth]
    fit = resistance.fit_source(observed)
    assert fit.resistance == pytest.approx(0.30)
    assert fit.open_circuit != pytest.approx(5.13)  # intercept moved, as expected


def test_estimate_input_current():
    assert resistance.estimate_input_current(5.33, 4.7445) == pytest.approx(
        5.33 / (4.7445 * resistance.CONVERTER_EFFICIENCY)
    )
    assert resistance.estimate_input_current(1.0, 0.0) is None

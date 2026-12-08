"""Work out how much of the supply's voltage is lost getting to the board.

A Raspberry Pi that browns out is usually diagnosed by its current rating: is
the supply really delivering its rated amps, is the NVMe drawing more than
expected. That framing hides the more common fault. What matters is not how many
amps the supply can produce but **how far the rail falls per amp drawn**, and
that slope is set by everything between the regulator and the board: the
converter's own load regulation, the connector, and the leads.

The slope is measurable without any special equipment, because the board is its
own load and it varies constantly. Sample the input voltage and the current at
the same instant, often enough, and the pairs land on a line::

    V = V_oc - R * I

The intercept is what the supply produces unloaded - its real setpoint, which is
frequently not the 5.0 V on the label. The gradient is the series resistance.
Fit both by least squares over a rolling window and the sensor tells you which
of the two things is wrong, without asking anyone to plug in a meter.

**On the current estimate.** The PMIC does not meter the 5 V input, so the
current here is derived from the rails it does meter, referred back to the input
through the converters. Loads it cannot see - USB, the HAT header, an NVMe drive
- are missing from it, so the absolute figure is a lower bound. The fit does not
care: a load that stays constant shifts every point by the same amount along the
current axis, which moves the intercept and leaves the gradient untouched. Only
an unmetered load that swings *independently* of the metered ones adds real
error, which is what the reported r-squared is for.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

#: Buck converter efficiency, used to refer metered rail power back to the 5 V
#: input. A wrong value here scales the current axis, so it scales the reported
#: resistance too - it does not change whether the rail is sagging.
CONVERTER_EFFICIENCY = 0.87

#: A line needs a spread of x to have a gradient. Below this the window is all
#: one operating point and any slope through it is noise wearing a number.
MIN_CURRENT_SPAN = 0.15  # amps
MIN_POINTS = 30


@dataclass(frozen=True)
class SourceFit:
    """The supply as seen from the board: a setpoint and a resistance."""

    resistance: float | None = None  # ohms
    open_circuit: float | None = None  # volts
    r_squared: float | None = None
    current_span: float = 0.0
    points: int = 0
    reason: str | None = None

    @property
    def usable(self) -> bool:
        return self.resistance is not None


def estimate_input_current(metered_power: float, voltage: float) -> float | None:
    """Metered rail power referred back to the 5 V input, in amps."""
    if voltage <= 0:
        return None
    return metered_power / (voltage * CONVERTER_EFFICIENCY)


def fit_source(points: Sequence[tuple[float, float]]) -> SourceFit:
    """Least-squares fit of V = V_oc - R*I over (current, voltage) pairs."""
    n = len(points)
    if n < MIN_POINTS:
        return SourceFit(points=n, reason="not enough samples - try longer per level")

    currents = [i for i, _ in points]
    span = max(currents) - min(currents)
    if span < MIN_CURRENT_SPAN:
        return SourceFit(
            current_span=span,
            points=n,
            reason="not enough spread in the load - try more levels or longer per level",
        )

    sum_i = sum(currents)
    sum_v = sum(v for _, v in points)
    sum_ii = sum(i * i for i in currents)
    sum_iv = sum(i * v for i, v in points)
    denominator = n * sum_ii - sum_i * sum_i
    if denominator == 0:
        return SourceFit(
            current_span=span,
            points=n,
            reason=(
                "current samples have zero numerical variance - cannot fit supply resistance"
            ),
        )

    gradient = (n * sum_iv - sum_i * sum_v) / denominator
    intercept = (sum_v - gradient * sum_i) / n

    mean_v = sum_v / n
    total = sum((v - mean_v) ** 2 for _, v in points)
    residual = sum((v - (intercept + gradient * i)) ** 2 for i, v in points)
    r_squared = 1.0 - residual / total if total > 0 else None

    # Passive series resistance requires voltage to fall as current increases.
    if gradient >= 0:
        return SourceFit(
            r_squared=r_squared,
            current_span=span,
            points=n,
            reason=(
                "voltage did not decrease as current increased - "
                "a passive-resistance supply model cannot be fitted"
            ),
        )

    return SourceFit(
        resistance=-gradient,
        open_circuit=intercept,
        r_squared=r_squared,
        current_span=span,
        points=n,
    )

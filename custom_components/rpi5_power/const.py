"""Constants for the Raspberry Pi 5 Power integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "rpi5_power"

CONF_SAMPLE_INTERVAL: Final = "sample_interval"
CONF_SCAN_INTERVAL: Final = "scan_interval"

#: Sagging happens on millisecond scales, so the rail is sampled far more often
#: than it is published; what reaches Home Assistant is the minimum over the
#: window rather than a spot check that mostly misses the dips.
DEFAULT_SAMPLE_INTERVAL: Final = 2
DEFAULT_SCAN_INTERVAL: Final = 30

#: Twenty-five rails is a lot of graphs nobody asked for. These four are the
#: ones that move: the SoC core, the two system rails and the switcher.
DEFAULT_ENABLED_RAILS: Final = frozenset({"VDD_CORE", "3V3_SYS", "1V1_SYS", "0V8_SW"})

#: get_throttled, as documented by Raspberry Pi. The low nibble is "right now",
#: the same bits at 16 are "has happened since boot".
THROTTLE_BITS: Final = {
    "undervoltage": 0,
    "arm_frequency_capped": 1,
    "throttled": 2,
    "soft_temperature_limit": 3,
}
THROTTLE_SINCE_BOOT_SHIFT: Final = 16

#: How much wall clock the source-resistance fit looks back over. Long enough
#: for the machine's own load to move without anyone forcing it, short enough
#: that a supply which degrades today is not averaged with how it behaved an
#: hour ago.
SOURCE_WINDOW_SECONDS: Final = 900

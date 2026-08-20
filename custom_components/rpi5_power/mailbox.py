"""Talk to the VideoCore firmware mailbox directly, without ``vcgencmd``.

The Pi 5's power rails live nowhere in sysfs. ``rpi_volt`` exposes a single
``in0_lcrit_alarm`` boolean and ``rp1_adc`` is a different ADC on a different
chip; the thirteen voltages and twelve currents the PMIC actually measures are
only reachable by asking the firmware. ``vcgencmd`` asks it over ``/dev/vcio``,
but Home Assistant Core runs in a container that has the device node and no
``vcgencmd`` binary — and no way to install one. So this module speaks the
protocol itself.

The protocol is the "get gencmd result" property tag, ``0x00030080``. Its buffer
layout is worth writing down, because getting it subtly wrong produces a
plausible-looking failure rather than an obvious one::

    word 0  total size of this message, in bytes
    word 1  0 on request, 0x80000000 on a successful response
    word 2  0x00030080
    word 3  size of the value buffer
    word 4  request size
    word 5  error response   <-- part of the value buffer, before the string
    word 6  the command string starts HERE, NUL-terminated
    ...
    last    0, the end tag

That word 5 is the trap. Put the command at the start of the value buffer, where
every other property tag would put its payload, and the firmware reads it four
bytes in — ``measure_temp`` arrives as ``re_temp`` and the reply is a perfectly
believable ``error=1 error_msg="Command not registered"``, which reads like "this
firmware does not support that command" rather than "you framed it wrong".
"""

from __future__ import annotations

import array
import fcntl
import os
import re
import struct

TAG_GET_GENCMD_RESULT = 0x00030080
RESPONSE_SUCCESS = 0x80000000

#: vcgencmd uses 1024; a full ``pmic_read_adc`` is 909 bytes, which is close
#: enough to the edge that a future firmware adding one rail would silently
#: truncate. 4 KiB costs nothing and the firmware honours it.
VALUE_BUFFER_SIZE = 4096

DEFAULT_DEVICE = "/dev/vcio"

# _IOWR(100, 0, char *) — the third argument is a pointer, so its width follows
# the userland word size rather than being a fixed 8.
_IOCTL_MBOX_PROPERTY = (3 << 30) | (struct.calcsize("P") << 16) | (100 << 8) | 0

_ADC_LINE = re.compile(r"^\s*(\w+)\s+(?:volt|current)\(\d+\)=(-?[\d.]+)[VA]\s*$")
_THROTTLED = re.compile(r"throttled=(0x[0-9a-fA-F]+)")
_TEMP = re.compile(r"temp=(-?[\d.]+)")


class MailboxError(Exception):
    """The firmware could not be reached, or refused the command."""


def _build_request(command: str) -> array.array:
    """Frame one gencmd request. Split out because the framing is the hard part."""
    words = 7 + VALUE_BUFFER_SIZE // 4
    # array("I") rather than a bytearray: the driver reads the buffer as 32-bit
    # words and CPython only guarantees alignment matching the item size.
    buf = array.array("I", bytes(words * 4))
    buf[0] = words * 4
    buf[2] = TAG_GET_GENCMD_RESULT
    buf[3] = VALUE_BUFFER_SIZE

    payload = command.encode() + b"\0"
    payload += b"\0" * (-len(payload) % 4)
    buf[6 : 6 + len(payload) // 4] = array.array("I", payload)
    return buf


def _parse_response(buf: array.array, command: str) -> str:
    raw = buf.tobytes()
    if buf[1] != RESPONSE_SUCCESS:
        raise MailboxError(f"firmware returned status 0x{buf[1]:08x}")
    text = raw[24 : 24 + VALUE_BUFFER_SIZE].split(b"\0", 1)[0].decode(errors="replace")
    error = struct.unpack_from("<i", raw, 20)[0]
    if error:
        raise MailboxError(f"{command!r}: {text.strip() or f'error {error}'}")
    return text


def gencmd(command: str, *, device: str = DEFAULT_DEVICE) -> str:
    """Run one ``vcgencmd`` command through the mailbox and return its output."""
    buf = _build_request(command)
    try:
        fd = os.open(device, os.O_RDWR)
    except OSError as err:
        raise MailboxError(f"cannot open {device}: {err}") from err
    try:
        fcntl.ioctl(fd, _IOCTL_MBOX_PROPERTY, buf, True)
    except OSError as err:
        raise MailboxError(f"mailbox ioctl failed: {err}") from err
    finally:
        os.close(fd)
    return _parse_response(buf, command)


def read_rails(*, device: str = DEFAULT_DEVICE) -> dict[str, float]:
    """Every PMIC rail the firmware will report, keyed as ``VDD_CORE_V``."""
    rails: dict[str, float] = {}
    for line in gencmd("pmic_read_adc", device=device).splitlines():
        match = _ADC_LINE.match(line)
        if match:
            rails[match.group(1)] = float(match.group(2))
    if not rails:
        raise MailboxError("pmic_read_adc returned no rails")
    return rails


def read_throttled(*, device: str = DEFAULT_DEVICE) -> int:
    match = _THROTTLED.search(gencmd("get_throttled", device=device))
    if not match:
        raise MailboxError("get_throttled returned no bitmask")
    return int(match.group(1), 16)


def read_temperature(*, device: str = DEFAULT_DEVICE) -> float | None:
    try:
        match = _TEMP.search(gencmd("measure_temp", device=device))
    except MailboxError:
        return None
    return float(match.group(1)) if match else None


def read_firmware(*, device: str = DEFAULT_DEVICE) -> str | None:
    try:
        lines = [ln.strip() for ln in gencmd("version", device=device).splitlines()]
    except MailboxError:
        return None
    return lines[0] if lines else None


def board_power(rails: dict[str, float]) -> float:
    """Sum of volts x amps over the rails the PMIC meters on both sides.

    EXT5V and BATT are excluded deliberately: EXT5V is the input the board draws
    *from* — counting it here would double the total — and BATT is the RTC cell.
    """
    total = 0.0
    for name, volts in rails.items():
        if not name.endswith("_V") or name in ("EXT5V_V", "BATT_V"):
            continue
        amps = rails.get(f"{name[:-2]}_A")
        if amps is not None:
            total += volts * amps
    return total

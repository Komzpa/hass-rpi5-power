"""Count the kernel's own undervoltage reports.

A sampler can only ever catch the dips it happens to land on, and the Pi's dips
are shorter than any sane sampling interval — the rail can read 4.8 V in every
single sample while the kernel logs a dozen ``Undervoltage detected!`` lines a
minute. The kernel sees all of them, so the honest signal is its count, not ours.

Opening ``/dev/kmsg`` replays whatever the ring buffer still holds, and the same
descriptor then yields only new records, so the count stays live. The descriptor
is kept open for the life of the integration: reopening it would replay the
backlog and double-count.

The backlog is not the same thing as "since boot". On a board that reports often
enough the ring wraps and the oldest reports are gone — measured here as 854
surviving records against 1145 actual events. So the count is honestly "what the
kernel still remembers, plus everything since Home Assistant started", which is
what matters anyway: the question is whether it is still climbing.
"""

from __future__ import annotations

import errno
import logging
import os

_LOGGER = logging.getLogger(__name__)

DEVICE = "/dev/kmsg"
NEEDLE = "Undervoltage detected"


class UndervoltageLog:
    """Since-boot count of kernel undervoltage reports, refreshed on demand."""

    def __init__(self, device: str = DEVICE) -> None:
        self._device = device
        self._fd: int | None = None
        self._count = 0
        self.available = False

    def open(self) -> bool:
        """Attach to the ring buffer and read the backlog. Blocking."""
        try:
            self._fd = os.open(self._device, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as err:
            _LOGGER.debug("no undervoltage counter: cannot open %s: %s", self._device, err)
            return False
        self.available = True
        self.drain()
        _LOGGER.debug("undervoltage counter: %d events since boot", self._count)
        return True

    def drain(self) -> int | None:
        """Consume everything waiting and return the running total. Blocking."""
        if self._fd is None:
            return None
        while True:
            try:
                record = os.read(self._fd, 8192)
            except OSError as err:
                if err.errno == errno.EAGAIN:
                    return self._count
                if err.errno == errno.EPIPE:
                    # Records were overwritten before we got to them. The read
                    # position has already moved to the oldest surviving record,
                    # so the only cost is the events we missed.
                    _LOGGER.debug("kmsg ring buffer overran; some events were lost")
                    continue
                _LOGGER.debug("kmsg read failed, giving up on the counter: %s", err)
                self.close()
                return None
            if NEEDLE in record.decode(errors="replace"):
                self._count += 1

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        self.available = False

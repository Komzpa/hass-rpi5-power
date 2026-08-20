"""The framing and the parsing, without a Raspberry Pi.

mailbox.py is stdlib-only on purpose, so it loads standalone — importing the
package would drag in Home Assistant.
"""

from __future__ import annotations

import array
import importlib.util
import pathlib
import struct

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "rpi5_power_mailbox",
    pathlib.Path(__file__).parent.parent / "custom_components/rpi5_power/mailbox.py",
)
mailbox = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mailbox)


def test_command_starts_after_the_error_response_word():
    """Byte 24, not byte 20. Getting this wrong looks like an unsupported command."""
    buf = mailbox._build_request("measure_temp")
    raw = buf.tobytes()
    size, request, tag, bufsize, request_size, error = struct.unpack_from("<6I", raw, 0)
    assert size == len(raw)
    assert request == 0
    assert tag == mailbox.TAG_GET_GENCMD_RESULT
    assert bufsize == mailbox.VALUE_BUFFER_SIZE
    assert request_size == 0
    assert error == 0
    assert raw[24:].startswith(b"measure_temp\0")
    assert raw[-4:] == b"\0\0\0\0"  # end tag


def test_request_is_word_aligned_and_padded():
    buf = mailbox._build_request("pmic_read_adc")
    assert buf.itemsize == 4
    assert len(buf.tobytes()) % 4 == 0


def _response(text: bytes, *, error: int = 0, status: int = mailbox.RESPONSE_SUCCESS):
    buf = mailbox._build_request("x")
    buf[1] = status
    raw = bytearray(buf.tobytes())
    struct.pack_into("<i", raw, 20, error)
    raw[24 : 24 + len(text) + 1] = text + b"\0"
    return array.array("I", bytes(raw))


def test_parse_response_returns_the_text():
    assert mailbox._parse_response(_response(b"temp=46.1'C"), "measure_temp") == "temp=46.1'C"


def test_parse_response_raises_on_firmware_error():
    reply = _response(b'error=1 error_msg="Command not registered"', error=-1)
    with pytest.raises(mailbox.MailboxError, match="Command not registered"):
        mailbox._parse_response(reply, "nonsense")


def test_parse_response_raises_on_bad_status():
    with pytest.raises(mailbox.MailboxError, match="status"):
        mailbox._parse_response(_response(b"", status=0), "measure_temp")


PMIC_SAMPLE = """ 3V7_WL_SW_A current(0)=0.00000000A
   3V3_SYS_A current(1)=0.14346170A
   1V1_SYS_A current(5)=0.21372870A
  VDD_CORE_A current(7)=0.69653990A
 3V7_WL_SW_V volt(8)=3.72668700V
   3V3_SYS_V volt(9)=3.29518600V
   1V1_SYS_V volt(13)=1.10402800V
  VDD_CORE_V volt(15)=0.83487100V
     EXT5V_V volt(24)=4.96068000V
      BATT_V volt(25)=0.00341880V
"""


def test_read_rails_parses_every_line(monkeypatch):
    monkeypatch.setattr(mailbox, "gencmd", lambda *a, **k: PMIC_SAMPLE)
    rails = mailbox.read_rails()
    assert rails["VDD_CORE_V"] == pytest.approx(0.834871)
    assert rails["EXT5V_V"] == pytest.approx(4.96068)
    assert len(rails) == 10


def test_read_rails_rejects_an_empty_answer(monkeypatch):
    monkeypatch.setattr(mailbox, "gencmd", lambda *a, **k: "")
    with pytest.raises(mailbox.MailboxError):
        mailbox.read_rails()


def test_board_power_ignores_the_input_and_the_rtc_cell(monkeypatch):
    monkeypatch.setattr(mailbox, "gencmd", lambda *a, **k: PMIC_SAMPLE)
    rails = mailbox.read_rails()
    expected = (
        3.726687 * 0.0 + 3.295186 * 0.1434617 + 1.104028 * 0.2137287 + 0.834871 * 0.6965399
    )
    assert mailbox.board_power(rails) == pytest.approx(expected)


def test_read_throttled(monkeypatch):
    monkeypatch.setattr(mailbox, "gencmd", lambda *a, **k: "throttled=0x50000")
    assert mailbox.read_throttled() == 0x50000


def test_read_temperature_survives_a_missing_command(monkeypatch):
    def boom(*a, **k):
        raise mailbox.MailboxError("nope")

    monkeypatch.setattr(mailbox, "gencmd", boom)
    assert mailbox.read_temperature() is None

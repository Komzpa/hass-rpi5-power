"""The agent's discovery payloads, without a Raspberry Pi in the room.

Importing the agent touches no hardware — the probe happens in ``Board``, which
these tests never construct. What is checked here is the part that is easy to
get quietly wrong: bit masks that address the wrong flag, duplicate unique ids,
and templates that reference a key the state payload does not have.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "agent" / "rpi_power_agent.py"
_SPEC = importlib.util.spec_from_file_location("rpi_power_agent", _PATH)
agent = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = agent
_SPEC.loader.exec_module(agent)

RAILS = {"EXT5V_V": 5.02, "VDD_CORE_V": 0.72, "VDD_CORE_A": 3.1, "3V3_SYS_V": 3.3}


class FakeHomeAssistant:
    def __init__(self) -> None:
        self.published: list[tuple[str, object, bool]] = []

    def publish(self, topic, payload, *, retain=True):
        # Mirrors the real client, which serialises before it hits the wire.
        wire = payload if isinstance(payload, str) else json.dumps(payload)
        self.published.append((topic, wire, retain))


class FakeBoard:
    def __init__(self, *, supports_rails: bool) -> None:
        self.supports_rails = supports_rails
        self.model = "Raspberry Pi 3 Model B Rev 1.2"
        self.firmware = "Aug 20 2026 12:00:00"


def _keys(entities):
    return [entity["_key"] for entity in entities]


def test_base_entities_exist_on_every_board():
    keys = _keys(agent._base_entities())
    assert "soc_temperature" in keys
    assert "undervoltage_events" in keys
    assert "volts_core" in keys
    # Eight throttle bits: four flags, live and latched.
    assert sum(key.endswith(("_now", "_since_boot")) for key in keys) == 8
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize(
    ("key", "mask"),
    [
        ("undervoltage_now", 1),
        ("throttled_now", 4),
        ("undervoltage_since_boot", 1 << 16),
        ("throttled_since_boot", 1 << 18),
        ("soft_temperature_limit_since_boot", 1 << 19),
    ],
)
def test_throttle_masks_address_the_documented_bit(key, mask):
    """0x50000 is undervoltage-and-throttling latched, and nothing else."""
    entity = next(e for e in agent._base_entities() if e["_key"] == key)
    assert f"bitwise_and({mask})" in entity["value_template"]


def test_rails_only_appear_when_the_board_has_a_pmic():
    board_keys = set(_keys(agent._base_entities()))
    rail_keys = set(_keys(agent._rail_entities(RAILS)))
    assert "source_resistance" in rail_keys
    assert "ext5v_v" in rail_keys
    # A Pi 3 must not be handed rail entities that would sit at unknown forever.
    assert not board_keys & rail_keys


def test_announce_publishes_retained_discovery_with_unique_ids():
    ha = FakeHomeAssistant()
    publisher = agent.Publisher(ha, FakeBoard(supports_rails=False), "piaware", 120)
    count = publisher.announce({})

    assert count == len(ha.published)
    unique_ids = set()
    for topic, payload, retain in ha.published:
        assert retain is True
        assert topic.startswith("homeassistant/")
        assert topic.endswith("/config")
        config = json.loads(payload)
        assert config["state_topic"] == "rpi_power/piaware/state"
        assert config["expire_after"] == 120
        assert config["object_id"].startswith("piaware_power_")
        assert config["device"]["identifiers"] == ["rpi_power_piaware"]
        unique_ids.add(config["unique_id"])
    assert len(unique_ids) == count


def test_source_resistance_carries_its_own_error_bars():
    entity = next(e for e in agent._rail_entities(RAILS) if e["_key"] == "source_resistance")
    ha = FakeHomeAssistant()
    publisher = agent.Publisher(ha, FakeBoard(supports_rails=True), "pi5", 120)
    publisher.announce(RAILS)
    config = next(
        json.loads(payload)
        for topic, payload, _ in ha.published
        if topic.endswith("/source_resistance/config")
    )
    assert entity["json_attributes_template"]
    assert config["json_attributes_topic"] == "rpi_power/pi5/state"


def test_state_is_not_retained():
    """A retained reading would come back after a restart looking current."""
    ha = FakeHomeAssistant()
    publisher = agent.Publisher(ha, FakeBoard(supports_rails=False), "piaware", 120)
    publisher.state({"throttled": 0})
    (topic, payload, retain) = ha.published[0]
    assert topic == "rpi_power/piaware/state"
    assert retain is False
    assert json.loads(payload) == {"throttled": 0}


def test_publish_retries_a_transient_failure(monkeypatch):
    monkeypatch.setattr(agent.time, "sleep", lambda _: None)
    calls = []

    def flaky(topic, payload, *, retain):
        calls.append(topic)
        if len(calls) < 3:
            raise TimeoutError("timed out")

    ha = agent.HomeAssistant("http://ha", "token")
    monkeypatch.setattr(ha, "_publish_once", flaky)
    ha.publish("rpi_power/x/state", {"a": 1})
    assert len(calls) == 3


def test_publish_gives_up_and_says_so(monkeypatch):
    monkeypatch.setattr(agent.time, "sleep", lambda _: None)

    def always_fails(topic, payload, *, retain):
        raise TimeoutError("timed out")

    ha = agent.HomeAssistant("http://ha", "token", attempts=2)
    monkeypatch.setattr(ha, "_publish_once", always_fails)
    with pytest.raises(TimeoutError):
        ha.publish("rpi_power/x/state", {"a": 1})

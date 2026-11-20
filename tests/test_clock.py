import pytest

from replay_bench.clock import SimulatedClock

CHANGES = [
    {"timestamp": "2025-07-14T15:20:00Z", "description": "pool change"},
    {"timestamp": "2025-07-14T16:10:00Z", "description": "revert"},
]


def test_future_records_are_hidden():
    clock = SimulatedClock.starting_at("2025-07-14T15:42:00Z")
    assert [c["description"] for c in clock.visible(CHANGES)] == ["pool change"]


def test_advancing_reveals_records():
    clock = SimulatedClock.starting_at("2025-07-14T15:42:00Z")
    clock.advance(30 * 60)
    assert len(clock.visible(CHANGES)) == 2
    assert clock.minutes_since_t0 == 30


def test_start_offset():
    clock = SimulatedClock.starting_at("2025-07-14T15:42:00Z", offset_minutes=60)
    assert len(clock.visible(CHANGES)) == 2


def test_clock_never_moves_backward():
    clock = SimulatedClock.starting_at("2025-07-14T15:42:00Z")
    with pytest.raises(ValueError):
        clock.advance(-1)

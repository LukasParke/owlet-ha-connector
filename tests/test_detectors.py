"""Unit tests for deterministic live-telemetry detectors."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from custom_components.owlet_connect.live_detection import (
    LiveEnvironmentDetector,
    LiveNoiseDetector,
)

T0 = datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc)


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _warmup(detector: LiveNoiseDetector, level: float = 35.0) -> None:
    detector.process(_at(0), level)
    detector.process(_at(2), level)


def test_noise_detector_triggers_sound_once_per_episode_and_rearms():
    detector = LiveNoiseDetector(
        threshold_db=55.0,
        rise_db=15.0,
        cry_window_seconds=30.0,
        warmup_samples=2,
    )
    _warmup(detector)

    # First loud sample triggers one sound alert, not crying.
    events = detector.process(_at(4), 60.0)
    assert [event.kind for event in events] == ["sound"]
    assert events[0].attributes["level_db"] == 60.0
    assert events[0].source == "live_noise"
    # Continued loud samples do not retrigger while the episode is active.
    assert detector.process(_at(6), 62.0) == []
    assert detector.diagnostics()["sound_active"] is True

    # After a quiet gap beyond sound_gap_seconds (20 s), it re-arms.
    detector.process(_at(60), 35.0)
    events = detector.process(_at(64), 58.0)
    assert [event.kind for event in events] == ["sound"]


def test_noise_detector_sustained_noise_triggers_cry_heuristic():
    detector = LiveNoiseDetector(
        threshold_db=55.0,
        warmup_samples=2,
        cry_peaks=3,
        cry_window_seconds=45.0,
        cry_gap_seconds=60.0,
    )
    _warmup(detector)
    # Pattern like the real crying episode: loud bursts separated by dips.
    sequence = [58.0, 33.0, 61.0, 31.0, 59.0]
    kinds: list[str] = []
    for index, value in enumerate(sequence):
        for event in detector.process(_at(4 + index * 2), value):
            kinds.append(event.kind)
    assert kinds.count("sound") == 1
    assert kinds.count("crying") == 1

    # Crying stays active across short dips and does not repeat immediately.
    detector.process(_at(20), 34.0)
    assert detector.process(_at(24), 63.0) == []

    # Long quiet period re-arms both; a new sustained pattern triggers again.
    detector.process(_at(100), 35.0)
    detector.process(_at(102), 35.0)
    second: list[str] = []
    for index, value in enumerate([60.0, 36.0, 60.0, 36.0, 60.0]):
        for event in detector.process(_at(104 + index * 2), value):
            second.append(event.kind)
    assert "crying" in second


def test_noise_detector_adapts_threshold_to_noise_floor():
    detector = LiveNoiseDetector(threshold_db=55.0, rise_db=15.0, warmup_samples=2)
    # Baseline around 65 dB -> threshold is baseline + 15 = 80 dB.
    for second in range(0, 400, 2):
        detector.process(_at(second), 65.0)
    assert detector.diagnostics()["threshold_db"] >= 79.0
    assert detector.process(_at(402), 72.0) == []
    events = detector.process(_at(404), 82.0)
    assert [event.kind for event in events] == ["sound"]


def test_noise_detector_warmup_suppresses_startup_spike():
    detector = LiveNoiseDetector(threshold_db=55.0, warmup_samples=2)
    assert detector.process(_at(0), 80.0) == []
    assert detector.process(_at(2), 80.0) == []
    events = detector.process(_at(4), 35.0)
    assert events == []


def test_environment_detector_confirms_and_rearms_with_hysteresis():
    detector = LiveEnvironmentDetector(
        temperature_min=16.0,
        temperature_max=26.0,
        humidity_min=25.0,
        humidity_max=70.0,
        confirm_samples=3,
    )
    # Two samples are not enough; third confirms one high-temperature alert.
    assert detector.process(_at(0), temperature_c=30.0, humidity=50.0) == []
    assert detector.process(_at(2), temperature_c=30.0, humidity=50.0) == []
    events = detector.process(_at(4), temperature_c=30.0, humidity=50.0)
    assert [event.kind for event in events] == ["temperature_high"]
    assert events[0].attributes["temperature"] == 30.0
    assert events[0].attributes["temperature_max"] == 26.0
    assert events[0].source == "live_environment"

    # Stays active without repeating while still above max (even within hysteresis).
    assert detector.process(_at(6), temperature_c=31.0, humidity=50.0) == []
    assert detector.process(_at(8), temperature_c=25.7, humidity=50.0) == []
    # Clearly back in range re-arms...
    assert detector.process(_at(10), temperature_c=22.0, humidity=50.0) == []
    # ...so a new excursion triggers again.
    events = []
    for index in range(3):
        events += detector.process(
            _at(12 + index * 2), temperature_c=29.0, humidity=50.0
        )
    assert [event.kind for event in events] == ["temperature_high"]


def test_environment_detector_low_humidity_and_low_temperature():
    detector = LiveEnvironmentDetector(confirm_samples=2)
    for index in range(2):
        events = detector.process(
            _at(index * 2), temperature_c=10.0, humidity=15.0
        )
    kinds = {event.kind for event in events}
    assert kinds == {"temperature_low", "humidity_low"}
    attributes = {event.kind: event.attributes for event in events}
    assert attributes["humidity_low"]["humidity"] == 15.0
    assert attributes["temperature_low"]["temperature_min"] == 16.0


def test_environment_detector_illuminance_high_only():
    detector = LiveEnvironmentDetector(
        illuminance_max=50.0, confirm_samples=2, illuminance_hysteresis=5.0
    )
    assert detector.process(_at(0), temperature_c=22.0, illuminance=100.0) == []
    events = detector.process(_at(2), temperature_c=22.0, illuminance=100.0)
    assert [event.kind for event in events] == ["illuminance_high"]
    assert events[0].attributes["illuminance"] == 100.0
    assert events[0].attributes["illuminance_max"] == 50.0
    assert "illuminance_min" not in events[0].attributes

    # Still bright / within hysteresis: no repeat.
    assert detector.process(_at(4), temperature_c=22.0, illuminance=90.0) == []
    assert detector.process(_at(6), temperature_c=22.0, illuminance=47.0) == []
    # Clearly dark re-arms.
    assert detector.process(_at(8), temperature_c=22.0, illuminance=5.0) == []
    events = []
    for index in range(2):
        events += detector.process(
            _at(10 + index * 2), temperature_c=22.0, illuminance=80.0
        )
    assert [event.kind for event in events] == ["illuminance_high"]

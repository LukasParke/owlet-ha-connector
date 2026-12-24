"""Unit tests for the decoupled comfort and safety evaluations."""

from __future__ import annotations

from custom_components.owlet_connect.comfort import (
    ComfortSettings,
    comfort_attributes,
    comfort_settings_from_entry,
    evaluate_comfort,
    evaluate_safety,
    format_temperature,
    format_temperature_range,
    safety_attributes,
)


class _Entry:
    def __init__(self, options=None, data=None):
        self.options = options or {}
        self.data = data or {}


def test_comfort_settings_defaults_are_sane():
    settings = ComfortSettings()
    assert settings.temperature_min_c == 16.0
    assert settings.temperature_max_c == 26.0
    assert settings.humidity_min == 25.0
    assert settings.humidity_max == 70.0
    assert settings.illuminance_max_lx == 50.0
    assert settings.noise_max_db == 50.0
    assert settings.ideal_temperature_min_c == 20.0
    assert settings.ideal_temperature_max_c == 22.0
    assert settings.ideal_humidity_min == 40.0
    assert settings.ideal_humidity_max == 60.0
    assert settings.ideal_illuminance_max_lx == 10.0
    assert settings.ideal_noise_max_db == 45.0


def test_comfort_settings_from_entry_overrides_and_fallbacks():
    entry = _Entry(
        options={
            "comfort_temperature_min": 17.0,
            "comfort_temperature_max": 24.0,
            "comfort_humidity_min": 30.0,
            "comfort_humidity_max": 65.0,
            "comfort_illuminance_max": 25.0,
            "comfort_ideal_temperature_min": 19.0,
            "comfort_ideal_temperature_max": 23.0,
            "comfort_ideal_humidity_min": 35.0,
            "comfort_ideal_humidity_max": 55.0,
            "sound_threshold_db": 55.0,
        }
    )
    settings = comfort_settings_from_entry(entry)
    assert settings.temperature_min_c == 17.0
    assert settings.temperature_max_c == 24.0
    assert settings.humidity_min == 30.0
    assert settings.humidity_max == 65.0
    assert settings.illuminance_max_lx == 25.0
    assert settings.noise_max_db == 55.0
    assert settings.ideal_temperature_min_c == 19.0
    assert settings.ideal_temperature_max_c == 23.0
    assert settings.ideal_humidity_min == 35.0
    assert settings.ideal_humidity_max == 55.0

    # Inverted ranges and invalid numbers fall back to sane defaults.
    bad = _Entry(
        options={
            "comfort_temperature_min": 30.0,
            "comfort_temperature_max": 10.0,
            "comfort_humidity_min": "nope",
            "comfort_humidity_max": 10.0,
        }
    )
    fallback = comfort_settings_from_entry(bad)
    assert fallback.temperature_min_c == 16.0
    assert fallback.temperature_max_c == 26.0
    assert fallback.humidity_min == 25.0
    assert fallback.humidity_max == 70.0


def test_comfort_ideal_rating():
    result = evaluate_comfort(
        temperature_c=21.0,
        humidity=50.0,
        illuminance_lx=5.0,
        noise_db=35.0,
        temperature_unit="°C",
    )
    assert result.state == "Ideal"
    assert result.rating == "ideal"
    assert result.issues == ()
    assert result.issue_labels == ()
    assert result.advisories == ()
    assert "Ideal for sleep" in result.summary
    assert result.temperature_status == "ideal"
    assert result.humidity_status == "ideal"
    assert result.brightness_status == "ideal"
    assert result.noise_status == "ideal"
    # Safety is a separate result; comfort attributes do not carry a safe flag.
    assert "safe" not in comfort_attributes(result)
    safety = evaluate_safety(temperature_c=21.0, humidity=50.0)
    assert safety.status == "safe"
    assert safety.safe is True
    assert safety.issues == ()
    assert safety_attributes(safety) == {
        "safe": True,
        "safety_status": "safe",
        "safety_issues": [],
        "safety_issue_labels": [],
        "safety_summary": (
            "Safe: temperature and humidity are within safe limits "
            "(21.0°C, 50.0% humidity)"
        ),
    }


def test_comfort_good_with_advisories():
    result = evaluate_comfort(
        temperature_c=18.0,
        humidity=68.0,
        illuminance_lx=30.0,
        noise_db=48.0,
        temperature_unit="°C",
    )
    assert result.state == (
        "Cooler than ideal, More humid than ideal, Brighter than ideal, "
        "Louder than ideal"
    )
    assert result.rating == "good"
    assert result.issues == ()
    assert result.issue_labels == ()
    assert result.temperature_status == "cooler_than_ideal"
    assert result.humidity_status == "more_humid_than_ideal"
    assert result.brightness_status == "brighter_than_ideal"
    assert result.noise_status == "louder_than_ideal"
    assert len(result.advisories) == 4
    assert result.summary.startswith("Good, but ")
    assert "cooler than ideal (20–22°C)" in result.summary
    # Advisory-only comfort excursions stay within the safe limits.
    safety = evaluate_safety(temperature_c=18.0, humidity=68.0)
    assert safety.status == "safe"
    assert safety.safe is True
    assert safety.issues == ()


def test_comfort_issues_combine_all_metrics():
    result = evaluate_comfort(
        temperature_c=30.0,
        humidity=85.0,
        illuminance_lx=500.0,
        noise_db=70.0,
        temperature_unit="°C",
    )
    assert result.state == "Too hot, Too humid, Too bright, Too noisy"
    assert result.rating == "uncomfortable"
    assert result.issues == (
        "too_hot",
        "too_humid",
        "too_bright",
        "too_noisy",
    )
    assert result.issue_labels == (
        "Too hot",
        "Too humid",
        "Too bright",
        "Too noisy",
    )
    assert result.advisories == ()
    assert result.summary.startswith("Uncomfortable: ")

    cold = evaluate_comfort(temperature_c=10.0, humidity=10.0)
    assert cold.state == "Too cold, Too dry"
    assert cold.rating == "uncomfortable"
    assert cold.issues == ("too_cold", "too_dry")


def test_comfort_and_safety_are_decoupled():
    # Bright and noisy (for example lights on, baby crying) are uncomfortable
    # but never unsafe.
    comfort = evaluate_comfort(
        temperature_c=21.0,
        humidity=50.0,
        illuminance_lx=200.0,
        noise_db=65.0,
        temperature_unit="°C",
    )
    assert comfort.state == "Too bright, Too noisy"
    assert comfort.rating == "uncomfortable"
    assert comfort.issues == ("too_bright", "too_noisy")
    safety = evaluate_safety(temperature_c=21.0, humidity=50.0)
    assert safety.status == "safe"
    assert safety.safe is True
    assert safety.issues == ()

    # Temperature/humidity safety issues are evaluated independently of
    # comfort advisories and issues.
    unsafe = evaluate_safety(
        temperature_c=30.0, humidity=10.0, temperature_unit="°C"
    )
    assert unsafe.status == "unsafe"
    assert unsafe.safe is False
    assert unsafe.issues == ("too_hot", "too_dry")
    assert unsafe.issue_labels == ("Too hot", "Too dry")
    assert unsafe.summary.startswith("Unsafe: ")
    assert "30.0°C is above the safe maximum (16–26°C)" in unsafe.summary
    assert "10.0% is below the safe minimum (25%)" in unsafe.summary

    # No core readings -> safety unknown, never guessed.
    unknown = evaluate_safety()
    assert unknown.status == "unknown"
    assert unknown.safe is None
    assert unknown.summary == "No temperature or humidity data for safety evaluation yet"

    # A single available core reading still yields a safety verdict.
    temp_only = evaluate_safety(temperature_c=21.0)
    assert temp_only.status == "safe"
    assert temp_only.safe is True
    assert temp_only.summary.startswith("Safe: measured readings are")


def test_comfort_fahrenheit_formatting_and_attributes():
    settings = ComfortSettings()
    result = evaluate_comfort(
        temperature_c=21.0,
        humidity=50.0,
        illuminance_lx=5.0,
        noise_db=35.0,
        wifi_signal_dbm=-55.0,
        settings=settings,
        temperature_unit="°F",
    )
    assert result.state == "Ideal"
    assert result.temperature_unit == "°F"
    assert result.temperature_display == 69.8
    assert result.summary.startswith("Ideal for sleep (69.8°F")

    attrs = comfort_attributes(result)
    assert "safe" not in attrs
    assert attrs["rating"] == "ideal"
    assert attrs["temperature"] == 69.8
    assert attrs["temperature_c"] == 21.0
    assert attrs["temperature_f"] == 69.8
    assert attrs["temperature_unit"] == "°F"
    assert attrs["ideal_temperature_range"] == "68–72°F"
    assert attrs["safe_temperature_range"] == "61–79°F"
    assert attrs["ideal_temperature_min"] == 68.0
    assert attrs["ideal_temperature_max"] == 71.6
    assert attrs["safe_temperature_min"] == 60.8
    assert attrs["safe_temperature_max"] == 78.8
    assert attrs["ideal_humidity_range"] == "40–60%"
    assert attrs["safe_humidity_range"] == "25–70%"
    assert attrs["ideal_brightness_max_lx"] == 10.0
    assert attrs["safe_brightness_max_lx"] == 50.0
    assert attrs["ideal_noise_max_db"] == 45.0
    assert attrs["safe_noise_max_db"] == 50.0
    assert attrs["wifi_signal_dbm"] == -55.0

    safety = evaluate_safety(
        temperature_c=30.0,
        humidity=50.0,
        settings=settings,
        temperature_unit="°F",
    )
    assert safety.status == "unsafe"
    assert safety.safe is False
    assert "86.0°F is above the safe maximum (61–79°F)" in safety.summary

    # Imperial range formatting rounds neatly.
    assert format_temperature(21.0, "°F", decimals=1) == "69.8°F"
    assert format_temperature_range(20.0, 22.0, "°F") == "68–72°F"
    assert format_temperature_range(16.0, 26.0, "°C") == "16–26°C"


def test_comfort_unknown_and_partial_data():
    empty = evaluate_comfort()
    assert empty.state is None
    assert empty.rating == "unknown"
    assert empty.summary == "No room environment data available yet"
    attrs = comfort_attributes(empty)
    assert attrs["rating"] == "unknown"
    assert "safe" not in attrs

    # Ideal temperature alone is not enough to claim an Ideal rating.
    partial = evaluate_comfort(temperature_c=21.0)
    assert partial.state == "Good"
    assert partial.rating == "good"
    assert partial.issues == ()
    assert partial.advisories == ()
    assert partial.temperature_status == "ideal"
    assert partial.humidity_status is None
    assert "not both measured" in partial.summary

    # Missing optional brightness does not block Ideal with temp + humidity.
    cloud_only = evaluate_comfort(
        temperature_c=21.0, humidity=50.0, noise_db=35.0
    )
    assert cloud_only.state == "Ideal"
    assert cloud_only.rating == "ideal"
    assert cloud_only.brightness_status is None

"""Checks that entity metadata uses native Home Assistant types/formatting."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

from custom_components.owlet_connect.sensor import (
    BRIDGE_SENSOR_SPECS,
    CLOUD_SENSOR_SPECS,
    LIVE_SENSOR_SPECS,
    NATIVE_SENSOR_SPECS,
    _suggested_precision,
)


def _cloud(key):
    return next(spec for spec in CLOUD_SENSOR_SPECS if spec.key == key)


def _live(key):
    return next(spec for spec in LIVE_SENSOR_SPECS if spec.key == key)


def _bridge(key):
    return next(spec for spec in BRIDGE_SENSOR_SPECS if spec.key == key)


def _native(attr):
    return next(spec for spec in NATIVE_SENSOR_SPECS if spec.attr == attr)


def test_cloud_sensor_native_types_and_precision():
    temp = _cloud("env_temperature_avg")
    assert temp.device_class is SensorDeviceClass.TEMPERATURE
    assert temp.state_class is SensorStateClass.MEASUREMENT
    assert _suggested_precision(temp) == 1

    assert _suggested_precision(_cloud("env_humidity_avg")) == 1
    noise = _cloud("env_noise_avg")
    assert noise.device_class is SensorDeviceClass.SOUND_PRESSURE
    assert _suggested_precision(noise) == 1
    # Weekly/history environment sensors share the same native types.
    for key in (
        "env_temperature_weekly_min",
        "env_temperature_weekly_max",
        "env_temperature_history_avg",
    ):
        assert _cloud(key).device_class is SensorDeviceClass.TEMPERATURE
        assert _suggested_precision(_cloud(key)) == 1
    assert _suggested_precision(_cloud("env_humidity_history_avg")) == 1
    assert _suggested_precision(_cloud("env_noise_weekly_max")) == 1

    # Durations are native DURATION sensors in minutes with 0 decimals.
    total = _cloud("total_sleep_minutes")
    assert total.unit == "min"
    assert total.device_class is SensorDeviceClass.DURATION
    assert _suggested_precision(total) == 0
    quiet = _cloud("cry_quiet_time")
    assert quiet.unit == "min"
    assert quiet.device_class is SensorDeviceClass.DURATION
    assert quiet.state_class is SensorStateClass.MEASUREMENT
    assert _suggested_precision(quiet) == 0

    # Age uses Home Assistant's native week unit; counts/percentages show no decimals.
    age = _cloud("age_in_weeks")
    assert age.unit == "w"
    assert age.state_class is SensorStateClass.MEASUREMENT
    assert _suggested_precision(age) == 0
    assert _suggested_precision(_cloud("wakings")) == 0
    assert _suggested_precision(_cloud("deep_sleep_pct_avg")) == 0
    assert _suggested_precision(_cloud("pulse_rate_weekly_avg")) == 0

    # Text/enum-like grades stay plain sensors without bogus units.
    assert _cloud("sleep_grade").unit is None
    assert _cloud("sleep_grade").state_class is None


def test_live_sensor_native_types():
    sleep_state = _live("ss")
    assert sleep_state.device_class is SensorDeviceClass.ENUM
    assert sleep_state.options == ("unknown", "awake", "light_sleep", "deep_sleep")

    body_position = _live("bp")
    assert body_position.device_class is SensorDeviceClass.ENUM
    assert body_position.kind == "body_position"
    assert "on_back" in body_position.options
    assert "unknown" in body_position.options
    assert body_position.state_class is None

    skin = _live("st")
    assert skin.device_class is SensorDeviceClass.TEMPERATURE
    assert _suggested_precision(skin) == 1
    assert _suggested_precision(_live("ox")) == 0
    assert _suggested_precision(_live("hr")) == 0
    assert _suggested_precision(_live("bat")) == 0

    rssi = _live("rsi")
    assert rssi.unit == "dBm"
    assert rssi.device_class is SensorDeviceClass.SIGNAL_STRENGTH
    assert rssi.state_class is SensorStateClass.MEASUREMENT
    assert rssi.diagnostic is True
    assert rssi.enabled_default is False


def test_bridge_and_native_live_sensor_native_types():
    for spec in (
        _bridge("temperature"),
        _native("temperature"),
    ):
        assert spec.device_class is SensorDeviceClass.TEMPERATURE
        assert spec.state_class is SensorStateClass.MEASUREMENT
        assert _suggested_precision(spec) == 1

    for spec in (_bridge("humidity"), _native("humidity")):
        assert spec.device_class is SensorDeviceClass.HUMIDITY
        assert _suggested_precision(spec) == 1

    for spec in (_bridge("noise"), _native("sound_level")):
        assert spec.device_class is SensorDeviceClass.SOUND_PRESSURE
        assert _suggested_precision(spec) == 1

    for spec in (_bridge("brightness"), _native("illuminance")):
        assert spec.device_class is SensorDeviceClass.ILLUMINANCE
        assert _suggested_precision(spec) == 0

    for spec in (_bridge("wifi_rssi"), _native("wifi_signal")):
        assert spec.unit == "dBm"
        assert spec.device_class is SensorDeviceClass.SIGNAL_STRENGTH
        assert spec.diagnostic is True
        assert _suggested_precision(spec) == 0


def test_today_live_and_bridge_labels_are_distinct():
    assert _cloud("env_temperature_avg").name == "Room temperature (today avg)"
    assert _cloud("env_humidity_avg").name == "Room humidity (today avg)"
    assert _cloud("env_noise_avg").name == "Room noise (today avg)"
    assert _native("temperature").name == "Room temperature (live)"
    assert _native("humidity").name == "Room humidity (live)"
    assert _native("sound_level").name == "Room noise (live)"
    assert _native("illuminance").name == "Room brightness (live)"
    assert _native("wifi_signal").name == "Camera Wi-Fi signal (live)"
    assert _bridge("temperature").name == "Room temperature (bridge)"
    assert _bridge("wifi_rssi").name == "Camera Wi-Fi signal (bridge)"

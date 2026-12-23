"""Contract tests between the declarative specs and extraction output."""

from __future__ import annotations

from custom_components.owlet_connect.extract import (
    extract_clip_metrics,
    extract_cloud_profile,
    parse_clips,
)
from custom_components.owlet_connect.sensor_specs import (
    BRIDGE_SENSOR_SPECS,
    CLOUD_SENSOR_SPECS,
    LIVE_SENSOR_SPECS,
    NATIVE_SENSOR_SPECS,
)
from custom_components.owlet_connect.statistics_backfill import (
    _ENV_SPECS,
    _SLEEP_SPECS,
)

from .conftest import CLIPS, INSIGHTS, SLEEP_SESSIONS, SLEEP_WINDOW


def _full_metrics() -> dict:
    metrics, _groups = extract_cloud_profile(INSIGHTS, SLEEP_WINDOW, SLEEP_SESSIONS)
    metrics.update(extract_clip_metrics(parse_clips({"clips": CLIPS})))
    return metrics


def test_cloud_spec_keys_and_attributes_are_extracted():
    metrics = _full_metrics()
    spec_keys = {spec.key for spec in CLOUD_SENSOR_SPECS}
    assert len(spec_keys) == len(CLOUD_SENSOR_SPECS)
    missing = spec_keys - set(metrics)
    assert not missing, f"sensor specs without extracted metrics: {sorted(missing)}"
    attr_keys = {
        metric_key
        for spec in CLOUD_SENSOR_SPECS
        for metric_key, _attr_name in spec.attributes
    }
    missing_attrs = attr_keys - set(metrics)
    assert not missing_attrs, f"attribute metrics not extracted: {sorted(missing_attrs)}"


def test_cloud_sensor_groups_and_names_are_consistent():
    valid_groups = {"sleep", "health", "camera", "cry", "clips", "window", "sessions"}
    groups = {spec.group for spec in CLOUD_SENSOR_SPECS}
    assert groups <= valid_groups
    names = [spec.name for spec in CLOUD_SENSOR_SPECS]
    assert len(names) == len(set(names)), "duplicate cloud sensor names"
    for spec in CLOUD_SENSOR_SPECS:
        attr_names = [attr for _key, attr in spec.attributes]
        assert len(attr_names) == len(set(attr_names)), spec.key


def test_backfill_specs_match_sensor_specs():
    by_key = {spec.key: spec for spec in CLOUD_SENSOR_SPECS}
    for key, name, unit in _SLEEP_SPECS:
        assert key in by_key
        assert by_key[key].name == name
        assert by_key[key].unit == unit
    for prefix, _unit_hint, _name in _ENV_SPECS:
        # Backfill imports statistics for the primary today-average entity.
        assert f"{prefix}_avg" in by_key


def test_live_native_and_bridge_specs_have_unique_keys():
    for specs in (LIVE_SENSOR_SPECS, NATIVE_SENSOR_SPECS, BRIDGE_SENSOR_SPECS):
        keys = [getattr(spec, "key", getattr(spec, "attr", None)) for spec in specs]
        assert all(keys)
        assert len(keys) == len(set(keys))

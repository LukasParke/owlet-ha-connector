"""Backfill Home Assistant long-term statistics from Owlet cloud history.

Owlet's cloud stores hourly room-environment history (``hourlyHistory``) and
seven days of daily aggregates (``sevenDay``) for the camera, plus one sleep
report per night (``morningReports``). Home Assistant normally only starts
recording long-term statistics from the moment an entity is added, which
leaves new installations with empty history graphs. This module imports the
history Owlet already has into the recorder, using
``recorder.statistics.async_import_statistics`` for the existing sensor
entities (same statistic_id, so the built-in history/statistics views show the
backfilled data).

Imports are idempotent (a point already imported with the same values is
skipped), unit-converted to the sensor's current unit, and tolerated errors
never break the integration.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import DOMAIN
from .coordinator import OwletRuntimeData
from .extract import parse_date, parse_dt

_LOGGER = logging.getLogger(__name__)

# (metrics prefix, target unit / unit class hint, entity name)
_ENV_SPECS: tuple[tuple[str, str, str], ...] = (
    ("env_temperature", "temperature", "Room temperature"),
    ("env_humidity", "humidity", "Room humidity"),
    ("env_noise", "noise", "Room noise"),
)

# Sleep morning-report sensor keys, their entity names and fixed units.
_SLEEP_SPECS: tuple[tuple[str, str, str | None], ...] = (
    ("total_sleep_minutes", "Total sleep", "min"),
    ("wakings", "Night wakings", None),
    ("longest_sleep_segment_minutes", "Longest sleep segment", "min"),
    ("deep_sleep_minutes", "Deep sleep", "min"),
    ("light_sleep_minutes", "Light sleep", "min"),
    ("awake_minutes", "Awake time", "min"),
)

_STATISTIC_MEAN_TYPE: Any = None
_STATISTIC_MEAN_TYPE_LOADED = False


def _mean_type() -> Any:
    """Return recorder StatisticMeanType.ARITHMETIC when available (HA 2026+)."""
    global _STATISTIC_MEAN_TYPE, _STATISTIC_MEAN_TYPE_LOADED
    if not _STATISTIC_MEAN_TYPE_LOADED:
        _STATISTIC_MEAN_TYPE_LOADED = True
        try:
            from homeassistant.components.recorder.models import (  # type: ignore[attr-defined]
                StatisticMeanType,
            )

            _STATISTIC_MEAN_TYPE = StatisticMeanType.ARITHMETIC
        except (ImportError, AttributeError):  # HA < 2026.4
            _STATISTIC_MEAN_TYPE = None
    return _STATISTIC_MEAN_TYPE


def _build_metadata(
    statistic_id: str,
    name: str,
    unit: str | None,
    unit_class: str | None,
) -> dict[str, Any]:
    """Metadata accepted by both HA 2025.x and 2026.x import_statistics."""
    metadata: dict[str, Any] = {
        "statistic_id": statistic_id,
        "source": "recorder",
        "name": name,
        "unit_of_measurement": unit,
        "has_mean": True,
        "has_sum": False,
    }
    mean_type = _mean_type()
    if mean_type is not None:
        metadata["mean_type"] = mean_type
        metadata["unit_class"] = unit_class
    return metadata


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _floor_utc_hour(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(
        minute=0, second=0, microsecond=0
    )


def _state_unit(hass: HomeAssistant, entity_id: str) -> str | None:
    state = hass.states.get(entity_id)
    if state is not None:
        unit = state.attributes.get("unit_of_measurement")
        if isinstance(unit, str) and unit:
            return unit
    return None


def _entity_id(
    hass: HomeAssistant, entry_id: str, profile_id: str, key: str
) -> str | None:
    from homeassistant.helpers import entity_registry as er

    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_profile_{profile_id}_{key}"
    )


def _import_points(
    hass: HomeAssistant,
    runtime: OwletRuntimeData,
    import_fn: Callable[..., None],
    *,
    entity_id: str,
    name: str,
    unit: str | None,
    unit_class: str | None,
    points: list[dict[str, Any]],
) -> None:
    """Import points that are new or changed since the previous run."""
    if not points:
        return
    by_start: dict[datetime, dict[str, Any]] = {}
    for point in points:
        try:
            float(point["mean"])
            float(point["min"])
            float(point["max"])
        except (KeyError, TypeError, ValueError):
            continue
        start = point["start"]
        if not isinstance(start, datetime) or start.tzinfo is None:
            continue
        by_start[start] = {
            "start": start,
            "mean": float(point["mean"]),
            "min": float(point["min"]),
            "max": float(point["max"]),
        }
    fresh: list[dict[str, Any]] = []
    fresh_keys: list[tuple[str, str]] = []
    for start in sorted(by_start):
        stat = by_start[start]
        key = (entity_id, start.isoformat())
        signature = (stat["mean"], stat["min"], stat["max"])
        if runtime.backfill_seen.get(key) == signature:
            continue
        fresh.append(stat)
        fresh_keys.append(key)
    if not fresh:
        return
    metadata = _build_metadata(entity_id, name, unit, unit_class)
    import_fn(hass, metadata, fresh)
    for key, stat in zip(fresh_keys, fresh):
        runtime.backfill_seen[key] = (stat["mean"], stat["min"], stat["max"])


def _temperature_unit_from_metric(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        text = value.strip().upper()
        if text.startswith("C"):
            return "°C"
        if text.startswith("F"):
            return "°F"
    return None


def _env_points(
    hass: HomeAssistant,
    metrics: dict[str, Any],
    prefix: str,
    *,
    temperature_unit: str | None = None,
) -> tuple[list[dict[str, Any]], str, str | None]:
    """Build hourly/daily statistic points for one environment metric.

    Returns ``(points, target_unit, unit_class)``.
    """
    api_unit = _temperature_unit_from_metric(metrics.get("env_temperature_unit"))
    now = dt_util.utcnow()
    points: list[dict[str, Any]] = []
    covered_dates: set[str] = set()

    if prefix == "env_temperature":
        # The imported statistics must use the same unit as the sensor entity
        # state (HA converts the temperature sensor to the configured unit
        # system), so the caller passes that unit when known.
        target_unit = temperature_unit or str(hass.config.units.temperature_unit)
        source_unit = api_unit or target_unit
        unit_class = "temperature"

        def convert(value: float) -> float:
            if source_unit == target_unit:
                return value
            try:
                return float(
                    TemperatureConverter.convert(value, source_unit, target_unit)
                )
            except Exception:  # noqa: BLE001 - fall back to raw value
                return value
    elif prefix == "env_humidity":
        target_unit = "%"
        unit_class = None

        def convert(value: float) -> float:
            return value
    else:
        target_unit = "dB"
        unit_class = None

        def convert(value: float) -> float:
            return value

    hourly = metrics.get(f"{prefix}_hourly")
    if isinstance(hourly, list):
        for item in hourly:
            if not isinstance(item, dict):
                continue
            value = _to_float(item.get("value"))
            parsed = parse_dt(item.get("dateTime"))
            if value is None or parsed is None:
                continue
            start = _floor_utc_hour(parsed)
            if start > now + timedelta(minutes=1):
                continue
            covered_dates.add(dt_util.as_local(parsed).date().isoformat())
            converted = convert(value)
            points.append(
                {
                    "start": start,
                    "mean": converted,
                    "min": converted,
                    "max": converted,
                }
            )

    today_local = dt_util.now().date()
    daily = metrics.get(f"{prefix}_daily")
    if isinstance(daily, list):
        for day in daily:
            if not isinstance(day, dict):
                continue
            day_date = parse_date(day.get("date"))
            if day_date is None:
                continue
            date_text = day_date.isoformat()
            if date_text in covered_dates or day_date >= today_local:
                continue
            avg = _to_float(day.get("avg"))
            if avg is None:
                continue
            low = _to_float(day.get("min"))
            high = _to_float(day.get("max"))
            local_noon = dt_util.start_of_local_day(day_date) + timedelta(hours=12)
            start = _floor_utc_hour(local_noon)
            if start > now:
                continue
            points.append(
                {
                    "start": start,
                    "mean": convert(avg),
                    "min": convert(low) if low is not None else convert(avg),
                    "max": convert(high) if high is not None else convert(avg),
                }
            )
    return points, target_unit, unit_class


def _sleep_points(
    raw_insights: Any,
) -> dict[str, list[dict[str, Any]]]:
    """Daily statistic points for the sleep-report sensors."""
    result: dict[str, list[dict[str, Any]]] = {
        key: [] for key, _name, _unit in _SLEEP_SPECS
    }
    if not isinstance(raw_insights, dict):
        return result
    reports = raw_insights.get("morningReports")
    if not isinstance(reports, list):
        return result
    now = dt_util.utcnow()
    for report in reports:
        if not isinstance(report, dict):
            continue
        day: date | None = parse_date(report.get("reportDateStart"))
        if day is None:
            end_day = parse_date(report.get("reportDateEnd"))
            day = end_day - timedelta(days=1) if end_day else None
        if day is None:
            continue
        local_noon = dt_util.start_of_local_day(day) + timedelta(hours=12)
        start = _floor_utc_hour(local_noon)
        if start > now:
            continue
        durations = (
            report.get("sleepStateDurationsMinutes")
            if isinstance(report.get("sleepStateDurationsMinutes"), dict)
            else {}
        )
        values = {
            "total_sleep_minutes": _to_float(report.get("totalSleepMinutes")),
            "wakings": _to_float(report.get("wakings")),
            "longest_sleep_segment_minutes": _to_float(
                report.get("longestSleepSegmentMinutes")
            ),
            "deep_sleep_minutes": _to_float(durations.get("15")),
            "light_sleep_minutes": _to_float(durations.get("8")),
            "awake_minutes": _to_float(durations.get("1")),
        }
        for key, value in values.items():
            if value is None:
                continue
            result[key].append(
                {"start": start, "mean": value, "min": value, "max": value}
            )
    return result


def _backfill_profile(
    hass: HomeAssistant,
    runtime: OwletRuntimeData,
    import_fn: Callable[..., None],
    profile: Any,
) -> None:
    entry_id = runtime.entry_id
    profile_id = profile.id
    metrics = profile.metrics if isinstance(profile.metrics, dict) else {}

    for prefix, _unit_hint, name in _ENV_SPECS:
        entity_id = _entity_id(hass, entry_id, profile_id, f"{prefix}_avg")
        if entity_id is None:
            continue
        state_unit = _state_unit(hass, entity_id)
        points, unit, unit_class = _env_points(
            hass,
            metrics,
            prefix,
            temperature_unit=(
                state_unit
                if prefix == "env_temperature" and state_unit
                else None
            ),
        )
        if not points:
            continue
        try:
            _import_points(
                hass,
                runtime,
                import_fn,
                entity_id=entity_id,
                name=name,
                unit=unit,
                unit_class=unit_class,
                points=points,
            )
        except Exception as err:  # noqa: BLE001 - backfill must never break setup
            _LOGGER.debug("Could not backfill %s statistics: %s", entity_id, err)

    sleep_points = _sleep_points(profile.raw.get("insights"))
    for key, name, unit in _SLEEP_SPECS:
        points = sleep_points.get(key) or []
        if not points:
            continue
        entity_id = _entity_id(hass, entry_id, profile_id, key)
        if entity_id is None:
            continue
        state_unit = _state_unit(hass, entity_id)
        try:
            _import_points(
                hass,
                runtime,
                import_fn,
                entity_id=entity_id,
                name=name,
                unit=state_unit if state_unit is not None else unit,
                unit_class=None,
                points=points,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Could not backfill %s statistics: %s", entity_id, err)


async def async_backfill_runtime(
    hass: HomeAssistant, runtime: OwletRuntimeData
) -> None:
    """Import historical Owlet data into Home Assistant long-term statistics."""
    if not runtime.backfill_enabled:
        return
    if "recorder" not in hass.config.components:
        return
    async with runtime.backfill_lock:
        try:
            from homeassistant.components.recorder.statistics import (
                async_import_statistics,
            )
        except Exception as err:  # noqa: BLE001 - recorder unavailable
            _LOGGER.debug("Recorder statistics import is unavailable: %s", err)
            return
        cloud = runtime.cloud.data
        if cloud is None:
            return
        for profile in cloud.profile_data.values():
            try:
                _backfill_profile(hass, runtime, async_import_statistics, profile)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug(
                    "Statistics backfill failed for profile %s: %s",
                    profile.id,
                    err,
                )

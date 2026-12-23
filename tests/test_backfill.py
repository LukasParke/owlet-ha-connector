from __future__ import annotations

from datetime import datetime, timezone

import pytest
from homeassistant.core import HomeAssistant

from custom_components.owlet_connect.const import (
    CONF_BACKFILL,
    CONF_ENABLE_AYLA,
)
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .helpers import register_cloud as _register_cloud
from .integration_common import (
    _make_entry,
)


# ---------------------------------------------------------------------------
# v0.4.0: statistics backfill, polling cache, bridge, native streaming
# ---------------------------------------------------------------------------
async def test_backfill_imports_environment_and_sleep_statistics(
    hass: HomeAssistant, recorder_mock, aioclient_mock
):

    from homeassistant.components.recorder.statistics import statistics_during_period

    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await recorder_mock.async_block_till_done()

    start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    end = datetime(2026, 12, 23, tzinfo=timezone.utc)

    temp_stats = statistics_during_period(
        hass,
        start,
        end,
        {"sensor.owlet_emma_room_temperature_today_avg"},
        "hour",
        None,
        {"mean", "min", "max"},
    )["sensor.owlet_emma_room_temperature_today_avg"]
    def _by_time(rows):
        return {
            datetime.fromtimestamp(row["start"], tz=timezone.utc): row for row in rows
        }

    by_time = _by_time(temp_stats)
    # Hourly points 08:00/09:00 UTC (70/71 °F -> 21.11/21.67 °C)
    assert by_time[datetime(2026, 12, 22, 8, tzinfo=timezone.utc)]["mean"] == pytest.approx(21.111, abs=0.01)
    assert by_time[datetime(2026, 12, 22, 9, tzinfo=timezone.utc)]["mean"] == pytest.approx(21.667, abs=0.01)
    # Daily aggregates for 12-20 and 12-21 at local noon (20:00 UTC in PST)
    day20 = by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]
    assert day20["mean"] == pytest.approx(20.556, abs=0.01)  # 69 °F
    assert day20["min"] == pytest.approx(18.333, abs=0.01)  # 65 °F
    assert day20["max"] == pytest.approx(22.778, abs=0.01)  # 73 °F
    day21 = by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]
    assert day21["mean"] == pytest.approx(21.667, abs=0.01)  # 71 °F

    humidity_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_room_humidity_today_avg"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_room_humidity_today_avg"]
    humidity_by_time = _by_time(humidity_stats)
    assert humidity_by_time[datetime(2026, 12, 22, 8, tzinfo=timezone.utc)]["mean"] == 42.0
    assert humidity_by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]["mean"] == 40.0
    assert humidity_by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]["max"] == 50.0

    noise_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_room_noise_today_avg"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_room_noise_today_avg"]
    noise_by_time = _by_time(noise_stats)
    assert noise_by_time[datetime(2026, 12, 22, 9, tzinfo=timezone.utc)]["mean"] == 38.0
    assert noise_by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]["mean"] == 38.0

    # Sleep reports: two nights (2026-12-20 total sleep 500; 2026-12-21 612/3 wakings/...)
    sleep_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_total_sleep"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_total_sleep"]
    sleep_by_time = _by_time(sleep_stats)
    assert sleep_by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]["mean"] == 500.0
    assert sleep_by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]["mean"] == 612.0

    wakings_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_night_wakings"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_night_wakings"]
    wakings_by_time = _by_time(wakings_stats)
    assert wakings_by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]["mean"] == 3.0
    assert datetime(2026, 12, 20, 20, tzinfo=timezone.utc) not in wakings_by_time

    deep_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_deep_sleep"}, "hour", None, {"mean"}
    )["sensor.owlet_emma_deep_sleep"]
    assert _by_time(deep_stats)[
        datetime(2026, 12, 21, 20, tzinfo=timezone.utc)
    ]["mean"] == 287.0

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["backfill"]["enabled"] is True
    assert diag["backfill"]["imported_points"] > 0


async def test_backfill_can_be_disabled(recorder_mock, hass: HomeAssistant, aioclient_mock):

    from homeassistant.components.recorder.statistics import statistics_during_period

    entry = _make_entry(data={CONF_ENABLE_AYLA: False}, options={CONF_BACKFILL: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await recorder_mock.async_block_till_done()

    stats = statistics_during_period(
        hass,
        datetime(2026, 12, 19, tzinfo=timezone.utc),
        datetime(2026, 12, 23, tzinfo=timezone.utc),
        {"sensor.owlet_emma_room_temperature_today_avg"},
        "hour",
        None,
        {"mean"},
    )
    assert stats.get("sensor.owlet_emma_room_temperature_today_avg", []) == []
    assert entry.runtime_data.backfill_seen == {}

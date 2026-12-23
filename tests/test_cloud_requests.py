from __future__ import annotations

from datetime import timedelta

from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.owlet_connect.const import (
    CONF_ENABLE_AYLA,
    RESOURCE_REFRESH_SECONDS,
)
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    CLIPS,
    INSIGHTS,
)
from .helpers import (
    ACCOUNT_CLIPS_URL,
    CLIPS_RE,
    INSIGHTS_RE,
    PROD,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    sequence,
)
from .helpers import register_cloud as _register_cloud
from .integration_common import (
    _make_entry,
    _register_cloud_manual,
)


async def test_insights_sends_enum_temperature_unit_and_retries_reduced(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud_manual(aioclient_mock, insights=None, clips=CLIPS)
    aioclient_mock.get(
        INSIGHTS_RE,
        side_effect=sequence({"status": 400, "json": {"message": "Bad Request"}}, {"json": INSIGHTS}),
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The reduced request succeeded and all groups (incl. camera/cry) exist.
    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
    assert state is not None
    assert state.state != "unknown"
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"

    insights_calls = [
        call for call in aioclient_mock.mock_calls if call[1].path.endswith("/insights")
    ]
    assert len(insights_calls) == 2
    first_query = dict(insights_calls[0][1].query)
    second_query = dict(insights_calls[1][1].query)
    # The API rejects requests without Accept-Language.
    assert insights_calls[0][3]["Accept-Language"] == "en-US,en;q=0.9"
    assert insights_calls[1][3]["Accept-Language"] == "en-US,en;q=0.9"
    # The API expects the enum name (CELSIUS / FAHRENHEIT), never C / F.
    expected_unit = (
        "CELSIUS"
        if hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        else "FAHRENHEIT"
    )
    assert first_query["temperatureUnit"] == expected_unit
    assert first_query["morningReportDates"] == "false"
    assert first_query["sleepSummary"] == "true"
    assert first_query["cryReports"] == "true"
    assert "morningReportStartDate" in first_query
    # Matches the Dream app's Insights window: today - 7 .. today + 1.
    from datetime import timedelta as _timedelta
    today = dt_util.now().date()
    assert first_query["morningReportStartDate"] == (today - _timedelta(days=7)).isoformat()
    assert first_query["morningReportEndDate"] == (today + _timedelta(days=1)).isoformat()
    assert second_query["temperatureUnit"] == expected_unit
    assert second_query["morningReportDates"] == "false"
    assert second_query["morningReportEndDate"] == (today + _timedelta(days=1)).isoformat()
    assert "sleepSummary" not in second_query
    assert "cryReports" not in second_query
    assert "morningReportStartDate" not in second_query

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.debug["insights"] == "ok_reduced"
    assert "400" in profile.debug["insights_first_error"]
    assert "reduced_error" not in profile.debug
    assert "cameraSummary" in profile.debug["insights_keys"]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    diag_profile = diagnostics["cloud"]["profiles"][0]
    assert diag_profile["raw_insights"]["cameraSummary"]["environmentInsight"] == "Comfy room"
    assert diag_profile["debug"]["insights"] == "ok_reduced"


async def test_clips_fall_back_to_account_when_profile_list_is_empty(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    other_profile_clip = {
        **CLIPS[0],
        "name": "accounts/acct-key-1/profiles/other/clips/clip-x",
        "profile": "accounts/acct-key-1/profiles/other",
    }
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(
        ACCOUNT_CLIPS_URL, json={"clips": [*CLIPS, other_profile_clip]}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert len(profile.clips) == 2
    assert profile.debug["clips_profile"] == "ok (0 clip(s))"
    assert profile.debug["clips_account"] == "ok (3 total, 2 for profile)"
    assert profile.debug["clips_source"] == "account"
    assert profile.raw["clips_source"] == "account"
    assert entry.runtime_data.cloud.data.profile_data["profile-1"].metrics["clip_count"] == 2

    state = hass.states.get("camera.owlet_emma_camera")
    assert state is not None
    assert state.attributes["clip_count"] == 2
    assert state.attributes["clip_event"] == "crying"
    assert "clips_status" not in state.attributes


async def test_clips_fall_back_to_single_day_queries(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    today = dt_util.now().date()
    time_zone = hass.config.time_zone

    # Today's single-day query works (registered first: first match wins),
    # while the 7-day range / account list / other days fail.
    aioclient_mock.get(
        f"{PROD}/v2/accounts/uid-123456/profiles/profile-1/clips",
        params={
            "startDate": today.isoformat(),
            "endDate": (today + timedelta(days=1)).isoformat(),
            "timeZone": time_zone,
        },
        json={"clips": CLIPS},
    )
    aioclient_mock.get(CLIPS_RE, status=400, json={"message": "range too large"})
    _register_cloud_manual(aioclient_mock, clips=None)
    aioclient_mock.get(
        ACCOUNT_CLIPS_URL, status=500, json={"message": "server error"}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert len(profile.clips) == 2
    assert profile.debug["clips_profile"].startswith("error HTTP 400")
    assert profile.debug["clips_account"].startswith("error HTTP 500")
    assert profile.debug["clips_today"] == "ok (2 clip(s))"
    assert profile.debug["clips_source"] == "daily"
    assert profile.metrics["clip_count"] == 2
    assert profile.metrics["latest_clip_event"] == "crying"
    # The remaining days were probed too (single-day requests) and failed
    # with 400; they are recorded in the debug info.
    assert any(key.startswith("clips_day_") for key in profile.debug)


async def test_camera_exposes_clip_status_when_no_clips(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("camera.owlet_emma_camera")
    assert state is not None
    assert state.attributes["clip_count"] == 0
    assert state.attributes["clips"] == []
    assert state.attributes["clips_status"]["clips_profile"] == "ok (0 clip(s))"
    assert state.attributes["clips_status"]["clips_account"] == "ok (0 total, 0 for profile)"
    assert state.attributes["clips_status"]["clips_today"] == "ok (0 clip(s))"
    # No clips => no permanent unknown/zero clip sensors are created.
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip") is None
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip_event") is None

    # The exact empty clip bodies are captured for diagnostics (but kept out
    # of the compact camera state attributes).
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.debug["clips_profile_payload"] == '{"clips": []}'
    assert profile.debug["clips_account_payload"] == '{"clips": []}'
    assert "clips_profile_payload" not in state.attributes["clips_status"]
    assert "clips_account_payload" not in state.attributes["clips_status"]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    diag_profile = diagnostics["cloud"]["profiles"][0]
    assert diag_profile["debug"]["clips_profile_payload"] == '{"clips": []}'
    assert diag_profile["debug"]["clips_account_payload"] == '{"clips": []}'


async def test_account_clips_for_other_profile_are_recorded(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    other = {
        **CLIPS[0],
        "name": "accounts/acct-key-1/profiles/other/clips/clip-x",
        "profile": "accounts/acct-key-1/profiles/other",
    }
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": [other]})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.clips == []
    assert profile.debug["clips_account"] == "ok (1 total, 0 for profile)"
    assert profile.debug["clips_account_profiles"] == [
        "accounts/acct-key-1/profiles/other"
    ]


async def test_missing_sleep_window_and_sessions_are_recorded(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    # Registered first (first match wins) to override the default mocks.
    aioclient_mock.get(SLEEP_WINDOW_URL, status=404, json={"message": "not found"})
    aioclient_mock.get(SLEEP_SESSIONS_RE, status=404, json={"message": "not found"})
    _register_cloud_manual(aioclient_mock, clips=CLIPS)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.debug["sleep_window"] == "unavailable"
    assert profile.debug["sleep_sessions"] == "unavailable"
    assert profile.debug["insights"] == "ok"
    assert "camera" in profile.groups
    assert "window" not in profile.groups
    assert "sessions" not in profile.groups


# ---------------------------------------------------------------------------
# Polling cache / clip probe throttling
# ---------------------------------------------------------------------------
async def test_cloud_refresh_caches_static_resources(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cloud = entry.runtime_data.cloud
    assert cloud.update_interval == timedelta(seconds=300)

    def _calls(path: str) -> int:
        return len(
            [
                call
                for call in aioclient_mock.mock_calls
                if call[0].upper() == "GET" and call[1].path == path
            ]
        )

    assert _calls("/v2/accounts/uid-123456/profiles") == 1
    assert _calls("/v2/accounts/uid-123456/services") == 1
    assert _calls("/v2/accounts/uid-123456/profiles/profile-1/insights") == 1

    # Second refresh keeps the cached account/profiles/services/devices.
    await cloud.async_refresh()
    await hass.async_block_till_done()
    assert _calls("/v2/accounts/uid-123456/profiles") == 1
    assert _calls("/v2/accounts/uid-123456/services") == 1
    assert _calls("/v2/accounts/uid-123456/profiles/profile-1/insights") == 2
    assert cloud.data.debug["resources_cached"] is True

    # Once the cache is stale the static resources are fetched again.
    cloud._resources_refreshed_at = cloud._resources_refreshed_at - timedelta(
        seconds=RESOURCE_REFRESH_SECONDS + 1
    )
    await cloud.async_refresh()
    await hass.async_block_till_done()
    assert _calls("/v2/accounts/uid-123456/profiles") == 2
    assert _calls("/v2/accounts/uid-123456/services") == 2


async def test_clip_fallbacks_are_throttled_when_empty(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cloud = entry.runtime_data.cloud

    def _clip_calls() -> list:
        return [
            call
            for call in aioclient_mock.mock_calls
            if call[1].path.endswith("/clips")
        ]

    # First poll: profile 7-day list + account-wide list + today's daily probe.
    assert len(_clip_calls()) == 3
    profile = cloud.data.profile_data["profile-1"]
    assert profile.debug["clips_source"] == "empty"

    # Second poll: only the cheap profile list is queried; the heavier
    # fallbacks are skipped because the full probe ran recently.
    await cloud.async_refresh()
    await hass.async_block_till_done()
    assert len(_clip_calls()) == 4
    profile = cloud.data.profile_data["profile-1"]
    assert profile.debug["clips_probe"] == "skipped (full probe ran recently)"
    assert profile.clips == []
    assert cloud._clip_last_source["profile-1"] == "empty"

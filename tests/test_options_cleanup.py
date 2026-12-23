from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.owlet_connect.const import (
    CONF_ALERT_INTERVAL,
    CONF_AUTO_PREPARE_NATIVE,
    CONF_BACKFILL,
    CONF_BRIDGE_INTERVAL,
    CONF_BRIDGE_URL,
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_INTERVAL,
    CONF_LIVE_STREAM_URL,
    CONF_NATIVE_AUDIO,
    CONF_NATIVE_IDLE_TIMEOUT,
    CONF_NATIVE_KEEP_WARM,
    CONF_NATIVE_SENSORS,
    CONF_NATIVE_VIDEO,
    CONF_RUNTIME_PACKAGE,
)

from .conftest import (
    ACCOUNT,
    CLIPS,
    DEVICES,
    FIREBASE_SIGNIN,
    INSIGHTS,
    PROFILES,
    SERVICES,
    SLEEP_SESSIONS,
    SLEEP_WINDOW,
)
from .helpers import (
    ACCOUNT_CLIPS_URL,
    ACCOUNT_URL,
    BRIDGE_URL,
    CLIPS_RE,
    DEVICES_URL,
    EVENTS_RE,
    IDENTITY_RE,
    INSIGHTS_RE,
    PROFILES_URL,
    SERVICES_URL,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    sequence,
)
from .helpers import register_cloud as _register_cloud
from .integration_common import (
    _FakeNativeManager,
    _make_entry,
    _NotPreparedNativeManager,
    _open_options,
    _options_choose,
)


# ---------------------------------------------------------------------------
# Options flow: URL validation + bridge/native settings
# ---------------------------------------------------------------------------
async def test_options_flow_validates_urls_and_saves_bridge_settings(
    hass: HomeAssistant, aioclient_mock
):
    from .helpers import register_bridge

    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    register_bridge(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await _open_options(hass, entry.entry_id)
    result = await _options_choose(hass, result["flow_id"], "bridge")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bridge"

    bad_input = {
        CONF_BRIDGE_URL: "ftp://not-http",
        CONF_LIVE_STREAM_URL: "not-a-url",
        CONF_BRIDGE_INTERVAL: 10,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=bad_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_BRIDGE_URL: "invalid_bridge_url",
        CONF_LIVE_STREAM_URL: "invalid_live_stream_url",
    }
    # Nothing is persisted until Save & finish.
    assert entry.options == {
        CONF_AUTO_PREPARE_NATIVE: False,
        CONF_NATIVE_KEEP_WARM: False,
    }

    good_input = {
        CONF_BRIDGE_URL: f"{BRIDGE_URL}/",
        CONF_LIVE_STREAM_URL: "",
        CONF_BRIDGE_INTERVAL: 15,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=good_input
    )
    assert result["type"] is FlowResultType.MENU
    result = await _options_choose(hass, result["flow_id"], "native")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_NATIVE_VIDEO: True,
            CONF_NATIVE_AUDIO: True,
            CONF_NATIVE_SENSORS: True,
            CONF_NATIVE_KEEP_WARM: True,
            CONF_NATIVE_IDLE_TIMEOUT: 180,
            CONF_AUTO_PREPARE_NATIVE: False,
        },
    )
    assert result["type"] is FlowResultType.MENU
    result = await _options_choose(hass, result["flow_id"], "general")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_ENABLE_AYLA: False,
            CONF_ENABLE_CLIPS: True,
            CONF_BACKFILL: False,
            CONF_LIVE_INTERVAL: 30,
            CONF_CLOUD_INTERVAL: 300,
            CONF_ALERT_INTERVAL: 30,
        },
    )
    assert result["type"] is FlowResultType.MENU
    result = await _options_choose(hass, result["flow_id"], "save")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_BRIDGE_URL] == BRIDGE_URL
    assert entry.options[CONF_NATIVE_KEEP_WARM] is True
    assert entry.options[CONF_NATIVE_IDLE_TIMEOUT] == 180
    assert entry.options[CONF_BRIDGE_INTERVAL] == 15
    assert entry.options[CONF_BACKFILL] is False
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # Reloaded with the bridge: live sensors exist and the camera uses the bridge.
    assert hass.states.get("sensor.owlet_emma_room_temperature_bridge") is not None
    assert (
        hass.states.get("camera.owlet_emma_camera").attributes["stream_mode"]
        == "live_bridge"
    )


async def test_options_flow_handles_runtime_package_upload(
    hass: HomeAssistant, aioclient_mock, monkeypatch
):
    calls: list[str] = []
    bad_id = "00000000-0000-4000-8000-000000000001"
    good_id = "00000000-0000-4000-8000-000000000002"

    def fake_store(hass_arg, file_id):
        calls.append(file_id)
        if file_id == bad_id:
            raise ValueError("not a valid archive")

    monkeypatch.setattr(
        "custom_components.owlet_connect.config_flow._store_runtime_package",
        fake_store,
    )
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await _open_options(hass, entry.entry_id)
    result = await _options_choose(hass, result["flow_id"], "native")
    assert result["type"] is FlowResultType.FORM
    base_input = {
        CONF_NATIVE_VIDEO: True,
        CONF_NATIVE_AUDIO: False,
        CONF_NATIVE_SENSORS: True,
        CONF_NATIVE_KEEP_WARM: True,
        CONF_NATIVE_IDLE_TIMEOUT: 180,
        CONF_AUTO_PREPARE_NATIVE: False,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={**base_input, CONF_RUNTIME_PACKAGE: bad_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_runtime_package"}
    assert calls == [bad_id]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={**base_input, CONF_RUNTIME_PACKAGE: good_id},
    )
    assert result["type"] is FlowResultType.MENU
    assert calls == [bad_id, good_id]
    result = await _options_choose(hass, result["flow_id"], "save")
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The transient upload id is not persisted in the entry options.
    assert CONF_RUNTIME_PACKAGE not in entry.options
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_native_runtime_auto_prepare_scheduled_by_default(
    hass: HomeAssistant, aioclient_mock
):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_AUTO_PREPARE_NATIVE: True},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager",
            _NotPreparedNativeManager,
        ),
        patch(
            "custom_components.owlet_connect.async_prepare_native_runtime",
            new=AsyncMock(),
        ) as prepare,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert len(_FakeNativeManager.created) == 1
    prepare.assert_awaited_once()
    args, kwargs = prepare.call_args
    assert args[0] is hass
    assert args[1] is entry.runtime_data
    assert args[2] is _FakeNativeManager.created[0]
    assert args[3] == "profile-1"
    assert kwargs == {"allow_acquire": True}


async def test_native_runtime_auto_prepare_can_be_disabled(
    hass: HomeAssistant, aioclient_mock
):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_AUTO_PREPARE_NATIVE: False},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager",
            _NotPreparedNativeManager,
        ),
        patch(
            "custom_components.owlet_connect.async_prepare_native_runtime",
            new=AsyncMock(),
        ) as prepare,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    prepare.assert_not_awaited()
    assert entry.runtime_data.auto_prepare_native is False
    # No native package and auto-prepare off: no native entities are created.
    assert hass.states.get("sensor.owlet_emma_native_video_status") is None


async def test_stale_empty_entities_are_cleaned_up_and_only_data_shown(
    hass: HomeAssistant, aioclient_mock
):
    """Camera-only accounts: placeholder sleep/health/cry/window/clip sensors
    are removed from the registry instead of showing unknown/zero forever."""
    placeholder_insights = {
        "morningReports": [
            {
                "reportDateStart": "2026-12-21",
                "reportDateEnd": "2026-12-22",
                "sleepGrade": "NO_BIRTHDATE",
                "totalSleepMinutes": None,
                "wakings": None,
                "sleepStateDurationsMinutes": {},
            }
        ],
        "sleepSummary": {
            "sleepGradeInsight": "Enter birthdate",
            "nightDurationInsights": {
                "weeklyAvg": None,
                "trendInsight": "Enter their birthdate",
            },
            "nightWakingsInsights": {"wakingsAvg": None},
        },
        "healthSummary": {
            "todaysSummary": "Use your Dream Sock to unlock insights.",
            "sockWearingScore": 0,
            "ageInWeeks": None,
            "pulseRateInsights": {"weeklyAvg": None, "trendInsight": "No data"},
            "oxygenInsights": {"weeklyAvg": None, "trendInsight": "No data"},
        },
        "cameraSummary": INSIGHTS["cameraSummary"],
        "cryReport": {
            "nightWindowStart": "19:30",
            "nightWindowEnd": "07:30",
            "reportDateStart": "2026-12-22",
            "nightQuality": "In Progress...",
            "nightQualityGrade": "IN_PROGRESS",
            "cryInsightTitle": "Copper",
            "cryInsight": "Almost there!",
        },
    }
    placeholder_window = {
        "name": "accounts/acct-key-1/profiles/profile-1/sleep-window",
        "startTime": "2026-01-01T00:00:00+00:00",
        "endTime": "2026-01-01T03:00:00+00:00",
        "predictionId": None,
    }
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    aioclient_mock.get(PROFILES_URL, json={"profiles": PROFILES})
    aioclient_mock.get(SERVICES_URL, json={"services": SERVICES})
    aioclient_mock.get(DEVICES_URL, json={"devices": DEVICES})
    aioclient_mock.get(
        INSIGHTS_RE,
        side_effect=sequence({"json": INSIGHTS}, {"json": placeholder_insights}),
    )
    aioclient_mock.get(
        SLEEP_WINDOW_URL,
        side_effect=sequence({"json": SLEEP_WINDOW}, {"json": placeholder_window}),
    )
    sessions_available = {"value": True}

    async def _sessions_side_effect(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse as _Resp,
        )

        payload = SLEEP_SESSIONS if sessions_available["value"] else {"owletDays": []}
        return _Resp(method=method, url=url, json=payload)

    aioclient_mock.get(SLEEP_SESSIONS_RE, side_effect=_sessions_side_effect)
    clips_available = {"value": True}

    async def _clips_side_effect(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse as _Resp,
        )

        payload = {"clips": CLIPS if clips_available["value"] else []}
        return _Resp(method=method, url=url, json=payload)

    aioclient_mock.get(CLIPS_RE, side_effect=_clips_side_effect)
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})
    aioclient_mock.get(EVENTS_RE, json={"events": []})

    # First setup: full data -> all optional groups/entities are created.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for entity_id in (
        "sensor.owlet_emma_sleep_grade",
        "sensor.owlet_emma_total_sleep",
        "sensor.owlet_emma_sock_wearing_score",
        "sensor.owlet_emma_predicted_sleep_window_start",
        "sensor.owlet_emma_cry_events",
        "sensor.owlet_emma_latest_camera_clip",
        "sensor.owlet_emma_room_temperature_today_avg",
    ):
        assert hass.states.get(entity_id) is not None, entity_id

    # Reload with a camera-only style account: no sock, no birthdate, cry report
    # in progress, placeholder sleep window, no recorded clips.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    clips_available["value"] = False
    sessions_available["value"] = False
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Only data-bearing groups remain.
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.groups == {"camera"}
    # Camera environment data is shown...
    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
    assert state is not None
    assert hass.states.get("sensor.owlet_emma_room_temperature_live") is None
    # ...while sleep/health/window/cry/clip entities were removed.
    for entity_id in (
        "sensor.owlet_emma_sleep_grade",
        "sensor.owlet_emma_total_sleep",
        "sensor.owlet_emma_sock_wearing_score",
        "sensor.owlet_emma_predicted_sleep_window_start",
        "sensor.owlet_emma_cry_events",
        "sensor.owlet_emma_latest_camera_clip",
        "sensor.owlet_emma_latest_camera_clip_event",
    ):
        assert hass.states.get(entity_id) is None, entity_id
    from homeassistant.helpers import entity_registry as er
    registry = er.async_get(hass)
    assert registry.async_get("sensor.owlet_emma_sleep_grade") is None
    assert registry.async_get("sensor.owlet_emma_cry_events") is None
    assert registry.async_get("sensor.owlet_emma_latest_camera_clip") is None
    assert registry.async_get("sensor.owlet_emma_room_temperature_today_avg") is not None


async def test_migrate_entry_enables_native_audio(hass: HomeAssistant, aioclient_mock):
    """v1 entries had audio off by default; migration turns it on."""
    entry = _make_entry(
        version=1,
        data={CONF_ENABLE_AYLA: False, CONF_NATIVE_AUDIO: False},
        options={CONF_NATIVE_AUDIO: False},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert entry.data[CONF_NATIVE_AUDIO] is True
    assert entry.options[CONF_NATIVE_AUDIO] is True


async def test_audio_stream_url_attribute_and_options_default(
    hass: HomeAssistant, aioclient_mock
):
    """Camera exposes a signed audio URL when native audio is available."""
    from custom_components.owlet_connect.camera import OwletClipCamera

    assert _make_entry().options.get(CONF_NATIVE_AUDIO) is None
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Without http/setup in the test harness the audio URL is omitted, but the
    # signed-url helper is exercised directly with a stub http component.
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert isinstance(camera, OwletClipCamera)

    class _Http:
        def register_view(self, view):
            self.view = view

    camera.hass.http = _Http()
    calls = []
    camera._runtime.entry_id = entry.entry_id

    from custom_components.owlet_connect import audio as audio_module

    monkeypatch_url = "https://ha.example/api/owlet_connect/audio/signed"
    original = audio_module.async_signed_audio_url

    def fake_signed(hass_arg, entry_id, profile_id):
        calls.append((entry_id, profile_id))
        return monkeypatch_url

    audio_module.async_signed_audio_url = fake_signed
    # camera.py imported the helper directly; patch the module-level reference.
    import custom_components.owlet_connect.camera as camera_module

    camera_module.async_signed_audio_url = fake_signed
    try:
        # A real native manager is required for stream_available; inject a stub
        # into the runtime for the URL attribute check.
        from types import SimpleNamespace

        class _Manager:
            audio_enabled = True
            stream_available = True
            snapshot = SimpleNamespace(
                status="ready",
                last_error_code=None,
                libraries_compatible=True,
                application_status="stored",
                stream_status="streaming",
                stream_healthy=True,
                audio_status="streaming",
            )

        manager = _Manager()
        camera._runtime.native_managers["profile-1"] = manager
        state = camera.extra_state_attributes
        assert state["audio_status"] == "streaming"
        assert state["audio_stream_url"] == monkeypatch_url
        assert calls == [(entry.entry_id, "profile-1")]
    finally:
        camera_module.async_signed_audio_url = original

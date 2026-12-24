"""Camera alert events (cry, sound, motion, room comfort) from Owlet cloud.

Owlet's push notifications are triggered by camera events stored in the
account event feed (and, for cry/sound/motion, mirrored by the recorded-clips
list). Home Assistant cannot receive Owlet's FCM pushes directly, so this
coordinator polls those two cloud sources on a short interval and turns new
events into transient Home Assistant binary-sensor detections (and an
``owlet_connect_alert`` bus event) that automations can use for notifications.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import OwletApiClient, OwletApiError, OwletAuthError
from .comfort import ComfortSettings, comfort_settings_from_entry
from .const import (
    CONF_ALERT_INTERVAL,
    CONF_LIVE_DETECTION,
    DEFAULT_ALERT_INTERVAL,
    DEFAULT_LIVE_DETECTION,
    DOMAIN,
    MAX_ALERT_INTERVAL,
    MIN_ALERT_INTERVAL,
)
from .extract import ClipInfo, parse_date, parse_dt, to_num, to_text
from .live_detection import (
    LiveDetection,
    LiveEnvironmentDetector,
    LiveNoiseDetector,
)

_LOGGER = logging.getLogger(__name__)

ALERT_BUS_EVENT = "owlet_connect_alert"

# Raw Owlet event type strings -> canonical alert kinds used by the event
# entities. Both the V1 ("SERVICE_EVENT_TYPE_*") and V2 ("EVENT_TYPE_SERVICE_*")
# spellings appear in the Owlet apps.
ALERT_EVENT_TYPE_TO_KIND: dict[str, str] = {
    "EVENT_TYPE_SERVICE_CAMERA_CRYING": "crying",
    "EVENT_TYPE_SERVICE_CAMERA_CRY": "crying",
    "SERVICE_EVENT_TYPE_CAMERA_CRYING": "crying",
    "EVENT_TYPE_SERVICE_CAMERA_SOUND": "sound",
    "SERVICE_EVENT_TYPE_CAMERA_SOUND": "sound",
    "EVENT_TYPE_SERVICE_CAMERA_MOTION": "motion",
    "SERVICE_EVENT_TYPE_CAMERA_MOTION": "motion",
    "EVENT_TYPE_SERVICE_CAMERA_TEMPERATURE_HIGH": "temperature_high",
    "SERVICE_EVENT_TYPE_CAMERA_TEMPERATURE_HIGH": "temperature_high",
    "EVENT_TYPE_SERVICE_CAMERA_TEMPERATURE_LOW": "temperature_low",
    "SERVICE_EVENT_TYPE_CAMERA_TEMPERATURE_LOW": "temperature_low",
    "EVENT_TYPE_SERVICE_CAMERA_HUMIDITY_HIGH": "humidity_high",
    "SERVICE_EVENT_TYPE_CAMERA_HUMIDITY_HIGH": "humidity_high",
    "EVENT_TYPE_SERVICE_CAMERA_HUMIDITY_LOW": "humidity_low",
    "SERVICE_EVENT_TYPE_CAMERA_HUMIDITY_LOW": "humidity_low",
}

# Event types requested from the cloud event feed (all camera alert kinds).
CAMERA_ALERT_FILTER_TYPES: tuple[str, ...] = (
    "EVENT_TYPE_SERVICE_CAMERA_CRYING",
    "EVENT_TYPE_SERVICE_CAMERA_SOUND",
    "EVENT_TYPE_SERVICE_CAMERA_MOTION",
    "EVENT_TYPE_SERVICE_CAMERA_TEMPERATURE_HIGH",
    "EVENT_TYPE_SERVICE_CAMERA_TEMPERATURE_LOW",
    "EVENT_TYPE_SERVICE_CAMERA_HUMIDITY_HIGH",
    "EVENT_TYPE_SERVICE_CAMERA_HUMIDITY_LOW",
    "SERVICE_EVENT_TYPE_CAMERA_CRYING",
    "SERVICE_EVENT_TYPE_CAMERA_SOUND",
    "SERVICE_EVENT_TYPE_CAMERA_MOTION",
    "SERVICE_EVENT_TYPE_CAMERA_TEMPERATURE_HIGH",
    "SERVICE_EVENT_TYPE_CAMERA_TEMPERATURE_LOW",
    "SERVICE_EVENT_TYPE_CAMERA_HUMIDITY_HIGH",
    "SERVICE_EVENT_TYPE_CAMERA_HUMIDITY_LOW",
)

# Clip events (recorded clips) map onto the same alert kinds.
CLIP_EVENT_KINDS: dict[str, str] = {
    "crying": "crying",
    "sound": "sound",
    "motion": "motion",
}

_BASELINE_LOOKBACK = timedelta(minutes=30)
_OVERLAP = timedelta(minutes=15)
_ACCEPT_SLACK = timedelta(minutes=15)
_MAX_SEEN = 5000

# Filter strategies for GET /events, from most specific to least. Some
# accounts reject unknown event-type names in the filter (newer camera alert
# types are not part of the older ApiEvent enum), so retry simpler filters.
# ``time`` (all event types in the time window, filtered client-side) is
# preferred over ``core`` because the core filter cannot return crying or
# room-comfort events. A filter can also be accepted yet return no events
# (observed for time-only filters on live accounts), so keep probing until a
# mode actually yields events and remember that mode.
_FILTER_MODES: tuple[str, ...] = ("full", "time", "core", "none")
_CORE_CAMERA_TYPES: tuple[str, ...] = (
    "EVENT_TYPE_SERVICE_CAMERA_SOUND",
    "EVENT_TYPE_SERVICE_CAMERA_MOTION",
)


@dataclass(frozen=True, slots=True)
class AlertEvent:
    """One Owlet camera alert discovered by the coordinator."""

    kind: str
    profile_id: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    event_type: str | None = None
    event_name: str | None = None
    clip_stream: str | None = None
    notes: str | None = None
    temperature: int | float | None = None
    temperature_unit: str | None = None
    source: str = "events"
    extra_attributes: dict[str, Any] = field(default_factory=dict)

    def attributes(self) -> dict[str, Any]:
        """Return HA event attributes without empty values."""
        live_source = self.source.startswith("live_")
        attrs: dict[str, Any] = {
            "source": "camera_live_stream" if live_source else "owlet_cloud",
            "owlet_event_type": self.event_type,
            "event_name": self.event_name,
            "started_at": (
                self.started_at.isoformat() if self.started_at is not None else None
            ),
            "ended_at": (
                self.ended_at.isoformat() if self.ended_at is not None else None
            ),
            "clip_stream": self.clip_stream,
            "notes": self.notes,
            "temperature": self.temperature,
            "temperature_unit": self.temperature_unit,
        }
        attrs.update(self.extra_attributes)
        return {key: value for key, value in attrs.items() if value is not None}


def _alert_keys(alert: AlertEvent) -> tuple[str, ...]:
    """Stable dedupe keys shared between the event feed and clip list."""
    keys: list[str] = []
    if alert.event_name:
        keys.append(f"name:{alert.event_name}")
    if alert.started_at is not None:
        stamp = alert.started_at.astimezone(timezone.utc).isoformat(timespec="seconds")
    elif alert.event_name:
        stamp = f"name:{alert.event_name}"
    else:
        stamp = f"raw:{alert.event_type}:{alert.notes}:{alert.clip_stream}"
    keys.append(f"{alert.profile_id}:{alert.kind}:{stamp}")
    return tuple(dict.fromkeys(keys))


def _profile_id_from_ref(value: Any) -> str | None:
    """Extract profile-1 from accounts/.../profiles/profile-1 (or a bare id)."""
    text = to_text(value)
    if text is None:
        return None
    parts = [part for part in text.rstrip("/").split("/") if part]
    if not parts:
        return None
    if "profiles" in parts:
        index = parts.index("profiles")
        if index + 1 < len(parts):
            return parts[index + 1]
        return None
    return parts[-1]


def _camera_kind_from_text(*values: Any) -> str | None:
    """Classify camera alert kinds from event type names or notes/titles."""
    for value in values:
        text = to_text(value)
        if text is None:
            continue
        upper = text.upper()
        if "CRY" in upper:
            return "crying"
        if "SOUND" in upper or "AUDIO" in upper:
            return "sound"
        if "MOTION" in upper or "MOVEMENT" in upper:
            return "motion"
        if "TEMPERATURE" in upper or "TEMP" in upper:
            if any(word in upper for word in ("HIGH", "HOT", "WARM")):
                return "temperature_high"
            if any(word in upper for word in ("LOW", "COLD", "COOL")):
                return "temperature_low"
        if "HUMIDITY" in upper or "HUMID" in upper or "DRY" in upper:
            if any(word in upper for word in ("HIGH", "HUMID")):
                return "humidity_high"
            if any(word in upper for word in ("LOW", "DRY")):
                return "humidity_low"
        if "COMFORT" in upper or "DISCOMFORT" in upper:
            return "room_comfort"
    return None


def _classify_camera_event(raw_type: str | None, *text_values: Any) -> str | None:
    if raw_type:
        upper = raw_type.strip().upper()
        exact = ALERT_EVENT_TYPE_TO_KIND.get(upper)
        if exact is not None:
            return exact
        if "SOCK" in upper or "PROFILE" in upper or "SLEEP" in upper:
            # Sock/profile events are not camera alerts even if their notes
            # mention crying or movement.
            return None
        return _camera_kind_from_text(raw_type, *text_values)
    return _camera_kind_from_text(*text_values)


def _parse_event_time(*values: Any) -> datetime | None:
    for value in values:
        parsed = parse_dt(value)
        if parsed is not None:
            return parsed
    for value in values:
        parsed_date = parse_date(value)
        if parsed_date is not None:
            return datetime.combine(parsed_date, time.min, tzinfo=timezone.utc)
    return None


def _alert_from_cloud_event(
    raw: dict[str, Any],
    camera_profiles: set[str],
    service_profiles: dict[str, str] | None = None,
) -> AlertEvent | None:
    raw_type = to_text(raw.get("eventType"))
    notes = to_text(raw.get("notes")) or to_text(raw.get("title")) or to_text(
        raw.get("message")
    )
    kind = _classify_camera_event(raw_type, notes)
    if kind is None:
        return None
    profile_id = _profile_id_from_ref(raw.get("profile"))
    if profile_id is None:
        service_ref = to_text(raw.get("service"))
        if service_ref and service_profiles:
            profile_id = service_profiles.get(service_ref.rstrip("/"))
        if profile_id is None and len(camera_profiles) == 1:
            # Camera events can be account-level without a profile reference
            # on single-camera accounts.
            profile_id = next(iter(camera_profiles))
    if profile_id is None or profile_id not in camera_profiles:
        return None
    started = _parse_event_time(raw.get("startTime"), raw.get("eventTime"))
    ended = _parse_event_time(raw.get("endTime"))
    return AlertEvent(
        kind=kind,
        profile_id=profile_id,
        started_at=started,
        ended_at=ended,
        event_type=raw_type,
        event_name=to_text(raw.get("name")),
        notes=notes,
        temperature=to_num(raw.get("temperature")),
        temperature_unit=to_text(raw.get("temperatureUnit")),
        source="events",
    )


def _alert_from_cry_report(
    profile_id: str, metrics: dict[str, Any]
) -> list[AlertEvent]:
    """Turn cry-report events (Cry Detection) into crying alerts."""
    raw_events = metrics.get("cry_events")
    if not isinstance(raw_events, list):
        return []
    alerts: list[AlertEvent] = []
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        started = parse_dt(item.get("start"))
        ended = parse_dt(item.get("end"))
        if started is None and ended is None:
            continue
        alerts.append(
            AlertEvent(
                kind="crying",
                profile_id=profile_id,
                started_at=started or ended,
                ended_at=ended,
                event_type="EVENT_TYPE_SERVICE_CAMERA_CRYING",
                clip_stream=None,
                source="cry_report",
            )
        )
    return alerts


def _alert_from_clip(profile_id: str, clip: ClipInfo) -> AlertEvent | None:
    kind = CLIP_EVENT_KINDS.get(clip.event_label or "")
    if kind is None:
        kind = _classify_camera_event(clip.event_type)
    if kind is None:
        return None
    return AlertEvent(
        kind=kind,
        profile_id=profile_id,
        started_at=clip.event_start or clip.start,
        ended_at=clip.end,
        event_type=clip.event_type,
        event_name=clip.event_name,
        clip_stream=clip.stream,
        source="clips",
    )


class OwletAlertsCoordinator(DataUpdateCoordinator[dict[str, list[AlertEvent]]]):
    """Poll Owlet camera events/clips and surface newly seen alerts."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: OwletApiClient,
        cloud: Any,
    ) -> None:
        try:
            interval = int(
                entry.options.get(CONF_ALERT_INTERVAL, DEFAULT_ALERT_INTERVAL)
            )
        except (TypeError, ValueError):
            interval = DEFAULT_ALERT_INTERVAL
        interval = max(MIN_ALERT_INTERVAL, min(MAX_ALERT_INTERVAL, interval))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_alerts",
            update_interval=timedelta(seconds=interval),
        )
        self.client = client
        self.cloud = cloud
        self.entry_id = entry.entry_id
        self._last_poll: datetime | None = None
        self._seen: set[str] = set()
        self._seen_order: deque[str] = deque()
        self._events_skip_until: datetime | None = None
        self._filter_mode: str | None = None
        self._filter_failed: set[str] = set()
        self._closed = False

        def _option(key: str, default: Any) -> Any:
            return entry.options.get(key, entry.data.get(key, default))

        self._live_detection_enabled = bool(
            _option(CONF_LIVE_DETECTION, DEFAULT_LIVE_DETECTION)
        )
        self._comfort_settings: ComfortSettings = comfort_settings_from_entry(entry)
        self._sound_threshold_db = self._comfort_settings.noise_max_db
        self._noise_detectors: dict[str, LiveNoiseDetector] = {}
        self._environment_detectors: dict[str, LiveEnvironmentDetector] = {}
        self._live_managers: dict[str, Any] = {}
        self._live_removers: list[Any] = []
        self._live_last_sensor_at: dict[str, Any] = {}
        self._live_sensor_values: dict[str, dict[str, Any]] = {}

        self.recent_alerts: deque[dict[str, Any]] = deque(maxlen=30)
        self.debug: dict[str, Any] = {
            "events_status": "not_polled",
            "events_error": None,
            "events_count": 0,
            "events_filter_mode": None,
            "events_event_types": [],
            "events_sample": [],
            "events_matched": 0,
            "events_new": 0,
            "clips_events_seen": 0,
            "clips_events_new": 0,
            "report_events_seen": 0,
            "report_events_new": 0,
            "live_detection_enabled": self._live_detection_enabled,
            "last_poll_at": None,
            "last_success_at": None,
        }

    def _remember(self, key: str) -> None:
        if key in self._seen:
            return
        self._seen.add(key)
        self._seen_order.append(key)
        while len(self._seen_order) > _MAX_SEEN:
            old = self._seen_order.popleft()
            self._seen.discard(old)

    def _camera_profiles(self) -> dict[str, Any]:
        data = self.cloud.data
        if data is None:
            return {}
        return {
            profile_id: profile
            for profile_id, profile in data.profile_data.items()
            if profile.has_camera
        }

    def _ingest(
        self,
        alert: AlertEvent,
        *,
        baseline: bool,
        new_alerts: dict[str, list[AlertEvent]],
    ) -> bool:
        keys = _alert_keys(alert)
        if any(key in self._seen for key in keys):
            for key in keys:
                self._remember(key)
            return False
        for key in keys:
            self._remember(key)
        if baseline:
            return False
        new_alerts.setdefault(alert.profile_id, []).append(alert)
        attributes = alert.attributes()
        self.recent_alerts.appendleft(
            {
                "profile_id": alert.profile_id,
                "alert_type": alert.kind,
                "started_at": attributes.get("started_at"),
                "source": alert.source,
            }
        )
        self.hass.bus.async_fire(
            ALERT_BUS_EVENT,
            {
                "entry_id": self.entry_id,
                "profile_id": alert.profile_id,
                "alert_type": alert.kind,
                **attributes,
            },
        )
        return True

    def _build_filter(self, mode: str, window_start: datetime) -> str | None:
        since = window_start.astimezone(timezone.utc).isoformat(timespec="seconds")
        time_clause = f"(startTime >= {since})"
        if mode == "none":
            return None
        if mode == "time":
            return time_clause
        event_types = (
            _CORE_CAMERA_TYPES
            if mode == "core"
            else CAMERA_ALERT_FILTER_TYPES
        )
        if not event_types:
            return time_clause
        type_clause = " OR ".join(
            f"eventType={event_type}" for event_type in event_types
        )
        return f"({type_clause}) AND {time_clause}"

    async def _async_fetch_events(
        self, window_start: datetime, now: datetime
    ) -> list[dict[str, Any]]:
        if self._events_skip_until is not None and now < self._events_skip_until:
            self.debug["events_status"] = "backoff"
            self.debug["events_count"] = 0
            return []
        modes = list(_FILTER_MODES)
        # If every filter shape failed (e.g. a transient outage), retry them
        # all after the backoff instead of giving up permanently.
        if all(mode in self._filter_failed for mode in modes):
            self._filter_failed.clear()

        candidates: list[str] = []
        if self._filter_mode is not None:
            candidates.append(self._filter_mode)
        candidates.extend(
            mode
            for mode in modes
            if mode != self._filter_mode and mode not in self._filter_failed
        )

        last_error: str | None = None
        empty_mode: str | None = None
        for mode in candidates:
            filter_value = self._build_filter(mode, window_start)
            try:
                events = await self.client.async_get_events(
                    filter=filter_value, total_size=100
                )
            except OwletAuthError:
                raise
            except OwletApiError as err:
                last_error = str(err)
                if mode != self._filter_mode:
                    self._filter_failed.add(mode)
                _LOGGER.debug(
                    "Owlet events filter mode %s failed (%s); trying simpler mode",
                    mode,
                    err,
                )
                continue
            if not events:
                if empty_mode is None:
                    empty_mode = mode
                continue
            self._filter_mode = mode
            self.debug["events_filter_mode"] = mode
            self.debug["events_status"] = "ok" if mode != "none" else "unfiltered"
            self.debug["events_error"] = last_error
            self.debug["events_count"] = len(events)
            self.debug["last_success_at"] = now.isoformat()
            return events

        if empty_mode is not None:
            self.debug["events_filter_mode"] = empty_mode
            self.debug["events_status"] = (
                "ok" if empty_mode != "none" else "unfiltered"
            )
            self.debug["events_error"] = last_error
            self.debug["events_count"] = 0
            self.debug["last_success_at"] = now.isoformat()
            return []

        self.debug["events_filter_mode"] = self._filter_mode or "none"
        self.debug["events_error"] = last_error
        self.debug["events_status"] = "error"
        self.debug["events_count"] = 0
        self._events_skip_until = now + timedelta(minutes=5)
        return []

    def _service_profiles(self) -> dict[str, str]:
        """Map camera service resource names to profile ids."""
        data = self.cloud.data
        if data is None:
            return {}
        cameras = {pid for pid, profile in data.profile_data.items() if profile.has_camera}
        mapping: dict[str, str] = {}
        for service in data.services:
            if not isinstance(service, dict):
                continue
            name = to_text(service.get("name"))
            if not name:
                continue
            for ref in service.get("profiles") or ():
                profile_id = _profile_id_from_ref(ref)
                if profile_id in cameras:
                    mapping[name.rstrip("/")] = profile_id
                    break
        return mapping

    async def _async_update_data(self) -> dict[str, list[AlertEvent]]:
        now = dt_util.utcnow()
        camera_profiles = self._camera_profiles()
        self.debug["last_poll_at"] = now.isoformat()
        if not camera_profiles:
            self._last_poll = now
            return {}

        baseline = self._last_poll is None
        if baseline:
            window_start = now - _BASELINE_LOOKBACK
        else:
            window_start = self._last_poll - _OVERLAP
        new_alerts: dict[str, list[AlertEvent]] = {}
        profile_ids = set(camera_profiles)
        service_profiles = self._service_profiles()

        try:
            raw_events = await self._async_fetch_events(window_start, now)
        except OwletAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        self._last_poll = now

        raw_types: list[str] = []
        samples: list[dict[str, Any]] = []
        matched = 0
        events_new = 0
        accept_after = window_start - _ACCEPT_SLACK
        for raw in raw_events:
            if not isinstance(raw, dict):
                continue
            raw_type = to_text(raw.get("eventType"))
            if raw_type and raw_type not in raw_types and len(raw_types) < 25:
                raw_types.append(raw_type)
            alert = _alert_from_cloud_event(raw, profile_ids, service_profiles)
            if len(samples) < 12:
                samples.append(
                    {
                        "event_type": raw_type,
                        "start_time": to_text(raw.get("startTime")),
                        "mapped_kind": alert.kind if alert else None,
                        "profile_resolved": alert.profile_id if alert else None,
                    }
                )
            if alert is None:
                continue
            if alert.started_at is not None and alert.started_at < accept_after:
                # Unfiltered/simple filters can include older events; only
                # events in this poll's window are eligible.
                continue
            matched += 1
            if self._ingest(alert, baseline=baseline, new_alerts=new_alerts):
                events_new += 1
        self.debug["events_event_types"] = raw_types
        self.debug["events_sample"] = samples
        self.debug["events_matched"] = matched
        self.debug["events_new"] = events_new

        report_seen = 0
        report_new = 0
        clips_seen = 0
        clips_new = 0
        for profile_id, profile in camera_profiles.items():
            for alert in _alert_from_cry_report(profile_id, profile.metrics):
                report_seen += 1
                if self._ingest(alert, baseline=baseline, new_alerts=new_alerts):
                    report_new += 1
            for clip in getattr(profile, "clips", None) or ():
                alert = _alert_from_clip(profile_id, clip)
                if alert is None:
                    continue
                clips_seen += 1
                if self._ingest(alert, baseline=baseline, new_alerts=new_alerts):
                    clips_new += 1
        self.debug["report_events_seen"] = report_seen
        self.debug["report_events_new"] = report_new
        self.debug["clips_events_seen"] = clips_seen
        self.debug["clips_events_new"] = clips_new

        return new_alerts

    def attach_live_manager(self, profile_id: str, manager: Any) -> None:
        """Process live camera telemetry for deterministic detections."""
        if not self._live_detection_enabled or self._closed:
            return
        if profile_id in self._live_managers:
            return
        settings = self._comfort_settings
        self._noise_detectors[profile_id] = LiveNoiseDetector(
            threshold_db=settings.noise_max_db
        )
        self._environment_detectors[profile_id] = LiveEnvironmentDetector(
            temperature_min=settings.temperature_min_c,
            temperature_max=settings.temperature_max_c,
            humidity_min=settings.humidity_min,
            humidity_max=settings.humidity_max,
            illuminance_max=settings.illuminance_max_lx,
        )
        self._live_managers[profile_id] = manager
        remove = manager.async_add_listener(
            lambda pid=profile_id: self._handle_live_sensor_update(pid)
        )
        if callable(remove):
            self._live_removers.append(remove)

    def _live_alert(self, profile_id: str, detection: LiveDetection) -> AlertEvent:
        return AlertEvent(
            kind=detection.kind,
            profile_id=profile_id,
            started_at=detection.started_at,
            ended_at=detection.ended_at,
            event_type=detection.event_type,
            notes=detection.notes,
            source=detection.source,
            extra_attributes=dict(detection.attributes),
        )

    def _handle_live_sensor_update(self, profile_id: str) -> None:
        if self._closed:
            return
        manager = self._live_managers.get(profile_id)
        if manager is None:
            return
        snap = getattr(manager, "snapshot", None)
        if snap is None:
            return
        updated = getattr(snap, "last_sensor_update_at", None)
        if updated is None or updated == self._live_last_sensor_at.get(profile_id):
            return
        self._live_last_sensor_at[profile_id] = updated
        self._live_sensor_values[profile_id] = {
            "temperature_c": getattr(snap, "temperature", None),
            "humidity_percent": getattr(snap, "humidity", None),
            "sound_level_db": getattr(snap, "sound_level", None),
            "illuminance_lx": getattr(snap, "illuminance", None),
            "wifi_signal_dbm": getattr(snap, "wifi_signal", None),
        }
        timestamp = (
            updated
            if isinstance(updated, datetime)
            else dt_util.utcnow()
        )
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)

        new_alerts: dict[str, list[AlertEvent]] = {}
        noise = self._noise_detectors.get(profile_id)
        if noise is not None:
            level = getattr(snap, "sound_level", None)
            if isinstance(level, (int, float)) and not isinstance(level, bool):
                for detection in noise.process(timestamp, float(level)):
                    self._ingest(
                        self._live_alert(profile_id, detection),
                        baseline=False,
                        new_alerts=new_alerts,
                    )
        environment = self._environment_detectors.get(profile_id)
        if environment is not None:
            temperature = getattr(snap, "temperature", None)
            humidity = getattr(snap, "humidity", None)
            for detection in environment.process(
                timestamp,
                temperature_c=(
                    float(temperature)
                    if isinstance(temperature, (int, float))
                    and not isinstance(temperature, bool)
                    else None
                ),
                humidity=(
                    float(humidity)
                    if isinstance(humidity, (int, float))
                    and not isinstance(humidity, bool)
                    else None
                ),
                illuminance=(
                    float(illuminance)
                    if isinstance(
                        (illuminance := getattr(snap, "illuminance", None)),
                        (int, float),
                    )
                    and not isinstance(illuminance, bool)
                    else None
                ),
            ):
                self._ingest(
                    self._live_alert(profile_id, detection),
                    baseline=False,
                    new_alerts=new_alerts,
                )
        if new_alerts:
            # Notify entities immediately without disturbing the cloud poll
            # schedule (async_set_updated_data would reset the refresh timer).
            self.data = new_alerts
            self.async_update_listeners()

    def async_close(self) -> None:
        """Remove live telemetry listeners on config-entry unload."""
        self._closed = True
        for remove in self._live_removers:
            try:
                remove()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
        self._live_removers.clear()
        self._live_managers.clear()
        self._noise_detectors.clear()
        self._environment_detectors.clear()
        self._live_last_sensor_at.clear()
        self._live_sensor_values.clear()

    def diagnostics(self) -> dict[str, Any]:
        """Return safe diagnostics for alert polling and live detection."""
        live_profiles: dict[str, Any] = {}
        for profile_id in self._live_managers:
            noise = self._noise_detectors.get(profile_id)
            environment = self._environment_detectors.get(profile_id)
            live_profiles[profile_id] = {
                "sensors": self._live_sensor_values.get(profile_id, {}),
                "noise": noise.diagnostics() if noise is not None else None,
                "environment": (
                    environment.diagnostics() if environment is not None else None
                ),
            }
        return {
            **self.debug,
            "live_detection": {
                "enabled": self._live_detection_enabled,
                "sound_threshold_db": self._comfort_settings.noise_max_db,
                "comfort_temperature_min": self._comfort_settings.temperature_min_c,
                "comfort_temperature_max": self._comfort_settings.temperature_max_c,
                "comfort_humidity_min": self._comfort_settings.humidity_min,
                "comfort_humidity_max": self._comfort_settings.humidity_max,
                "comfort_illuminance_max": self._comfort_settings.illuminance_max_lx,
                "comfort_ideal_temperature_min": self._comfort_settings.ideal_temperature_min_c,
                "comfort_ideal_temperature_max": self._comfort_settings.ideal_temperature_max_c,
                "comfort_ideal_humidity_min": self._comfort_settings.ideal_humidity_min,
                "comfort_ideal_humidity_max": self._comfort_settings.ideal_humidity_max,
                "profiles": live_profiles,
            },
            "seen_events": len(self._seen),
            "recent_alerts": list(self.recent_alerts),
        }

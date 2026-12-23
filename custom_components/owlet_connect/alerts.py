"""Camera alert events (cry, sound, motion, room comfort) from Owlet cloud.

Owlet's push notifications are triggered by camera events stored in the
account event feed (and, for cry/sound/motion, mirrored by the recorded-clips
list). Home Assistant cannot receive Owlet's FCM pushes directly, so this
coordinator polls those two cloud sources on a short interval and turns new
events into Home Assistant event entities (and an ``owlet_connect_alert`` bus
event) that automations can use for notifications.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import OwletApiClient, OwletApiError, OwletAuthError
from .const import (
    CONF_ALERT_INTERVAL,
    DEFAULT_ALERT_INTERVAL,
    DOMAIN,
    MAX_ALERT_INTERVAL,
    MIN_ALERT_INTERVAL,
)
from .extract import ClipInfo, parse_date, parse_dt, to_num, to_text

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

_BASELINE_LOOKBACK = timedelta(minutes=10)
_OVERLAP = timedelta(seconds=60)
_MAX_SEEN = 2000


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

    def attributes(self) -> dict[str, Any]:
        """Return HA event attributes without empty values."""
        attrs: dict[str, Any] = {
            "source": "owlet_cloud",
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
        return {key: value for key, value in attrs.items() if value is not None}


def _alert_keys(alert: AlertEvent) -> tuple[str, ...]:
    """Stable dedupe keys shared between the event feed and clip list."""
    keys: list[str] = []
    if alert.event_name:
        keys.append(f"name:{alert.event_name}")
    if alert.started_at is not None:
        stamp = alert.started_at.astimezone(timezone.utc).isoformat(timespec="seconds")
    else:
        stamp = ""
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
    raw: dict[str, Any], camera_profiles: set[str]
) -> AlertEvent | None:
    raw_type = to_text(raw.get("eventType"))
    if raw_type is None:
        return None
    kind = ALERT_EVENT_TYPE_TO_KIND.get(raw_type)
    if kind is None:
        return None
    profile_id = _profile_id_from_ref(raw.get("profile"))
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
        notes=to_text(raw.get("notes")),
        temperature=to_num(raw.get("temperature")),
        temperature_unit=to_text(raw.get("temperatureUnit")),
        source="events",
    )


def _alert_from_clip(profile_id: str, clip: ClipInfo) -> AlertEvent | None:
    kind = CLIP_EVENT_KINDS.get(clip.event_label or "")
    if kind is None and clip.event_type:
        kind = ALERT_EVENT_TYPE_TO_KIND.get(clip.event_type)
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
        self._unfiltered_until: datetime | None = None
        self.recent_alerts: deque[dict[str, Any]] = deque(maxlen=15)
        self.debug: dict[str, Any] = {
            "events_status": "not_polled",
            "events_error": None,
            "events_count": 0,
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
    ) -> None:
        keys = _alert_keys(alert)
        if any(key in self._seen for key in keys):
            for key in keys:
                self._remember(key)
            return
        for key in keys:
            self._remember(key)
        if baseline:
            return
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

    def _build_filter(self, window_start: datetime) -> str:
        event_types = " OR ".join(
            f"eventType={event_type}" for event_type in CAMERA_ALERT_FILTER_TYPES
        )
        since = window_start.astimezone(timezone.utc).isoformat(timespec="seconds")
        return f"({event_types}) AND (startTime >= {since})"

    async def _async_fetch_events(
        self, window_start: datetime, now: datetime
    ) -> list[dict[str, Any]]:
        if self._events_skip_until is not None and now < self._events_skip_until:
            self.debug["events_status"] = "backoff"
            self.debug["events_count"] = 0
            return []
        use_filter = self._unfiltered_until is None or now >= self._unfiltered_until
        if use_filter:
            try:
                events = await self.client.async_get_events(
                    filter=self._build_filter(window_start), total_size=100
                )
            except OwletAuthError:
                raise
            except OwletApiError as err:
                self.debug["events_error"] = str(err)
                _LOGGER.debug(
                    "Owlet event filter was rejected (%s); trying unfiltered feed",
                    err,
                )
                self._unfiltered_until = now + timedelta(minutes=15)
                use_filter = False
            else:
                self.debug["events_status"] = "ok"
                self.debug["events_error"] = None
                self.debug["events_count"] = len(events)
                self.debug["last_success_at"] = now.isoformat()
                return events
        try:
            events = await self.client.async_get_events(filter=None, total_size=100)
        except OwletAuthError:
            raise
        except OwletApiError as err:
            self.debug["events_error"] = str(err)
            self.debug["events_status"] = "error"
            self.debug["events_count"] = 0
            self._events_skip_until = now + timedelta(minutes=5)
            return []
        self.debug["events_status"] = "unfiltered" if not use_filter else "ok"
        if not use_filter:
            self.debug["events_error"] = self.debug.get("events_error")
        else:
            self.debug["events_error"] = None
        self.debug["events_count"] = len(events)
        self.debug["last_success_at"] = now.isoformat()
        return events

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

        try:
            raw_events = await self._async_fetch_events(window_start, now)
        except OwletAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        self._last_poll = now

        for raw in raw_events:
            if not isinstance(raw, dict):
                continue
            alert = _alert_from_cloud_event(raw, profile_ids)
            if alert is None:
                continue
            if alert.started_at is not None and alert.started_at < window_start:
                # Unfiltered fallback can include older events; only events in
                # this poll's window are new.
                continue
            self._ingest(alert, baseline=baseline, new_alerts=new_alerts)

        for profile_id, profile in camera_profiles.items():
            for clip in getattr(profile, "clips", None) or ():
                alert = _alert_from_clip(profile_id, clip)
                if alert is None:
                    continue
                self._ingest(alert, baseline=baseline, new_alerts=new_alerts)

        return new_alerts

    def diagnostics(self) -> dict[str, Any]:
        """Return safe diagnostics for alert polling."""
        return {
            **self.debug,
            "seen_events": len(self._seen),
            "recent_alerts": list(self.recent_alerts),
        }

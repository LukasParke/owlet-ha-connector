"""Deterministic local detections from live camera telemetry.

Owlet's cloud event feed and cry report can be sparse or delayed. The native
camera session already provides real-time room noise, temperature and humidity
samples every couple of seconds; this module turns those into deterministic
detections without depending on Owlet's cloud detection:

* live noise anomalies -> ``sound`` alerts,
* sustained loud noise -> ``crying`` heuristic alerts,
* out-of-range live temperature/humidity -> room-comfort alerts.

The detectors are pure Python and time-injected so they are easy to unit test.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class LiveDetection:
    """One deterministic detection produced from live telemetry."""

    kind: str
    started_at: datetime
    ended_at: datetime | None = None
    event_type: str = ""
    notes: str | None = None
    source: str = "live_noise"
    attributes: dict[str, Any] = field(default_factory=dict)


class LiveNoiseDetector:
    """Detect loud sound and sustained (cry-like) noise from live dB samples.

    A slowly adapting noise floor is tracked only from quiet samples. A sample
    is "loud" when it reaches ``max(threshold_db, baseline + rise_db)``. A
    single loud sample triggers a ``sound`` detection; at least ``cry_peaks``
    loud samples within ``cry_window_seconds`` trigger a ``crying`` detection
    (sustained loud noise heuristic). Hysteresis gaps prevent alert spam while
    a sound continues.
    """

    def __init__(
        self,
        *,
        threshold_db: float = 50.0,
        rise_db: float = 12.0,
        sound_gap_seconds: float = 20.0,
        cry_peaks: int = 3,
        cry_window_seconds: float = 60.0,
        cry_gap_seconds: float = 60.0,
        warmup_samples: int = 2,
    ) -> None:
        self.threshold_db = float(threshold_db)
        self.rise_db = float(rise_db)
        self.sound_gap_seconds = float(sound_gap_seconds)
        self.cry_peaks = max(2, int(cry_peaks))
        self.cry_window_seconds = float(cry_window_seconds)
        self.cry_gap_seconds = float(cry_gap_seconds)
        self.warmup_samples = max(0, int(warmup_samples))
        self._baseline: float | None = None
        self._samples = 0
        self._loud: deque[tuple[datetime, float]] = deque()
        self._last_loud: datetime | None = None
        self._last_sample: datetime | None = None
        self._sound_active = False
        self._cry_active = False
        self._last_level_db: float | None = None
        self._last_threshold_db: float | None = None
        self._peak_level_db: float | None = None
        self._loud_samples = 0
        self._last_loud_seen: datetime | None = None

    def reset(self, *, keep_baseline: bool = False) -> None:
        """Reset episode state (e.g. after the camera stream restarts)."""
        if not keep_baseline:
            self._baseline = None
            self._last_threshold_db = None
        self._samples = 0
        self._loud.clear()
        self._last_loud = None
        self._last_sample = None
        self._sound_active = False
        self._cry_active = False

    def process(self, timestamp: datetime, level_db: float) -> list[LiveDetection]:
        """Feed one noise sample and return any new detections."""
        level = float(level_db)
        if (
            self._last_sample is not None
            and (timestamp - self._last_sample).total_seconds() > 300
        ):
            # Stream was stopped for a while; do not carry stale active state.
            self.reset(keep_baseline=True)
        self._last_sample = timestamp
        self._last_level_db = level
        if self._peak_level_db is None or level > self._peak_level_db:
            self._peak_level_db = level
        if self._baseline is None:
            self._baseline = level
        elif level < self._baseline + 8.0:
            # Slow EMA from quiet samples only, so loud episodes do not drag
            # the noise floor upward.
            self._baseline = self._baseline * 0.97 + level * 0.03
        self._samples += 1
        threshold = max(self.threshold_db, self._baseline + self.rise_db)
        self._last_threshold_db = threshold

        detections: list[LiveDetection] = []
        if self._samples <= self.warmup_samples:
            return detections

        while self._loud and (
            timestamp - self._loud[0][0]
        ).total_seconds() > self.cry_window_seconds:
            self._loud.popleft()

        if level >= threshold:
            self._loud.append((timestamp, level))
            self._loud_samples += 1
            self._last_loud = timestamp
            self._last_loud_seen = timestamp
            details = {
                "detector": "live_noise",
                "level_db": round(level, 1),
                "baseline_db": round(self._baseline, 1),
                "threshold_db": round(threshold, 1),
            }
            if not self._sound_active:
                self._sound_active = True
                detections.append(
                    LiveDetection(
                        kind="sound",
                        started_at=timestamp,
                        event_type="LIVE_NOISE_SOUND",
                        notes=(
                            f"Live room noise reached {level:.0f} dB "
                            f"(threshold {threshold:.0f} dB)"
                        ),
                        source="live_noise",
                        attributes=dict(details),
                    )
                )
            if not self._cry_active and len(self._loud) >= self.cry_peaks:
                self._cry_active = True
                span = max(
                    0, int((timestamp - self._loud[0][0]).total_seconds())
                )
                cry_details = {
                    **details,
                    "peaks": len(self._loud),
                    "window_seconds": span,
                }
                detections.append(
                    LiveDetection(
                        kind="crying",
                        started_at=timestamp,
                        event_type="LIVE_NOISE_CRY",
                        notes=(
                            f"Sustained loud noise: {len(self._loud)} peaks "
                            f">= {threshold:.0f} dB within {span}s "
                            "(cry-like heuristic)"
                        ),
                        source="live_noise",
                        attributes=cry_details,
                    )
                )

        if self._last_loud is not None:
            gap = (timestamp - self._last_loud).total_seconds()
            if self._sound_active and gap > self.sound_gap_seconds:
                self._sound_active = False
            if self._cry_active and gap > self.cry_gap_seconds:
                self._cry_active = False
        return detections

    def diagnostics(self) -> dict[str, Any]:
        """Return safe detector state for diagnostics."""
        return {
            "baseline_db": (
                round(self._baseline, 1) if self._baseline is not None else None
            ),
            "last_level_db": self._last_level_db,
            "threshold_db": (
                round(self._last_threshold_db, 1)
                if self._last_threshold_db is not None
                else None
            ),
            "sound_active": self._sound_active,
            "cry_active": self._cry_active,
            "samples": self._samples,
            "peak_level_db": (
                round(self._peak_level_db, 1)
                if self._peak_level_db is not None
                else None
            ),
            "loud_samples": self._loud_samples,
            "last_loud_at": (
                self._last_loud_seen.isoformat()
                if self._last_loud_seen is not None
                else None
            ),
        }


class LiveEnvironmentDetector:
    """Detect sustained out-of-range live temperature/humidity conditions."""

    def __init__(
        self,
        *,
        temperature_min: float = 16.0,
        temperature_max: float = 26.0,
        humidity_min: float = 25.0,
        humidity_max: float = 70.0,
        illuminance_max: float | None = 50.0,
        confirm_samples: int = 3,
        temperature_hysteresis: float = 0.5,
        humidity_hysteresis: float = 2.0,
        illuminance_hysteresis: float = 5.0,
    ) -> None:
        self.temperature_min = float(temperature_min)
        self.temperature_max = float(temperature_max)
        self.humidity_min = float(humidity_min)
        self.humidity_max = float(humidity_max)
        self.illuminance_max = (
            float(illuminance_max) if illuminance_max is not None else None
        )
        self.confirm_samples = max(1, int(confirm_samples))
        self.temperature_hysteresis = float(temperature_hysteresis)
        self.humidity_hysteresis = float(humidity_hysteresis)
        self.illuminance_hysteresis = float(illuminance_hysteresis)
        self._states: dict[str, dict[str, Any]] = {}

    def reset(self) -> None:
        """Clear candidate/active excursions."""
        self._states.clear()

    def _check(
        self,
        timestamp: datetime,
        metric: str,
        value: float | None,
        *,
        minimum: float | None,
        maximum: float | None,
        hysteresis: float,
        unit: str,
        high_kind: str,
        low_kind: str,
        detections: list[LiveDetection],
    ) -> None:
        if value is None:
            return
        number = float(value)
        state = self._states.setdefault(
            metric, {"active": None, "candidate": None, "count": 0}
        )
        active = state["active"]
        if maximum is not None and number > maximum:
            side: str | None = "high"
        elif minimum is not None and number < minimum:
            side = "low"
        else:
            side = None

        def _still_active(active_side: str) -> bool:
            if active_side == "high" and maximum is not None:
                return number > maximum - hysteresis
            if active_side == "low" and minimum is not None:
                return number < minimum + hysteresis
            return False

        if side is None:
            if active is not None and _still_active(active):
                return
            state.update(active=None, candidate=None, count=0)
            return
        if active == side:
            return
        if active is not None and _still_active(active):
            return
        if active is not None:
            state.update(active=None, candidate=None, count=0)

        if state["candidate"] == side:
            state["count"] += 1
        else:
            state["candidate"] = side
            state["count"] = 1
        if state["count"] < self.confirm_samples:
            return
        state.update(active=side, candidate=side)
        high = side == "high"
        limit = maximum if high else minimum
        kind = high_kind if high else low_kind
        label = metric.replace("_", " ")
        attributes: dict[str, Any] = {
            "detector": "live_environment",
            metric: number,
            "limit": limit,
        }
        if minimum is not None:
            attributes[f"{metric}_min"] = minimum
        if maximum is not None:
            attributes[f"{metric}_max"] = maximum
        detections.append(
            LiveDetection(
                kind=kind,
                started_at=timestamp,
                event_type=f"LIVE_{metric.upper()}_{side.upper()}",
                notes=(
                    f"Live {label} {number:g}{unit} is "
                    f"{'above' if high else 'below'} the configured limit "
                    f"{limit:g}{unit}"
                ),
                source="live_environment",
                attributes=attributes,
            )
        )

    def process(
        self,
        timestamp: datetime,
        *,
        temperature_c: float | None = None,
        humidity: float | None = None,
        illuminance: float | None = None,
    ) -> list[LiveDetection]:
        """Feed live temperature (°C), humidity (%) and illuminance (lx)."""
        detections: list[LiveDetection] = []
        self._check(
            timestamp,
            "temperature",
            temperature_c,
            minimum=self.temperature_min,
            maximum=self.temperature_max,
            hysteresis=self.temperature_hysteresis,
            unit="°C",
            high_kind="temperature_high",
            low_kind="temperature_low",
            detections=detections,
        )
        self._check(
            timestamp,
            "humidity",
            humidity,
            minimum=self.humidity_min,
            maximum=self.humidity_max,
            hysteresis=self.humidity_hysteresis,
            unit="%",
            high_kind="humidity_high",
            low_kind="humidity_low",
            detections=detections,
        )
        self._check(
            timestamp,
            "illuminance",
            illuminance,
            minimum=None,
            maximum=self.illuminance_max,
            hysteresis=self.illuminance_hysteresis,
            unit=" lx",
            high_kind="illuminance_high",
            low_kind="",
            detections=detections,
        )
        return detections

    def diagnostics(self) -> dict[str, Any]:
        """Return safe active/candidate state for diagnostics."""
        return {
            key: {
                "active": state.get("active"),
                "candidate": state.get("candidate"),
                "count": state.get("count", 0),
            }
            for key, state in self._states.items()
        }

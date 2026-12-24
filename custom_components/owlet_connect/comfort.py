"""Deterministic room-comfort and safety evaluation from live camera data.

Comfort and safety are evaluated independently:

* **Comfort** considers every environmental measurement (temperature,
  humidity, brightness/illuminance and noise). ``Ideal`` means temperature,
  humidity and every other measured metric are within the ideal sleep guidance.
  Anything off ideal is named in the state (for example
  ``Cooler than ideal, Too bright`` or ``Too hot, Too dry``), rated ``ideal`` /
  ``good`` / ``uncomfortable``. Excursions outside the configured comfort
  limits are comfort issues; smaller deviations from the ideal ranges are
  advisories.
* **Safety** considers temperature and humidity only, against the configured
  safe limits. ``safe`` is ``True`` when the measured readings are within those
  limits, ``False`` when any is outside, and ``None`` when neither has been
  measured yet (``safety_status`` is ``safe`` / ``unsafe`` / ``unknown``).
  Brightness and noise never affect safety.

Values are stored in °C and formatted in the configured Home Assistant
temperature unit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .const import (
    CONF_COMFORT_HUMIDITY_MAX,
    CONF_COMFORT_HUMIDITY_MIN,
    CONF_COMFORT_IDEAL_HUMIDITY_MAX,
    CONF_COMFORT_IDEAL_HUMIDITY_MIN,
    CONF_COMFORT_IDEAL_TEMPERATURE_MAX,
    CONF_COMFORT_IDEAL_TEMPERATURE_MIN,
    CONF_COMFORT_ILLUMINANCE_MAX,
    CONF_COMFORT_TEMPERATURE_MAX,
    CONF_COMFORT_TEMPERATURE_MIN,
    CONF_SOUND_THRESHOLD_DB,
    DEFAULT_COMFORT_HUMIDITY_MAX,
    DEFAULT_COMFORT_HUMIDITY_MIN,
    DEFAULT_COMFORT_IDEAL_HUMIDITY_MAX,
    DEFAULT_COMFORT_IDEAL_HUMIDITY_MIN,
    DEFAULT_COMFORT_IDEAL_TEMPERATURE_MAX,
    DEFAULT_COMFORT_IDEAL_TEMPERATURE_MIN,
    DEFAULT_COMFORT_ILLUMINANCE_MAX,
    DEFAULT_COMFORT_TEMPERATURE_MAX,
    DEFAULT_COMFORT_TEMPERATURE_MIN,
    DEFAULT_SOUND_THRESHOLD_DB,
    MAX_COMFORT_ILLUMINANCE,
    MAX_COMFORT_TEMPERATURE,
    MAX_SOUND_THRESHOLD_DB,
    MIN_COMFORT_ILLUMINANCE,
    MIN_COMFORT_TEMPERATURE,
    MIN_SOUND_THRESHOLD_DB,
)

# Ideal sleep guidance: 68–72 °F (20–22 °C), 40–60 % RH (Owlet cloud insight
# calls 40–60 % the ideal humidity range), dark (<10 lx) and quiet (<45 dB).
IDEAL_TEMPERATURE_MIN_C = 20.0
IDEAL_TEMPERATURE_MAX_C = 22.0
IDEAL_HUMIDITY_MIN = 40.0
IDEAL_HUMIDITY_MAX = 60.0
IDEAL_ILLUMINANCE_MAX_LX = 10.0
IDEAL_NOISE_MAX_DB = 45.0


@dataclass(frozen=True, slots=True)
class ComfortSettings:
    """Configured comfort/safety limits plus ideal sleep guidance."""

    temperature_min_c: float = 16.0
    temperature_max_c: float = 26.0
    humidity_min: float = 25.0
    humidity_max: float = 70.0
    illuminance_max_lx: float = 50.0
    noise_max_db: float = DEFAULT_SOUND_THRESHOLD_DB
    ideal_temperature_min_c: float = IDEAL_TEMPERATURE_MIN_C
    ideal_temperature_max_c: float = IDEAL_TEMPERATURE_MAX_C
    ideal_humidity_min: float = IDEAL_HUMIDITY_MIN
    ideal_humidity_max: float = IDEAL_HUMIDITY_MAX
    ideal_illuminance_max_lx: float = IDEAL_ILLUMINANCE_MAX_LX
    ideal_noise_max_db: float = IDEAL_NOISE_MAX_DB


@dataclass(frozen=True, slots=True)
class ComfortResult:
    """Comfort-only evaluation (independent from safety)."""

    state: str | None
    rating: str  # "unknown" | "ideal" | "good" | "uncomfortable"
    issues: tuple[str, ...]
    issue_labels: tuple[str, ...]
    advisories: tuple[str, ...]
    summary: str
    temperature_status: str | None
    humidity_status: str | None
    brightness_status: str | None
    noise_status: str | None
    temperature_c: float | None
    temperature_display: float | None
    temperature_unit: str
    humidity: float | None
    illuminance_lx: float | None
    noise_db: float | None
    wifi_signal_dbm: float | None
    settings: ComfortSettings


@dataclass(frozen=True, slots=True)
class SafetyResult:
    """Safety-only evaluation (temperature and humidity, independent from comfort)."""

    status: str  # "safe" | "unsafe" | "unknown"
    safe: bool | None
    issues: tuple[str, ...]
    issue_labels: tuple[str, ...]
    summary: str


def _c_to_f(celsius: float) -> float:
    return celsius * 9.0 / 5.0 + 32.0


def _is_fahrenheit(unit: str | None) -> bool:
    text = str(unit or "").strip().upper()
    return "F" in text


def _format_number(value: float, decimals: int = 0) -> str:
    if decimals == 0:
        rounded = round(value)
        if abs(value - rounded) < 0.05:
            return str(int(rounded))
        return f"{value:.1f}"
    return f"{value:.{decimals}f}"


def format_temperature(
    celsius: float, unit: str = "°C", *, decimals: int = 0
) -> str:
    """Format a Celsius measurement in the preferred display unit."""
    if _is_fahrenheit(unit):
        return f"{_format_number(_c_to_f(celsius), decimals)}°F"
    return f"{_format_number(celsius, decimals)}°C"


def format_temperature_range(
    min_c: float, max_c: float, unit: str = "°C"
) -> str:
    """Format a Celsius range in the preferred display unit."""
    if _is_fahrenheit(unit):
        low = round(_c_to_f(min_c))
        high = round(_c_to_f(max_c))
        return f"{low}–{high}°F"
    return f"{_format_number(min_c)}–{_format_number(max_c)}°C"


def _display_temperature(celsius: float, unit: str) -> float:
    value = _c_to_f(celsius) if _is_fahrenheit(unit) else celsius
    return round(value, 1)


@dataclass(frozen=True, slots=True)
class _Issue:
    code: str
    label: str
    detail: str


def evaluate_comfort(
    *,
    temperature_c: float | None = None,
    humidity: float | None = None,
    illuminance_lx: float | None = None,
    noise_db: float | None = None,
    wifi_signal_dbm: float | None = None,
    settings: ComfortSettings | None = None,
    temperature_unit: str = "°C",
) -> ComfortResult:
    """Evaluate room comfort from live or cloud environment measurements.

    Comfort is independent from safety: brightness and noise can make the room
    less comfortable without affecting :func:`evaluate_safety`.
    """
    cfg = settings or ComfortSettings()
    unit = "°F" if _is_fahrenheit(temperature_unit) else "°C"

    issues: list[_Issue] = []
    advisories: list[str] = []
    deviation_labels: list[str] = []

    temperature_status: str | None = None
    temperature_display: float | None = None
    if temperature_c is not None:
        temp = float(temperature_c)
        temperature_display = _display_temperature(temp, unit)
        temp_text = format_temperature(temp, unit, decimals=1)
        ideal_text = format_temperature_range(
            cfg.ideal_temperature_min_c, cfg.ideal_temperature_max_c, unit
        )
        limit_text = format_temperature_range(
            cfg.temperature_min_c, cfg.temperature_max_c, unit
        )
        if temp < cfg.temperature_min_c:
            temperature_status = "too_cold"
            issue = _Issue(
                "too_cold",
                "Too cold",
                f"{temp_text} is below the safe minimum ({limit_text})",
            )
            issues.append(issue)
            deviation_labels.append(issue.label)
        elif temp > cfg.temperature_max_c:
            temperature_status = "too_hot"
            issue = _Issue(
                "too_hot",
                "Too hot",
                f"{temp_text} is above the safe maximum ({limit_text})",
            )
            issues.append(issue)
            deviation_labels.append(issue.label)
        elif temp < cfg.ideal_temperature_min_c:
            temperature_status = "cooler_than_ideal"
            deviation_labels.append("Cooler than ideal")
            advisories.append(
                f"cooler than ideal ({ideal_text}); {temp_text} is still comfortable"
            )
        elif temp > cfg.ideal_temperature_max_c:
            temperature_status = "warmer_than_ideal"
            deviation_labels.append("Warmer than ideal")
            advisories.append(
                f"warmer than ideal ({ideal_text}); {temp_text} is still comfortable"
            )
        else:
            temperature_status = "ideal"

    humidity_status: str | None = None
    humidity_value: float | None = None
    if humidity is not None:
        humidity_value = float(humidity)
        humidity_text = f"{_format_number(humidity_value, 1)}%"
        if humidity_value < cfg.humidity_min:
            humidity_status = "too_dry"
            issue = _Issue(
                "too_dry",
                "Too dry",
                f"{humidity_text} is below the safe minimum "
                f"({_format_number(cfg.humidity_min)}%)",
            )
            issues.append(issue)
            deviation_labels.append(issue.label)
        elif humidity_value > cfg.humidity_max:
            humidity_status = "too_humid"
            issue = _Issue(
                "too_humid",
                "Too humid",
                f"{humidity_text} is above the safe maximum "
                f"({_format_number(cfg.humidity_max)}%)",
            )
            issues.append(issue)
            deviation_labels.append(issue.label)
        elif humidity_value < cfg.ideal_humidity_min:
            humidity_status = "drier_than_ideal"
            deviation_labels.append("Drier than ideal")
            advisories.append(
                f"drier than ideal ({_format_number(cfg.ideal_humidity_min)}–"
                f"{_format_number(cfg.ideal_humidity_max)}%); "
                f"{humidity_text} is still comfortable"
            )
        elif humidity_value > cfg.ideal_humidity_max:
            humidity_status = "more_humid_than_ideal"
            deviation_labels.append("More humid than ideal")
            advisories.append(
                f"more humid than ideal ({_format_number(cfg.ideal_humidity_min)}–"
                f"{_format_number(cfg.ideal_humidity_max)}%); "
                f"{humidity_text} is still comfortable"
            )
        else:
            humidity_status = "ideal"

    brightness_status: str | None = None
    illuminance_value: float | None = None
    if illuminance_lx is not None:
        illuminance_value = float(illuminance_lx)
        lux_text = f"{_format_number(illuminance_value, 1)} lx"
        if illuminance_value > cfg.illuminance_max_lx:
            brightness_status = "too_bright"
            issue = _Issue(
                "too_bright",
                "Too bright",
                f"{lux_text} is above the comfort maximum "
                f"({_format_number(cfg.illuminance_max_lx)} lx)",
            )
            issues.append(issue)
            deviation_labels.append(issue.label)
        elif illuminance_value > cfg.ideal_illuminance_max_lx:
            brightness_status = "brighter_than_ideal"
            deviation_labels.append("Brighter than ideal")
            advisories.append(
                f"brighter than ideal (≤"
                f"{_format_number(cfg.ideal_illuminance_max_lx)} lx for sleep); "
                f"{lux_text}"
            )
        else:
            brightness_status = "ideal"

    noise_status: str | None = None
    noise_value: float | None = None
    if noise_db is not None:
        noise_value = float(noise_db)
        noise_text = f"{_format_number(noise_value, 1)} dB"
        if noise_value > cfg.noise_max_db:
            noise_status = "too_noisy"
            issue = _Issue(
                "too_noisy",
                "Too noisy",
                f"{noise_text} is above the comfort maximum "
                f"({_format_number(cfg.noise_max_db)} dB)",
            )
            issues.append(issue)
            deviation_labels.append(issue.label)
        elif noise_value > cfg.ideal_noise_max_db:
            noise_status = "louder_than_ideal"
            deviation_labels.append("Louder than ideal")
            advisories.append(
                f"louder than ideal (≤{_format_number(cfg.ideal_noise_max_db)} dB); "
                f"{noise_text}"
            )
        else:
            noise_status = "ideal"

    has_any = any(
        value is not None
        for value in (
            temperature_display,
            humidity_value,
            illuminance_value,
            noise_value,
        )
    )
    if not has_any:
        return ComfortResult(
            state=None,
            rating="unknown",
            issues=(),
            issue_labels=(),
            advisories=(),
            summary="No room environment data available yet",
            temperature_status=temperature_status,
            humidity_status=humidity_status,
            brightness_status=brightness_status,
            noise_status=noise_status,
            temperature_c=temperature_c,
            temperature_display=temperature_display,
            temperature_unit=unit,
            humidity=humidity_value,
            illuminance_lx=illuminance_value,
            noise_db=noise_value,
            wifi_signal_dbm=wifi_signal_dbm,
            settings=cfg,
        )

    issue_codes = tuple(issue.code for issue in issues)
    issue_labels = tuple(issue.label for issue in issues)
    readings: list[str] = []
    if temperature_display is not None:
        readings.append(
            format_temperature(float(temperature_c or 0.0), unit, decimals=1)
        )
    if humidity_value is not None:
        readings.append(f"{_format_number(humidity_value, 1)}% humidity")
    if illuminance_value is not None:
        readings.append(f"{_format_number(illuminance_value, 1)} lx")
    if noise_value is not None:
        readings.append(f"{_format_number(noise_value, 1)} dB")
    reading_text = ", ".join(readings)

    if deviation_labels:
        state = ", ".join(deviation_labels)
        if issues:
            rating = "uncomfortable"
            summary = (
                f"Uncomfortable: {'; '.join(issue.detail for issue in issues)}"
                f"{'; ' if advisories else ''}{'; '.join(advisories)} "
                f"({reading_text})"
            )
        else:
            rating = "good"
            summary = f"Good, but {'; '.join(advisories)} ({reading_text})"
    else:
        core_measured = (
            temperature_display is not None and humidity_value is not None
        )
        if core_measured:
            state = "Ideal"
            rating = "ideal"
            summary = f"Ideal for sleep ({reading_text})"
        else:
            state = "Good"
            rating = "good"
            summary = (
                f"Good ({reading_text}); temperature and humidity are not both "
                "measured"
            )

    return ComfortResult(
        state=state,
        rating=rating,
        issues=issue_codes,
        issue_labels=issue_labels,
        advisories=tuple(advisories),
        summary=summary,
        temperature_status=temperature_status,
        humidity_status=humidity_status,
        brightness_status=brightness_status,
        noise_status=noise_status,
        temperature_c=(
            round(float(temperature_c), 1) if temperature_c is not None else None
        ),
        temperature_display=temperature_display,
        temperature_unit=unit,
        humidity=humidity_value,
        illuminance_lx=illuminance_value,
        noise_db=noise_value,
        wifi_signal_dbm=wifi_signal_dbm,
        settings=cfg,
    )


def evaluate_safety(
    *,
    temperature_c: float | None = None,
    humidity: float | None = None,
    settings: ComfortSettings | None = None,
    temperature_unit: str = "°C",
) -> SafetyResult:
    """Evaluate room safety from temperature and humidity only.

    Brightness and noise are deliberately excluded: they can be uncontrollable
    or caused by the baby and never clear the ``safe`` flag.
    """
    cfg = settings or ComfortSettings()
    unit = "°F" if _is_fahrenheit(temperature_unit) else "°C"
    issues: list[_Issue] = []
    readings: list[str] = []
    temperature_measured = temperature_c is not None
    humidity_measured = humidity is not None

    if temperature_c is not None:
        temp = float(temperature_c)
        temp_text = format_temperature(temp, unit, decimals=1)
        readings.append(temp_text)
        limit_text = format_temperature_range(
            cfg.temperature_min_c, cfg.temperature_max_c, unit
        )
        if temp < cfg.temperature_min_c:
            issues.append(
                _Issue(
                    "too_cold",
                    "Too cold",
                    f"{temp_text} is below the safe minimum ({limit_text})",
                )
            )
        elif temp > cfg.temperature_max_c:
            issues.append(
                _Issue(
                    "too_hot",
                    "Too hot",
                    f"{temp_text} is above the safe maximum ({limit_text})",
                )
            )

    if humidity is not None:
        hum = float(humidity)
        humidity_text = f"{_format_number(hum, 1)}%"
        readings.append(f"{humidity_text} humidity")
        if hum < cfg.humidity_min:
            issues.append(
                _Issue(
                    "too_dry",
                    "Too dry",
                    f"{humidity_text} is below the safe minimum "
                    f"({_format_number(cfg.humidity_min)}%)",
                )
            )
        elif hum > cfg.humidity_max:
            issues.append(
                _Issue(
                    "too_humid",
                    "Too humid",
                    f"{humidity_text} is above the safe maximum "
                    f"({_format_number(cfg.humidity_max)}%)",
                )
            )

    if issues:
        reading_text = ", ".join(readings)
        return SafetyResult(
            status="unsafe",
            safe=False,
            issues=tuple(issue.code for issue in issues),
            issue_labels=tuple(issue.label for issue in issues),
            summary=(
                f"Unsafe: {'; '.join(issue.detail for issue in issues)} "
                f"({reading_text})"
            ),
        )
    if temperature_measured or humidity_measured:
        reading_text = ", ".join(readings)
        covered = (
            "temperature and humidity are"
            if temperature_measured and humidity_measured
            else "measured readings are"
        )
        return SafetyResult(
            status="safe",
            safe=True,
            issues=(),
            issue_labels=(),
            summary=f"Safe: {covered} within safe limits ({reading_text})",
        )
    return SafetyResult(
        status="unknown",
        safe=None,
        issues=(),
        issue_labels=(),
        summary="No temperature or humidity data for safety evaluation yet",
    )


def comfort_attributes(result: ComfortResult) -> dict[str, Any]:
    """Return HA sensor attributes for a comfort result."""
    cfg = result.settings
    unit = result.temperature_unit
    ideal_t = format_temperature_range(
        cfg.ideal_temperature_min_c, cfg.ideal_temperature_max_c, unit
    )
    limit_t = format_temperature_range(
        cfg.temperature_min_c, cfg.temperature_max_c, unit
    )
    ideal_h = (
        f"{_format_number(cfg.ideal_humidity_min)}–"
        f"{_format_number(cfg.ideal_humidity_max)}%"
    )
    limit_h = (
        f"{_format_number(cfg.humidity_min)}–"
        f"{_format_number(cfg.humidity_max)}%"
    )
    attrs: dict[str, Any] = {
        "rating": result.rating,
        "issues": list(result.issues),
        "issue_labels": list(result.issue_labels),
        "advisories": list(result.advisories),
        "summary": result.summary,
        "temperature_status": result.temperature_status,
        "humidity_status": result.humidity_status,
        "brightness_status": result.brightness_status,
        "noise_status": result.noise_status,
        "temperature": result.temperature_display,
        "temperature_c": result.temperature_c,
        "temperature_f": (
            round(_c_to_f(float(result.temperature_c)), 1)
            if result.temperature_c is not None
            else None
        ),
        "temperature_unit": unit,
        "humidity": result.humidity,
        "brightness_lx": result.illuminance_lx,
        "noise_db": result.noise_db,
        "wifi_signal_dbm": result.wifi_signal_dbm,
        "ideal_temperature_range": ideal_t,
        "safe_temperature_range": limit_t,
        "ideal_temperature_min": (
            _display_temperature(cfg.ideal_temperature_min_c, unit)
        ),
        "ideal_temperature_max": (
            _display_temperature(cfg.ideal_temperature_max_c, unit)
        ),
        "safe_temperature_min": _display_temperature(cfg.temperature_min_c, unit),
        "safe_temperature_max": _display_temperature(cfg.temperature_max_c, unit),
        "ideal_humidity_range": ideal_h,
        "safe_humidity_range": limit_h,
        "ideal_brightness_max_lx": cfg.ideal_illuminance_max_lx,
        "safe_brightness_max_lx": cfg.illuminance_max_lx,
        "ideal_noise_max_db": cfg.ideal_noise_max_db,
        "safe_noise_max_db": cfg.noise_max_db,
    }
    return {key: value for key, value in attrs.items() if value is not None}


def safety_attributes(result: SafetyResult) -> dict[str, Any]:
    """Return HA sensor attributes for the independent safety evaluation."""
    return {
        "safe": result.safe,
        "safety_status": result.status,
        "safety_issues": list(result.issues),
        "safety_issue_labels": list(result.issue_labels),
        "safety_summary": result.summary,
    }


def _float_option(entry: Any, key: str, default: float, low: float, high: float) -> float:
    value = entry.options.get(key, entry.data.get(key, default))
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def comfort_settings_from_entry(entry: Any) -> ComfortSettings:
    """Load comfort/safety thresholds from config-entry options with defaults."""
    temp_min = _float_option(
        entry,
        CONF_COMFORT_TEMPERATURE_MIN,
        DEFAULT_COMFORT_TEMPERATURE_MIN,
        MIN_COMFORT_TEMPERATURE,
        MAX_COMFORT_TEMPERATURE,
    )
    temp_max = _float_option(
        entry,
        CONF_COMFORT_TEMPERATURE_MAX,
        DEFAULT_COMFORT_TEMPERATURE_MAX,
        MIN_COMFORT_TEMPERATURE,
        MAX_COMFORT_TEMPERATURE,
    )
    if temp_max <= temp_min:
        temp_min = DEFAULT_COMFORT_TEMPERATURE_MIN
        temp_max = DEFAULT_COMFORT_TEMPERATURE_MAX
    hum_min = _float_option(
        entry, CONF_COMFORT_HUMIDITY_MIN, DEFAULT_COMFORT_HUMIDITY_MIN, 0.0, 100.0
    )
    hum_max = _float_option(
        entry, CONF_COMFORT_HUMIDITY_MAX, DEFAULT_COMFORT_HUMIDITY_MAX, 0.0, 100.0
    )
    if hum_max <= hum_min:
        hum_min = DEFAULT_COMFORT_HUMIDITY_MIN
        hum_max = DEFAULT_COMFORT_HUMIDITY_MAX
    ideal_temp_min = _float_option(
        entry,
        CONF_COMFORT_IDEAL_TEMPERATURE_MIN,
        DEFAULT_COMFORT_IDEAL_TEMPERATURE_MIN,
        MIN_COMFORT_TEMPERATURE,
        MAX_COMFORT_TEMPERATURE,
    )
    ideal_temp_max = _float_option(
        entry,
        CONF_COMFORT_IDEAL_TEMPERATURE_MAX,
        DEFAULT_COMFORT_IDEAL_TEMPERATURE_MAX,
        MIN_COMFORT_TEMPERATURE,
        MAX_COMFORT_TEMPERATURE,
    )
    if ideal_temp_max <= ideal_temp_min:
        ideal_temp_min = IDEAL_TEMPERATURE_MIN_C
        ideal_temp_max = IDEAL_TEMPERATURE_MAX_C
    ideal_hum_min = _float_option(
        entry,
        CONF_COMFORT_IDEAL_HUMIDITY_MIN,
        DEFAULT_COMFORT_IDEAL_HUMIDITY_MIN,
        0.0,
        100.0,
    )
    ideal_hum_max = _float_option(
        entry,
        CONF_COMFORT_IDEAL_HUMIDITY_MAX,
        DEFAULT_COMFORT_IDEAL_HUMIDITY_MAX,
        0.0,
        100.0,
    )
    if ideal_hum_max <= ideal_hum_min:
        ideal_hum_min = IDEAL_HUMIDITY_MIN
        ideal_hum_max = IDEAL_HUMIDITY_MAX
    illuminance_max = _float_option(
        entry,
        CONF_COMFORT_ILLUMINANCE_MAX,
        DEFAULT_COMFORT_ILLUMINANCE_MAX,
        MIN_COMFORT_ILLUMINANCE,
        MAX_COMFORT_ILLUMINANCE,
    )
    noise_max = _float_option(
        entry,
        CONF_SOUND_THRESHOLD_DB,
        DEFAULT_SOUND_THRESHOLD_DB,
        MIN_SOUND_THRESHOLD_DB,
        MAX_SOUND_THRESHOLD_DB,
    )
    return ComfortSettings(
        temperature_min_c=temp_min,
        temperature_max_c=temp_max,
        humidity_min=hum_min,
        humidity_max=hum_max,
        illuminance_max_lx=illuminance_max,
        noise_max_db=noise_max,
        ideal_temperature_min_c=ideal_temp_min,
        ideal_temperature_max_c=ideal_temp_max,
        ideal_humidity_min=ideal_hum_min,
        ideal_humidity_max=ideal_hum_max,
        ideal_illuminance_max_lx=min(IDEAL_ILLUMINANCE_MAX_LX, illuminance_max),
        ideal_noise_max_db=min(IDEAL_NOISE_MAX_DB, noise_max),
    )

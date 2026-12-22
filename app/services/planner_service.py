from app.services.capture_history_service import history_advice
import math
from app.core.calculation_cache import astronomy_calculation
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.planning_context import ObservatoryContext
from app.core.planning_context import use_observatory_context
from app.data.rig_profiles import get_rig_profile
from app.data.targets import TARGETS, get_target_angular_size
from app.data.seasonal_targets import SEASONAL_TARGETS
from app.services.deep_sky_catalog import shortlist, get_entry, imaging_suitability
from app.models import Capture
from app.services.advisor_service import get_catalog_exposure_advice
from app.services.advisor_service import get_exposure_advice, build_advisor_recommendation
from app.services.astronomy_service import (
    get_altitude_at,
    get_altitudes_at,
    get_horizontal_positions_at,
    get_darkness_info,
    get_darkness_window_datetimes,
    get_moon_info,
    get_moon_separation_at,
    get_moon_warning_at,
    get_transit_time,
    prepare_fixed_target_transits,
    prepare_fixed_target_altitudes,
    prepare_fixed_target_details,
)
from app.services.imaging_settings_service import apply_tonight_settings
from app.services.mosaic_service import MOSAIC_NOTE, mosaic_advice
from app.services.obstruction_service import (
    evaluate_profile_visibility,
    profile_sample_times,
)
from app.services.portfolio_service import TARGET_PRIORITY
from app.services.weather_service import ASTRO_FORECAST_MAX_MATCH_HOURS
from app.services.weather_service import HEAT_CAUTION_F
from app.services.weather_service import HEAT_STOP_F
from app.services.weather_service import calculate_observing_rating
from app.services.weather_service import get_weather_summary
from app.core.planner_config import (
    ALTITUDE_SCORES,
    DARK_TIME_SCORES,
    PLANNER_PENALTIES,
    PLANNER_WEIGHTS,
)


MINIMUM_ALTITUDE_DEGREES = 35.0
SAMPLE_INTERVAL_MINUTES = 15
MINIMUM_USABLE_DARK_MINUTES = 30


from app.core.request_timing import timed

def _context_equipment_label(context: ObservatoryContext) -> str:
    if context.rig_profile_key:
        rig = get_rig_profile(context.rig_profile_key)
        if rig is not None:
            if rig.manufacturer.upper() == "DWARFLAB":
                return rig.model.replace("DWARF", "Dwarf").replace(
                    "mini", "Mini"
                )
            return f"{rig.manufacturer} {rig.model}"

    return "smart telescope"


def get_priority_bonus(object_name: str) -> int:
    if object_name not in TARGET_PRIORITY:
        return 0

    position = TARGET_PRIORITY.index(object_name)
    return (len(TARGET_PRIORITY) - position) * 5


def get_moon_score_adjustment(
    moon_separation: Optional[float],
    moon_warning: Optional[str],
) -> int:
    if moon_separation is None:
        return -5

    if moon_warning is None:
        return 0

    warning = moon_warning.lower()

    if warning.startswith("none"):
        return 10
    if warning.startswith("minimal"):
        return 8
    if warning.startswith("low"):
        return 3
    if warning.startswith("moderate"):
        return -10
    if warning.startswith("high"):
        return -25

    return 0


def generate_sample_times(
    dark_start: datetime,
    dark_end: datetime,
) -> List[datetime]:
    sample_times = []
    current_time = dark_start.astimezone(timezone.utc)
    end_utc = dark_end.astimezone(timezone.utc)

    while current_time <= end_utc:
        sample_times.append(current_time.astimezone(dark_start.tzinfo))
        current_time += timedelta(minutes=SAMPLE_INTERVAL_MINUTES)

    if not sample_times or sample_times[-1].astimezone(timezone.utc) < end_utc:
        sample_times.append(dark_end)

    return sample_times


def find_longest_usable_run(usable_samples: List) -> List:
    if not usable_samples:
        return []

    longest_run = []
    current_run = []
    previous_time = None

    for sample_time, altitude in usable_samples:
        if (
            previous_time is None
            or sample_time.astimezone(timezone.utc) - previous_time.astimezone(timezone.utc)
            <= timedelta(minutes=SAMPLE_INTERVAL_MINUTES + 1)
        ):
            current_run.append((sample_time, altitude))
        else:
            if len(current_run) > len(longest_run):
                longest_run = current_run
            current_run = [(sample_time, altitude)]

        previous_time = sample_time

    if len(current_run) > len(longest_run):
        longest_run = current_run

    return longest_run


def get_dark_visibility(
    object_name: str,
    dark_start: datetime,
    dark_end: datetime,
    additional_sample_times: Optional[List[datetime]] = None,
    observatory: Optional[ObservatoryContext] = None,
) -> Dict:
    context = use_observatory_context(observatory)
    if context.obstruction_profile is not None:
        return _get_obstruction_visibility(object_name, dark_start, dark_end, context)

    sample_times = generate_sample_times(
        dark_start=dark_start,
        dark_end=dark_end,
    )

    all_sample_times = [
        *sample_times,
        *(additional_sample_times or []),
    ]
    all_altitudes = get_altitudes_at(
        target_name=object_name,
        observation_datetimes=all_sample_times,
        observatory=observatory,
    )
    sampled_altitudes = all_altitudes[:len(sample_times)]
    altitude_samples = []

    for sample_time, altitude in zip(
        sample_times,
        sampled_altitudes,
    ):
        if altitude is None or not math.isfinite(altitude):
            return {
                "known_position": False,
                "usable_dark_minutes": 0,
                "usable_dark_hours": 0.0,
                "maximum_dark_altitude": None,
                "average_dark_altitude": None,
                "recommended_start_datetime": None,
                "recommended_end_datetime": None,
                "target_geometry": None,
            }

        altitude_samples.append((sample_time, altitude))

    peak_time, peak_altitude = max(
        altitude_samples,
        key=lambda sample: sample[1],
    )
    def local_time_label(value: datetime) -> str:
        label = value.strftime("%I:%M %p").lstrip("0")
        if value.date() > dark_start.date():
            return f"{label} next day"
        return label

    target_geometry = {
        "samples": [
            {
                "at": sample_time.isoformat(),
                "altitude_degrees": round(altitude, 1),
                "label": local_time_label(sample_time),
            }
            for sample_time, altitude in altitude_samples
        ],
        "peak_altitude_degrees": round(peak_altitude, 1),
        "peak_at": peak_time.isoformat(),
        "peak_label": local_time_label(peak_time),
    }

    all_altitudes = [altitude for _, altitude in altitude_samples]
    usable_samples = [
        (sample_time, altitude)
        for sample_time, altitude in altitude_samples
        if altitude >= MINIMUM_ALTITUDE_DEGREES
    ]

    if not usable_samples:
        return {
            "known_position": True,
            "usable_dark_minutes": 0,
            "usable_dark_hours": 0.0,
            "maximum_dark_altitude": round(max(all_altitudes), 1),
            "average_dark_altitude": round(
                sum(all_altitudes) / len(all_altitudes),
                1,
            ),
            "recommended_start_datetime": None,
            "recommended_end_datetime": None,
            "target_geometry": target_geometry,
        }

    # Refine only threshold crossings to one-minute sampling. This preserves
    # efficient coarse sky curves without ending a run fifteen minutes early.
    from app.services.astronomy_samples import threshold_refinement_times
    refinements = list(threshold_refinement_times(
        sample_times, sampled_altitudes, MINIMUM_ALTITUDE_DEGREES))
    if refinements:
        refined_altitudes = get_altitudes_at(target_name=object_name,
            observation_datetimes=refinements, observatory=observatory)
        altitude_samples.extend(zip(refinements, refined_altitudes))
        altitude_samples.sort(key=lambda sample: sample[0].astimezone(timezone.utc))
    runs = []
    current_run = []
    for sample in altitude_samples:
        if sample[1] is not None and math.isfinite(sample[1]) and sample[1] >= MINIMUM_ALTITUDE_DEGREES:
            current_run.append(sample)
        elif current_run:
            runs.append(current_run)
            current_run = []
    if current_run:
        runs.append(current_run)
    longest_run = max(runs, key=lambda run: (run[-1][0].astimezone(timezone.utc)
                      - run[0][0].astimezone(timezone.utc)).total_seconds(), default=[])

    if not longest_run:
        return {
            "known_position": True,
            "usable_dark_minutes": 0,
            "usable_dark_hours": 0.0,
            "maximum_dark_altitude": round(max(all_altitudes), 1),
            "average_dark_altitude": round(
                sum(all_altitudes) / len(all_altitudes),
                1,
            ),
            "recommended_start_datetime": None,
            "recommended_end_datetime": None,
            "target_geometry": target_geometry,
        }

    recommended_start = longest_run[0][0]
    # Stop at the last verified clear sample, not the next (possibly below-floor)
    # sample. Preserve every disjoint clear interval for the scheduler.
    recommended_end = longest_run[-1][0]
    usable_minutes = int(
        (recommended_end.astimezone(timezone.utc) - recommended_start.astimezone(timezone.utc)).total_seconds() / 60
    )
    usable_altitudes = [altitude for _, altitude in longest_run]

    return {
        "known_position": True,
        "usable_dark_minutes": usable_minutes,
        "usable_dark_hours": round(usable_minutes / 60, 2),
        "maximum_dark_altitude": round(max(usable_altitudes), 1),
        "average_dark_altitude": round(
            sum(usable_altitudes) / len(usable_altitudes),
            1,
        ),
        "recommended_start_datetime": recommended_start,
        "recommended_end_datetime": recommended_end,
        "schedule_windows": [
            {"start": run[0][0].isoformat(), "end": run[-1][0].isoformat()}
            for run in runs if run[-1][0].astimezone(timezone.utc) > run[0][0].astimezone(timezone.utc)
        ],
        "target_geometry": target_geometry,
    }


def _get_obstruction_visibility(object_name, dark_start, dark_end, context):
    if dark_start.utcoffset() is None or dark_end.utcoffset() is None:
        raise ValueError("Obstruction planning requires timezone-aware datetimes")
    site_timezone = ZoneInfo(context.timezone_name)
    dark_start = dark_start.astimezone(site_timezone)
    dark_end = dark_end.astimezone(site_timezone)
    times = profile_sample_times(dark_start, dark_end)
    positions = get_horizontal_positions_at(object_name, times, observatory=context)
    windows, reasons = evaluate_profile_visibility(
        context.obstruction_profile, times, positions, MINIMUM_ALTITUDE_DEGREES,
    )
    longest = max(windows, key=lambda window: window[1] - window[0], default=None)
    start, end = longest if longest else (None, None)
    minutes = int((end - start).total_seconds() / 60) if longest else 0
    valid = [(at, position) for at, position in zip(times, positions)
             if position is not None and all(math.isfinite(value) for value in position)]
    selected = [(at, position) for at, position in valid
                if longest and start <= at <= end]
    altitudes = [position[1] for _, position in selected or valid]
    peak = max(valid, key=lambda sample: sample[1][1], default=None)

    def label(at):
        value = at.strftime("%I:%M %p").lstrip("0")
        return value + (" next day" if at.date() > dark_start.date() else "")

    geometry = None if peak is None else {
        "samples": [{"at": at.isoformat(), "altitude_degrees": round(position[1], 1),
                     "azimuth_degrees": round(position[0], 1), "label": label(at)}
                    for at, position in valid],
        "peak_altitude_degrees": round(peak[1][1], 1),
        "peak_at": peak[0].isoformat(),
        "peak_label": label(peak[0]),
    }
    explanation = (
        "User-supplied obstruction profile applied; only the longest contiguous "
        "clear window is recommended. One-minute target-center sampling with a "
        f"{context.obstruction_profile.clearance_degrees:g}° clearance margin "
        "is advisory and does not guarantee the full image frame is clear."
    )
    if reasons:
        explanation += " Excluded intervals: " + "; ".join(reasons) + "."
    if minutes < MINIMUM_USABLE_DARK_MINUTES:
        explanation += f" The longest clear window is shorter than the usual {MINIMUM_USABLE_DARK_MINUTES}-minute minimum. A shorter session may still finish a goal."
    return {
        "known_position": bool(valid),
        "usable_dark_minutes": minutes,
        "usable_dark_hours": round(minutes / 60, 2),
        "maximum_dark_altitude": round(max(altitudes), 1) if altitudes else None,
        "average_dark_altitude": round(sum(altitudes) / len(altitudes), 1) if altitudes else None,
        "recommended_start_datetime": start,
        "recommended_end_datetime": end,
        "target_geometry": geometry,
        "obstruction_explanation": explanation,
        "obstruction_windows": [(left.isoformat(), right.isoformat()) for left, right in windows],
        "obstruction_exclusion_reasons": reasons,
    }

def get_altitude_score(
    maximum_altitude: Optional[float],
) -> int:
    if maximum_altitude is None:
        return ALTITUDE_SCORES[
            "unknown"
        ]

    if maximum_altitude >= 70:
        return ALTITUDE_SCORES[
            "70_plus"
        ]

    if maximum_altitude >= 55:
        return ALTITUDE_SCORES[
            "55_plus"
        ]

    if maximum_altitude >= 40:
        return ALTITUDE_SCORES[
            "40_plus"
        ]

    if maximum_altitude >= 30:
        return ALTITUDE_SCORES[
            "30_plus"
        ]

    if maximum_altitude >= 20:
        return ALTITUDE_SCORES[
            "20_plus"
        ]

    return ALTITUDE_SCORES[
        "below_20"
    ]

def get_average_altitude_score(
    average_altitude: Optional[float],
) -> int:
    if average_altitude is None:
        return -60

    if average_altitude >= 65:
        return 30

    if average_altitude >= 55:
        return 24

    if average_altitude >= 45:
        return 18

    if average_altitude >= 35:
        return 10

    if average_altitude >= 20:
        return 4

    return -50

def get_dark_time_score(
    usable_dark_minutes: int,
) -> int:
    if usable_dark_minutes >= 240:
        return DARK_TIME_SCORES[
            "240_plus"
        ]

    if usable_dark_minutes >= 180:
        return DARK_TIME_SCORES[
            "180_plus"
        ]

    if usable_dark_minutes >= 120:
        return DARK_TIME_SCORES[
            "120_plus"
        ]

    if usable_dark_minutes >= 60:
        return DARK_TIME_SCORES[
            "60_plus"
        ]

    if usable_dark_minutes >= 45:
        return DARK_TIME_SCORES[
            "45_plus"
        ]

    return DARK_TIME_SCORES[
        "below_45"
    ]

def build_selection_reason(
    object_name: str,
    maximum_altitude: Optional[float],
    usable_dark_hours: float,
    remaining_hours: float,
    moon_warning: Optional[str],
) -> str:
    reasons = []

    if maximum_altitude is not None:
        reasons.append(
            f"reaches {maximum_altitude:.1f}° during astronomical darkness"
        )

    reasons.append(f"has {usable_dark_hours:.2f} usable dark hours tonight")

    if remaining_hours > 0:
        reasons.append(
            f"needs {remaining_hours:.2f} more integration hours"
        )
    else:
        reasons.append("has reached its current integration goal")

    if (
        moon_warning
        and not moon_warning.lower().startswith("none")
    ):
        reasons.append(moon_warning)

    cleaned_reasons = [reason.rstrip(".") for reason in reasons]

    return (
        f"{object_name} was ranked because it "
        + ", ".join(cleaned_reasons)
        + "."
    )


def _merge_local_alias_advice(db, object_name, advisor, aliases):
    others = [name for name in aliases if name != object_name]
    if not others:
        return advisor
    progress = {object_name: {"seconds": advisor["current_integration_seconds"]}}
    for name in others:
        progress[name] = {"seconds": get_exposure_advice(db=db, object_name=name)["current_integration_seconds"]}
    combined = history_advice(object_name, progress)
    result = dict(advisor)
    for key in ("current_integration_seconds", "current_integration_hours", "remaining_seconds",
                "remaining_hours", "goal_hours", "goal_options", "integration_goal_note", "status"):
        result[key] = combined[key]
    exposure = result.get("recommended_sub_exposure_seconds")
    result["additional_subframes_needed"] = math.ceil(result["remaining_seconds"]/exposure) if exposure else None
    result["recommendation"] = build_advisor_recommendation(object_name, result["remaining_hours"],
        result["additional_subframes_needed"], exposure, result.get("recommended_gain"), result.get("recommended_filter"))
    return result


def build_target_plan(
    db: Session,
    object_name: str,
    dark_start: datetime,
    dark_end: datetime,
    observatory: Optional[ObservatoryContext] = None,
    use_capture_history: bool = True,
    capture_progress: Optional[Dict] = None,
    history_aliases: Optional[List[str]] = None,
) -> Dict:
    if use_capture_history:
        try:
            advisor = get_exposure_advice(db=db, object_name=object_name)
        except ValueError as error:
            if str(error) != f"Target '{object_name.strip().upper()}' was not found.":
                raise
            advisor = get_catalog_exposure_advice(object_name)
        advisor = _merge_local_alias_advice(db, object_name, advisor, history_aliases or [])
    else:
        advisor = history_advice(object_name, capture_progress)

    midpoint = (dark_start.astimezone(timezone.utc) +
                (dark_end.astimezone(timezone.utc) - dark_start.astimezone(timezone.utc)) / 2).astimezone(dark_start.tzinfo)
    current_time = datetime.now(dark_start.tzinfo)

    visibility = get_dark_visibility(
        object_name=object_name,
        dark_start=dark_start,
        dark_end=dark_end,
        additional_sample_times=[
            midpoint,
            current_time,
        ],
        observatory=observatory,
    )

    altitude_at_midpoint = get_altitude_at(
        target_name=object_name,
        observation_datetime=midpoint,
        observatory=observatory,
    )

    moon_separation = get_moon_separation_at(
        target_name=object_name,
        observation_datetime=midpoint,
        observatory=observatory,
    )

    moon_warning = get_moon_warning_at(
        target_name=object_name,
        observation_datetime=midpoint,
        observatory=observatory,
    )

    usable_dark_minutes = visibility["usable_dark_minutes"]

    observable = (
        visibility["known_position"]
        and (usable_dark_minutes >= MINIMUM_USABLE_DARK_MINUTES
             or 0 < advisor["remaining_seconds"] <= max(usable_dark_minutes - 5, 0) * 60)
    )

    confidence_score = (
        float(advisor["confidence"])
        * PLANNER_WEIGHTS[
            "advisor_confidence"
        ]
    )

    priority_score = (
        (
            get_priority_bonus(object_name)
            if use_capture_history
            else 0
        )
        * PLANNER_WEIGHTS[
            "portfolio_priority"
        ]
    )

    maximum_altitude_score = (
        get_altitude_score(
            visibility[
                "maximum_dark_altitude"
            ]
        )
        * PLANNER_WEIGHTS[
            "maximum_altitude"
        ]
    )

    average_altitude_score = (
        get_average_altitude_score(
            visibility[
                "average_dark_altitude"
            ]
        )
        * PLANNER_WEIGHTS[
            "average_altitude"
        ]
    )

    dark_time_score = (
        get_dark_time_score(
            usable_dark_minutes
        )
        * PLANNER_WEIGHTS[
            "usable_dark_time"
        ]
    )

    moon_score = (
        get_moon_score_adjustment(
            moon_separation=moon_separation,
            moon_warning=moon_warning,
        )
        * PLANNER_WEIGHTS[
            "moon_conditions"
        ]
    )

    quality = imaging_suitability(get_entry(object_name),
        get_rig_profile(use_observatory_context(observatory).rig_profile_key or ""),
        use_observatory_context(observatory).bortle_class)
    score = (
        quality["adjustment"]
        + confidence_score
        + priority_score
        + maximum_altitude_score
        + average_altitude_score
        + dark_time_score
        + moon_score
    )

    if advisor["remaining_seconds"] == 0:
        score -= PLANNER_PENALTIES[
            "completed_target"
        ]

    if not observable:
        score -= PLANNER_PENALTIES[
            "not_observable"
        ]

    recommended_start_datetime = visibility["recommended_start_datetime"]
    recommended_end_datetime = visibility["recommended_end_datetime"]

    recommended_start = (
        recommended_start_datetime.strftime("%Y-%m-%d %I:%M %p")
        if recommended_start_datetime is not None
        else None
    )
    recommended_end = (
        recommended_end_datetime.strftime("%Y-%m-%d %I:%M %p")
        if recommended_end_datetime is not None
        else None
    )

    selection_reason = build_selection_reason(
        object_name=object_name,
        maximum_altitude=visibility["maximum_dark_altitude"],
        usable_dark_hours=visibility["usable_dark_hours"],
        remaining_hours=advisor["remaining_hours"],
        moon_warning=moon_warning,
    )

    suitability_note = "Beginner imaging preference (heuristic, not an image-quality guarantee): " + " ".join(quality["reasons"])
    selection_reason += " " + suitability_note
    if visibility.get("obstruction_explanation"):
        selection_reason += " " + visibility["obstruction_explanation"]

    return {
        "advisor": advisor,
        "suitability_note": suitability_note,
        "imaging_suitability": quality,
        "planner_score": round(score, 1),
        "observable": observable,
        "current_altitude": get_altitude_at(
            target_name=object_name,
            observation_datetime=current_time,
            observatory=observatory,
        ),
        "altitude_at_dark_midpoint": altitude_at_midpoint,
        "maximum_dark_altitude": visibility["maximum_dark_altitude"],
        "average_dark_altitude": visibility["average_dark_altitude"],
        "target_geometry": visibility["target_geometry"],
        "usable_dark_minutes": usable_dark_minutes,
        "usable_dark_hours": visibility["usable_dark_hours"],
        "transit_time": get_transit_time(
            object_name,
            reference_datetime=dark_start,
            observatory=observatory,
        ),
        "recommended_start": recommended_start,
        "recommended_end": recommended_end,
        "schedule_windows": visibility.get("schedule_windows"),
        "moon_separation_degrees": moon_separation,
        "moon_warning": moon_warning,
        "selection_reason": selection_reason,
    }


def get_distinct_targets(db: Session) -> List[str]:
    rows = (
        db.query(Capture.object_name)
        .filter(Capture.object_name.isnot(None))
        .filter(Capture.object_name != "")
        .distinct()
        .all()
    )

    return sorted(
        {
            object_name.strip().upper()
            for (object_name,) in rows
            if object_name
        }
    )


def get_weather_decision(weather: Dict) -> str:
    observing_rating = weather.get("observing_rating")

    if observing_rating is None:
        return "Conditions Unknown"
    temperature = weather.get("planned_temperature_f")
    if temperature is not None and temperature >= HEAT_STOP_F:
        return "Do Not Image"
    cloud = weather.get("planned_cloud_cover_percent", weather.get("cloud_cover_percent"))
    sources = weather.get("planned_cloud_forecast_sources")
    if (cloud is not None and cloud >= 25
            or (weather.get("planned_cloud_forecast_spread") or 0) >= 30
            or sources is not None and len(sources) < 2
            or weather.get("cache_status") == "stale"
            or "cached weather" in weather.get("status", "").lower()):
        # Forecast clouds affect opportunity, not an equipment-safety veto.
        return "Use Caution"
    if observing_rating >= 4:
        return "Proceed"
    if observing_rating == 3:
        return "Use Caution"

    return "Do Not Image"


def _forecast_temperature_for_start(
    weather: Dict,
    scheduled_start: Optional[str],
) -> Optional[Dict]:
    """Return the hourly forecast nearest a planned local start time."""
    if not scheduled_start:
        return None

    try:
        planned_start = datetime.strptime(
            scheduled_start,
            "%Y-%m-%d %I:%M %p",
        )
    except ValueError:
        return None

    detailed_forecast = weather.get("hourly_forecast") or {}
    forecast = weather.get("hourly_temperature_f") or {}
    candidates = []
    forecast_times = set(forecast) | set(detailed_forecast)
    for time_text in forecast_times:
        try:
            forecast_time = datetime.fromisoformat(time_text)
        except (TypeError, ValueError):
            continue
        conditions = dict(detailed_forecast.get(time_text) or {})
        conditions.setdefault("temperature_f", forecast.get(time_text))
        candidates.append(
            (
                abs(forecast_time - planned_start),
                forecast_time,
                conditions,
            )
        )

    if not candidates:
        return None

    difference, forecast_time, conditions = min(
        candidates,
        key=lambda item: item[0],
    )
    if difference > timedelta(minutes=60):
        return None
    return {
        **conditions,
        "forecast_time": forecast_time.strftime("%Y-%m-%d %I:%M %p"),
    }


def _astro_forecast_for_start(
    weather: Dict,
    scheduled_start: Optional[str],
) -> Optional[Dict]:
    """Return the 7Timer ASTRO point nearest a planned local start."""
    if not scheduled_start:
        return None
    try:
        planned_start = datetime.strptime(
            scheduled_start,
            "%Y-%m-%d %I:%M %p",
        )
    except ValueError:
        return None

    candidates = []
    for time_text, forecast in (
        weather.get("hourly_astro_forecast") or {}
    ).items():
        try:
            forecast_time = datetime.fromisoformat(time_text)
        except (TypeError, ValueError):
            continue
        candidates.append(
            (
                abs(forecast_time - planned_start),
                forecast_time,
                forecast,
            )
        )
    if not candidates:
        return None

    difference, forecast_time, forecast = min(
        candidates,
        key=lambda item: item[0],
    )
    if difference > timedelta(hours=ASTRO_FORECAST_MAX_MATCH_HOURS):
        return None
    return {
        **forecast,
        "forecast_time": forecast_time.strftime("%Y-%m-%d %I:%M %p"),
    }


def _apply_planned_heat_safeguard(
    weather: Dict,
    scheduled_start: Optional[str],
) -> None:
    """Apply planned-start weather and astronomy forecast conditions."""
    forecast = _forecast_temperature_for_start(weather, scheduled_start)
    if forecast is not None:
        temperature_f = forecast.get("temperature_f")
        weather["planned_temperature_f"] = temperature_f
        weather["planned_temperature_at"] = forecast["forecast_time"]
        if "cloud_forecast_sources" in forecast:
            weather["planned_cloud_forecast_sources"] = forecast["cloud_forecast_sources"]
            weather["planned_cloud_forecast_spread"] = forecast.get("cloud_forecast_spread", 0)
        for field in (
            "cloud_cover_percent",
            "humidity_percent",
            "dew_point_f",
            "wind_speed_mph",
        ):
            value = forecast.get(field)
            if value is not None:
                weather[f"planned_{field}"] = value

    astro_forecast = _astro_forecast_for_start(weather, scheduled_start)
    if astro_forecast is not None:
        for field in ("seeing_index", "transparency_index"):
            value = astro_forecast.get(field)
            if value is not None:
                weather[f"planned_{field}"] = value
        weather["planned_seeing_forecast_at"] = astro_forecast["forecast_time"]
        weather["planned_transparency_forecast_at"] = astro_forecast[
            "forecast_time"
        ]

    if forecast is None:
        return

    temperature_f = forecast.get("temperature_f")

    rating = weather.get("observing_rating")
    if rating is None:
        return

    planned_weather_available = any(
        weather.get(f"planned_{field}") is not None
        for field in (
            "cloud_cover_percent",
            "humidity_percent",
            "wind_speed_mph",
        )
    )
    if planned_weather_available:
        rating = calculate_observing_rating(
            weather.get("planned_cloud_cover_percent"),
            weather.get("planned_humidity_percent"),
            weather.get("planned_wind_speed_mph"),
        )
        weather["observing_rating"] = rating

    if temperature_f is None:
        return

    if temperature_f >= HEAT_STOP_F:
        weather["observing_rating"] = min(rating, 2)
    elif temperature_f >= HEAT_CAUTION_F:
        weather["observing_rating"] = min(rating, 3)


@timed("planner")
@astronomy_calculation
def get_tonight_plan(
    db: Session,
    observatory: Optional[ObservatoryContext] = None,
    *,
    target_names: Optional[Iterable[str]] = None,
    use_capture_history: bool = True,
    capture_progress: Optional[Dict] = None,
    equatorial_mode_enabled: bool = False,
) -> Dict:
    from time import perf_counter
    import logging
    started = perf_counter()
    context = use_observatory_context(observatory)
    visibility_requirement = (
        "continuously above the minimum altitude and clear of the supplied obstructions"
        if context.obstruction_profile is not None else "above the minimum altitude"
    )
    weather = get_weather_summary(
        context.postal_code or "",
        observatory=context,
    )
    weather_seconds = perf_counter() - started
    moon = get_moon_info(observatory=context)
    dark_window = get_darkness_window_datetimes(
        observatory=context
    )
    darkness = get_darkness_info(observatory=context, window=dark_window)
    _sunset, dark_start, dark_end = dark_window
    if dark_start is None or dark_end is None:
        return {"recommended_target": None, "best_theoretical_target": None,
                "alternatives": [], "schedule_candidates": [], "weather": weather,
                "moon": moon, "darkness": darkness, "decision": get_weather_decision(weather),
                "notes": ["No bounded astronomical-darkness interval is available for this date and location; no targets were allocated."]}
    from app.services.cloud_forecast_service import summarize_dark_window
    weather["cloud_dark_window"] = summarize_dark_window(weather, dark_start, dark_end)
    from app.services.forecast_agreement_service import summarize_agreement
    weather["forecast_agreement"] = summarize_agreement(weather, context, dark_start, dark_end)

    plans = []
    notes = []

    local_history_names = set(get_distinct_targets(db)) if use_capture_history else set()
    discovery_progress = capture_progress or {}
    if use_capture_history:
        discovery_progress = {name: {"seconds": get_exposure_advice(db=db, object_name=name)["current_integration_seconds"]}
                              for name in local_history_names}
    planning_targets = (
        sorted(local_history_names | set(TARGETS))
        if target_names is None and use_capture_history
        else sorted(
            {
                name.strip().upper()
                for name in (TARGETS if target_names is None else target_names)
                if name
            }
        )
    )

    if target_names is None:
        completed = [name for name in discovery_progress
                     if history_advice(name, discovery_progress)["remaining_seconds"] == 0]
        discovered = shortlist(context, dark_start, dark_end,
            get_rig_profile(context.rig_profile_key or ""), completed)
        # Existing curated IDs and history retain their policy; discovery adds
        # finite, time-stratified candidates without an external refresh request.
        planning_targets = sorted(set(planning_targets) | set(discovered))
        notes.append(f"Offline OpenNGC discovery adds {len(discovered)} candidates across the whole night. Conservative brightness, angular-resolution and known-data filters apply; the searchable catalog is larger. A remaining gap can require reviewing additional catalog objects rather than lowering the altitude floor.")

    # Keep a history's original ID when discovery resolves to the same object.
    history_names = set(capture_progress or {}) | local_history_names
    grouped = {}
    grouped_history = {}
    for name in history_names:
        entry = get_entry(name)
        grouped_history.setdefault(entry["id"] if entry else name, []).append(name)
    for name in sorted(set(planning_targets) | (history_names if target_names is None else set())):
        entry = get_entry(name)
        identity = entry["id"] if entry else name
        if identity not in grouped or name in history_names:
            grouped[identity] = name
    planning_targets = list(grouped.values())

    prepare_fixed_target_transits(planning_targets, dark_start, context)
    midpoint = (dark_start.astimezone(timezone.utc) +
                (dark_end.astimezone(timezone.utc) - dark_start.astimezone(timezone.utc)) / 2).astimezone(dark_start.tzinfo)
    prepare_fixed_target_altitudes(planning_targets,
        [*generate_sample_times(dark_start, dark_end), midpoint], context)
    prepare_fixed_target_details(planning_targets,
        coarse_times=generate_sample_times(dark_start, dark_end),
        midpoint=midpoint, minimum_altitude=MINIMUM_ALTITUDE_DEGREES,
        observatory=context)

    for object_name in planning_targets:
        rig = get_rig_profile(context.rig_profile_key or "")
        size = get_target_angular_size(object_name)
        mosaic_required = bool(rig is not None and size is not None and rig.assess_target_fit(*size).fits is False)
        try:
            plans.append(
                build_target_plan(
                    db=db,
                    object_name=object_name,
                    dark_start=dark_start,
                    dark_end=dark_end,
                    observatory=context,
                    use_capture_history=use_capture_history,
                    capture_progress=capture_progress,
                    history_aliases=grouped_history.get((get_entry(object_name) or {}).get("id", object_name), []),
                )
            )
            plans[-1]["mosaic_required"] = mosaic_required
            plans[-1]["mosaic_note"] = MOSAIC_NOTE if mosaic_required else None
            if mosaic_required:
                notes.append(f"{object_name}: {MOSAIC_NOTE}")
        except ValueError:
            continue

    if context.obstruction_profile is not None:
        notes.append(
            f"User-supplied local obstructions applied in addition to the {MINIMUM_ALTITUDE_DEGREES:g}° imaging "
            "floor. Only the longest contiguous sampled clear window per target is used; "
            "target-center clearance does not guarantee an unobstructed image frame."
        )
        notes.extend(plan["selection_reason"] for plan in plans if not plan["observable"])

    plans.sort(
        key=lambda plan: plan["planner_score"],
        reverse=True,
    )

    observable_plans = [
        plan
        for plan in plans
        if plan["observable"]
    ]

    best_theoretical_target = (
        observable_plans[0]
        if observable_plans
        else None
    )
    alternatives = observable_plans[1:6]

    _apply_planned_heat_safeguard(
        weather,
        best_theoretical_target.get("recommended_start")
        if best_theoretical_target
        else None,
    )

    for plan in plans:
        if plan.get("mosaic_required"):
            plan["advisor"] = mosaic_advice(plan["advisor"])
            continue
        plan["advisor"] = apply_tonight_settings(
            advisor=plan["advisor"],
            weather=weather,
            moon=moon,
            moon_warning=plan.get("moon_warning"),
            moon_separation_degrees=plan.get(
                "moon_separation_degrees"
            ),
            bortle_class=context.bortle_class,
            equatorial_mode_enabled=equatorial_mode_enabled,
            rig_profile_key=context.rig_profile_key,
        )

    decision = get_weather_decision(weather)
    recommended_target = None
    equipment_label = _context_equipment_label(context)

    if decision == "Do Not Image":
        notes.append(
            "No target was scheduled because the weather rating is unsuitable."
        )

        temperature_f = weather.get("planned_temperature_f")
        if temperature_f is not None and temperature_f >= HEAT_STOP_F:
            notes.append(
                f"Forecast temperature near the planned start is "
                f"{temperature_f:g}°F, at or above Polaris's conservative "
                f"heat limit of {HEAT_STOP_F}°F. Allow the {equipment_label} to cool before "
                "imaging."
            )

        if best_theoretical_target is not None:
            notes.append(
                "If conditions improve, the best target during "
                "astronomical darkness is "
                f"{best_theoretical_target['advisor']['object']}."
            )

    elif decision == "Use Caution":
        notes.append(
            "Use caution: live weather could not be refreshed; verify current conditions before starting."
            if weather.get("cache_status") == "stale" or "cached weather" in weather.get("status", "").lower() else
            f"Use caution: the imaging-start weather rating is "
            f"{weather.get('observing_rating')}/5. Verify live conditions "
            "before opening the observatory."
        )

        cloud_cover = weather.get(
            "planned_cloud_cover_percent",
            weather.get("cloud_cover_percent"),
        )
        if cloud_cover is not None and cloud_cover >= 25:
            if cloud_cover >= 75:
                cloud_deduction = 3
            elif cloud_cover >= 50:
                cloud_deduction = 2
            else:
                cloud_deduction = 1
            notes.append(
                f"Cloud cover is {cloud_cover}%, which reduced the weather "
                f"rating by {cloud_deduction} "
                f"point{'s' if cloud_deduction != 1 else ''}."
            )

        humidity = weather.get(
            "planned_humidity_percent",
            weather.get("humidity_percent"),
        )
        if humidity is not None and humidity >= 80:
            notes.append(
                f"Humidity near the planned start is {humidity}%, which may "
                "increase dew risk and reduced the weather rating."
            )

        planned_wind = weather.get(
            "planned_wind_speed_mph",
            weather.get("wind_speed_mph"),
        )
        if planned_wind is not None and planned_wind >= 15:
            notes.append(
                f"Wind near the planned start is {planned_wind:g} mph, which "
                "may disturb tracking and reduced the weather rating."
            )

        temperature_f = weather.get("planned_temperature_f")
        if (
            temperature_f is not None
            and HEAT_CAUTION_F <= temperature_f < HEAT_STOP_F
        ):
            notes.append(
                f"Heat: Forecast temperature near the planned start is "
                f"{temperature_f:g}°F. This is a hot operating condition for "
                f"the {equipment_label} and may add thermal noise to the image."
            )
            notes.append(
                "Heat guidance: Avoid charging; keep it out of stored heat; "
                "use temperature-matched dark frames when prompted; monitor it "
                "throughout the session."
            )

        if best_theoretical_target is not None:
            recommended_target = best_theoretical_target
        else:
            notes.append(
                "No cataloged target has at least "
                f"{MINIMUM_USABLE_DARK_MINUTES} minutes {visibility_requirement} "
                "during astronomical darkness."
            )

    elif best_theoretical_target is not None:
        recommended_target = best_theoretical_target

    else:
        notes.append(
            "No cataloged target has at least "
            f"{MINIMUM_USABLE_DARK_MINUTES} minutes {visibility_requirement} "
            "during astronomical darkness."
        )

    unknown_position_targets = [
        plan["advisor"]["object"]
        for plan in plans
        if plan["maximum_dark_altitude"] is None
    ]

    if unknown_position_targets:
        notes.append(
            "Targets excluded because Polaris has no reliable position "
            "for tonight: "
            + ", ".join(unknown_position_targets)
            + "."
        )

    cloud_cover = weather.get("cloud_cover_percent")

    if (
        decision != "Use Caution"
        and cloud_cover is not None
        and cloud_cover > 50
    ):
        notes.append(
            "Cloud cover may significantly reduce image quality."
        )

    if context.obstruction_profile is None:
        notes.append("Local horizon obstructions are not checked; verify trees, buildings and overhead clearance.")
    logging.getLogger(__name__).info(
        "planning_timing weather_ms=%.1f computation_ms=%.1f candidates=%d",
        weather_seconds * 1000, (perf_counter() - started - weather_seconds) * 1000, len(plans),
    )
    return {
        "recommended_target": recommended_target,
        "best_theoretical_target": best_theoretical_target,
        "alternatives": alternatives,
        # The UI shortlist is not the full-night scheduling pool.
        "schedule_candidates": observable_plans,
        "weather": weather,
        "moon": moon,
        "darkness": darkness,
        "decision": decision,
        "notes": notes,
    }

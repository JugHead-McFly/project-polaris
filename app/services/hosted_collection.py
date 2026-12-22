"""Read-only views of the signed-in observer's progress and the deep-sky catalogue."""
import re

from app.data.rig_profiles import get_rig_profile
from app.data.targets import get_target_angular_size, get_target_common_name
from app.services.capture_history_service import (
    filter_progress_for_target, history_advice, history_records_for_target, progress_map, synced_history_for_target,
)
from app.services.deep_sky_catalog import catalog, get_entry, identifier
from app.services.target_art_library_service import resolve_target_artwork


def collection(summary, view, query="", group="all", offset=0, rig_key=""):
    progress = progress_map(summary)
    legacy = summary["legacy"]["targets"]
    stacks = {row["object"]: row for row in legacy if row.get("stack_count")}
    rig = get_rig_profile(rig_key) if rig_key else None
    key = identifier(query)
    exact = get_entry(query) if key else None
    owned = {}
    for name in [*progress, *(row["object"] for row in legacy)]:
        entry = get_entry(name)
        owned[entry["id"] if entry else name] = entry
    source = owned if view == "portfolio" else catalog()[0]
    matches = []
    for name, entry in source.items():
        aliases = entry["aliases"] if entry else []
        kind = entry["object_type"] if entry else ""
        if group == "messier" and not any(re.fullmatch(r"M\d+", a) for a in [name, *aliases]):
            continue
        if group == "galaxy" and not kind.startswith("Galaxy"):
            continue
        if group == "cluster" and "cluster" not in kind.lower():
            continue
        if group == "nebula" and "nebula" not in kind.lower() and kind != "Supernova remnant":
            continue
        if group == "other" and entry:
            continue
        if group == "mine" and name not in owned:
            continue
        if key and not any(key in identifier(a) for a in [name, *aliases, get_target_common_name(name) or ""]):
            continue
        matches.append(name)
    def display_order(name):
        entry = source[name] or {}
        messier = next((int(a[1:]) for a in [name, *entry.get("aliases", [])]
                        if re.fullmatch(r"M\d+", a)), 999)
        return name != (exact["id"] if exact else key), messier, name

    matches.sort(key=display_order)
    items = []
    for name in matches[offset:offset + 24]:
        entry = source[name] or {}
        common = get_target_common_name(name)
        history = synced_history_for_target(name, progress, legacy)
        included = [r for _, r in history_records_for_target(name, stacks)]
        advice = history_advice(name, progress)
        size = get_target_angular_size(name)
        fit = rig.assess_target_fit(*size).fits if rig and size else None
        items.append({
            "object": name, "common_name": common, "object_type": entry.get("object_type"),
            "artwork": resolve_target_artwork(name, common_name=common, target_type=entry.get("object_type")),
            "constellation": entry.get("constellation"), "ra": entry.get("ra"), "dec": entry.get("dec"),
            "extent": round(max(size) * 60, 2) if size else None, "fit": fit, "magnitude": entry.get("v_magnitude"),
            "aliases": [a for a in entry.get("aliases", []) if a not in (name, common)],
            "stack_count": sum(r["stack_count"] for r in included),
            "stack_seconds": sum(r["stack_seconds"] for r in included),
            **history, "goal_hours": advice["goal_hours"],
            "filters": filter_progress_for_target(name, progress),
        })
    return {"items": items, "total": len(matches), "offset": offset,
            "stacks": summary.get("stack_count", 0),
            "sessions": summary["session_count"], "seconds": sum(r["seconds"] for r in progress.values())}

"""Account history for the hosted DWARF importer. Never expose file paths or proof IDs."""
from datetime import timedelta, timezone
import re
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.data.targets import get_target_common_name
from app.models import LegacyCapture
from app.models.capture_history import HostedCaptureSession
from app.services.deep_sky_catalog import get_entry
from app.services.legacy_capture_service import reviewed_stacks
from app.services.target_art_library_service import resolve_target_artwork

# Same clock as scripts/sync_nas_capture_history.py, independent of viewing device.
SITE_ZONE = ZoneInfo("America/Phoenix")


def session_history(db, user_id):
    raw = db.scalars(select(HostedCaptureSession).where(
        HostedCaptureSession.user_id == user_id).order_by(HostedCaptureSession.source_key)).all()
    legacy = db.scalars(select(LegacyCapture).where(
        LegacyCapture.user_id == user_id).order_by(LegacyCapture.target, LegacyCapture.source_key)).all()
    targets = {}
    items = []

    def add(target, start, seconds, **fields):
        entry = get_entry(target) or {}
        name = entry.get("id", target)
        if name not in targets:
            common = get_target_common_name(name)
            targets[name] = dict(object=name, common_name=common, aliases=entry.get("aliases", []),
                artwork=resolve_target_artwork(name, common_name=common, target_type=entry.get("object_type")))
        items.append(dict(object=name, start=start.isoformat(), seconds=seconds,
                          night=(start - timedelta(hours=12)).date().isoformat(), **fields))

    for row in raw:
        stamp = row.captured_at
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        start = stamp.astimezone(SITE_ZONE).replace(tzinfo=None)
        settings = re.fullmatch(
            r"DWARF_RAW_(TELE|WIDE)_.+_EXP_([0-9]+(?:[.][0-9]+)?)_GAIN_([0-9]+)_[0-9-]+",
            row.session_name)
        add(row.target, start, row.integration_seconds, kind="raw", frames=row.frame_count,
            filter=row.filter_name, camera=settings[1] if settings else None,
            exposure=settings[2] if settings else None, gain=settings[3] if settings else None)
    for row, start, seconds in reviewed_stacks(legacy, raw):
        add(row.target, start, seconds, kind="stack")
    items.sort(key=lambda item: item["start"], reverse=True)
    return {"items": items, "targets": targets}

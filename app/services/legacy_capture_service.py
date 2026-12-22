"""Import reviewed legacy metadata without awarding verified integration time.

No web upload endpoint is provided. The caller owns the transaction and must
provide the authenticated tenant context. No filesystem paths or notes are sent.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from uuid import UUID
from sqlalchemy import select
from app.database.database import TENANT_SESSION_KEY
from app.models import Profile, LegacyCapture
from app.schemas.capture_history import normalize_target


def import_legacy_records(db, user_id, records):
    user_id = UUID(str(user_id))
    if str(db.info.get(TENANT_SESSION_KEY)) != str(user_id):
        raise ValueError("Legacy import requires matching tenant context")
    # Serialize concurrent imports for this owner, including first insert.
    if db.scalar(select(Profile).where(Profile.user_id == user_id).with_for_update()) is None:
        raise ValueError("Owner does not exist")
    existing = {r.source_key: r for r in db.scalars(select(LegacyCapture).where(LegacyCapture.user_id == user_id))}
    pending = []
    seen = set()
    for record in records:
        key = record["source_key"]
        if not re.fullmatch(r"[a-f0-9]{64}", key) or key in seen:
            raise ValueError("Invalid or duplicate legacy source identity")
        seen.add(key)
        if record.get("basis") != "legacy_stack_metadata":
            raise ValueError("Expected legacy stack evidence")
        target = normalize_target(record["target"])
        stamp = record.get("original_observation_time")
        seconds = record.get("reported_integration_seconds")
        flags = record.get("flags", [])
        if not target or len(target) > 100 or (stamp is not None and (not isinstance(stamp, str) or len(stamp) > 80)):
            raise ValueError("Invalid legacy target or date")
        if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (float, int)) or not math.isfinite(seconds) or seconds <= 0):
            raise ValueError("Invalid reported integration")
        if not isinstance(flags, list) or any(not isinstance(f, str) or len(f) > 100 for f in flags):
            raise ValueError("Invalid review flags")
        values = dict(target=target, original_observation_time=stamp,
                      reported_integration_seconds=seconds, review_flags=sorted(set(flags)))
        evidence = hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()
        prior = existing.get(key)
        if prior is not None:
            if prior.evidence_hash != evidence:
                raise ValueError("Legacy record conflicts with existing evidence; review required")
            continue
        pending.append(LegacyCapture(user_id=user_id, source_key=key, evidence_hash=evidence, **values))
    # Validate the complete batch before adding anything; caller commits/rolls back.
    db.add_all(pending)
    db.flush()
    return {"records_added": len(pending), "records_unchanged": len(records) - len(pending), "verified_hours_added": 0}


def _identity(name):
    from app.services.deep_sky_catalog import get_entry
    entry = get_entry(normalize_target(name))
    return entry["id"] if entry else normalize_target(name)


def _proof(row):
    # Only an offline NAS review can attach an object. Ordinary imports only
    # accept strings and preserve the hash of the original legacy metadata.
    proofs = [f for f in row.review_flags if isinstance(f, dict) and "fits_v1" in f]
    if len(proofs) != 1:
        return None
    proof = proofs[0]
    digest, seconds = proof["fits_v1"], proof.get("seconds")
    if (not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
            or type(seconds) not in (int, float) or not row.reported_integration_seconds
            or not 0 < seconds <= min(row.reported_integration_seconds, 604800)
            or proof.get("end") != row.original_observation_time):
        return None
    try:
        start = datetime.fromisoformat(proof["start"])
        end = datetime.fromisoformat(proof["end"])
        if start.tzinfo or end.tzinfo or start >= end:
            return None
        return digest, start, max(end, start + timedelta(seconds=seconds)), seconds
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def reviewed_stacks(rows, raw_rows):
    windows = {}
    for raw in raw_rows:
        start = raw.captured_at
        if start.tzinfo:
            start = start.astimezone(timezone.utc).replace(tzinfo=None)
        # Legacy clocks have no zone. Reserve adjacent dates for raw data
        # even when the two devices disagree about local time.
        margin = timedelta(hours=36)
        windows.setdefault(_identity(raw.target), []).append(
            (start - margin, start + timedelta(seconds=raw.integration_seconds) + margin))
    # Quarantine conflicting references to the same file regardless of sort
    # order. Identical references can contribute only once per account.
    files = {}
    for row in rows:
        proof = _proof(row)
        if proof:
            digest, start, end, seconds = proof
            key = (_identity(row.target), start, end, seconds)
            files.setdefault(digest, {})[key] = row
    for references in files.values():
        if len(references) != 1:
            continue
        (identity, start, end, seconds), row = next(iter(references.items()))
        spans = windows.setdefault(identity, [])
        if any(start < b and end > a for a, b in spans):
            continue
        spans.append((start, end))
        yield row, start, seconds


def legacy_summary(db, user_id, raw_rows=None):
    rows = db.scalars(select(LegacyCapture).where(LegacyCapture.user_id == user_id).order_by(LegacyCapture.target, LegacyCapture.source_key)).all()
    targets = {}
    for row in rows:
        item = targets.setdefault(row.target, {"object": row.target, "record_count": 0})
        item["record_count"] += 1
    if raw_rows is not None:
        for row, _, seconds in reviewed_stacks(rows, raw_rows):
            item = targets[row.target]
            item["stack_seconds"] = item.get("stack_seconds", 0) + seconds
            item["stack_count"] = item.get("stack_count", 0) + 1
    return {"record_count": len(rows), "basis": "Only matched, non-overlapping FITS stacks count toward goals.",
            "targets": list(targets.values())}

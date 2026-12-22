"""Fixture-only history presentation: no raw files or application database."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from app.database.database import Base, get_db
from app.models import LegacyCapture, Profile
from app.models.capture_history import HostedCaptureSession, LibrarySyncCredential
from app.schemas.capture_history import CaptureManifest
from app.services.capture_history_service import (
    import_manifest, library_summary, progress_map, synced_history_for_target,
)
from import_plan_fixture import ALICE, BOB, manifest, workflow


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def add_owner(db):
    owner = uuid4()
    db.add(Profile(user_id=owner))
    db.commit()
    return owner


@pytest.mark.parametrize("target, alias", [("M39", "NGC7092"), ("M37", "NGC2099")])
def test_total_verified_integration_reconciles_aliases_without_queries(db, target, alias):
    alice, bob = add_owner(db), add_owner(db)
    first = manifest(2, "first", target)
    first["sessions"][0]["captured_at"] = "2026-10-01T01:58:21.523000Z"
    second = manifest(.25, "second", alias)
    second["sessions"][0]["captured_at"] = "2026-10-31T23:59:00Z"
    batch = CaptureManifest.model_validate({"sessions": first["sessions"] + second["sessions"]})
    assert import_manifest(db, alice, batch)["sessions_changed"] == 2
    assert import_manifest(db, alice, batch)["sessions_changed"] == 0
    # Same source key in a different account is independent evidence.
    import_manifest(db, bob, CaptureManifest.model_validate(manifest(10, "first", target)))
    # A longer designation must never match by substring.
    import_manifest(db, alice, CaptureManifest.model_validate(manifest(10, "unrelated", target + "0")))
    db.add(LibrarySyncCredential(user_id=alice, token_hash="a" * 64,
        expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        last_synced_at=datetime(2026, 11, 2, tzinfo=timezone.utc)))
    db.commit()

    statements = []
    def record_statement(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)
    event.listen(db.bind, "before_cursor_execute", record_statement)
    try:
        summary = library_summary(db, alice)
        count = len(statements)
        for name in (target, alias):
            history = synced_history_for_target(name, progress_map(summary), summary["legacy"]["targets"])
            assert history == {"session_count": 2, "total_integration_seconds": 8100, "legacy_record_count": 0}
        assert len(statements) == count  # Presentation adds no database calls.
        assert count == 3  # One owned session read, credential read and legacy read.
        assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    finally:
        event.remove(db.bind, "before_cursor_execute", record_statement)
    assert not db.dirty and not db.new and not db.deleted
    rows = db.scalars(select(HostedCaptureSession).where(HostedCaptureSession.user_id == alice)).all()
    assert {row.target for row in rows} == {target, alias, target + "0"}
    assert {row.source_key for row in rows} == {row["source_key"] for row in batch.model_dump()["sessions"]} | {
        manifest(10, "unrelated", target + "0")["sessions"][0]["source_key"]}
    assert synced_history_for_target(target, progress_map(library_summary(db, bob)))["total_integration_seconds"] == 36000


def test_single_verified_session_returns_total_without_date_or_frame_plumbing(db):
    user = add_owner(db)
    data = CaptureManifest.model_validate(manifest(.5, target="M39"))
    import_manifest(db, user, data)
    summary = library_summary(db, user)
    history = synced_history_for_target("NGC7092", progress_map(summary))
    assert history == {"session_count": 1, "total_integration_seconds": 1800, "legacy_record_count": 0}
    assert "latest_session_at" not in summary["targets"][0]
    # Existing frame-based library/filter displays retain their original data.
    assert summary["targets"][0]["frames"] == 60
    assert summary["targets"][0]["filter_progress"][0]["captured_frames"] == 60


def test_legacy_only_never_credits_unverified_duration(db):
    alice, bob = add_owner(db), add_owner(db)
    for index, stamp in enumerate(("malformed", "2025-01-14 20:00:00", None)):
        db.add(LegacyCapture(user_id=alice, source_key=str(index) * 64, target="NGC7092",
            original_observation_time=stamp, reported_integration_seconds=999999,
            evidence_hash="a" * 64, review_flags=["timezone_unverified"]))
    db.commit()
    summary = library_summary(db, alice)
    history = synced_history_for_target("M39", progress_map(summary), summary["legacy"]["targets"])
    assert history == {"session_count": 0, "total_integration_seconds": None, "legacy_record_count": 3}
    other = library_summary(db, bob)
    assert synced_history_for_target("M39", progress_map(other), other["legacy"]["targets"])["legacy_record_count"] == 0
    # Overlapping older stacks never add verified time.
    import_manifest(db, alice, CaptureManifest.model_validate(manifest(1, target="M39")))
    summary = library_summary(db, alice)
    history = synced_history_for_target("M39", progress_map(summary), summary["legacy"]["targets"])
    assert history["total_integration_seconds"] == 3600
    assert history["legacy_record_count"] == 3


def test_unknown_values_do_not_become_zero_or_partial_totals():
    assert synced_history_for_target("M39", None) is None
    empty = synced_history_for_target("M39", {})
    assert empty["session_count"] == 0 and empty["total_integration_seconds"] is None
    history = synced_history_for_target("M39", {
        "M39": {"sessions": 1, "seconds": None, "frames": 30, "latest_session_at": None},
        "NGC7092": {"sessions": 1, "seconds": 900, "frames": 30, "latest_session_at": "2026-10-31T00:00:00+00:00"},
    })
    assert history["total_integration_seconds"] is None
    assert "frame_count" not in history and "latest_session_at" not in history
    assert synced_history_for_target("M39", {"M39": {"sessions": 1, "seconds": 0, "frames": 0}})["total_integration_seconds"] == 0


def test_hosted_api_serializes_history_and_plans_never_count_as_captures():
    with workflow() as flow, TestClient(flow.app) as client:
        empty = flow.plan(client)
        assert empty["schedule"]["blocks"]  # Planned exposure is not recorded exposure.
        assert empty["recommended_target"]["synced_capture_history"] == {
            "session_count": 0, "total_integration_seconds": None, "legacy_record_count": 0}
        data = manifest(.5)
        assert flow.sync(client, data).status_code == 200
        assert flow.sync(client, data).json()["sessions_changed"] == 0
        payload = flow.plan(client)
        target = payload["recommended_target"]
        assert target["object"] == "M27"
        assert target["synced_capture_history"] == {"session_count": 1,
            "total_integration_seconds": 1800, "legacy_record_count": 0}
        assert target["latest_capture"] is None  # Local-capture semantics remain separate.
        assert payload["backup_target"]["synced_capture_history"]["session_count"] == 0
        older = manifest(.25, "older-session", "NGC6853")
        older["sessions"][0]["captured_at"] = "2025-01-13T20:00:00Z"
        assert flow.sync(client, older).status_code == 200
        combined = flow.plan(client)["recommended_target"]["synced_capture_history"]
        assert combined == {"session_count": 2, "total_integration_seconds": 2700, "legacy_record_count": 0}
        assert flow.plan(client, BOB)["recommended_target"]["synced_capture_history"]["session_count"] == 0
        provider = flow.app.dependency_overrides[get_db]()
        db = next(provider)
        try:
            db.add(LegacyCapture(user_id=ALICE, source_key="f" * 64, target="M57",
                original_observation_time="malformed", reported_integration_seconds=999999,
                evidence_hash="a" * 64, review_flags=[]))
            db.commit()
        finally:
            provider.close()
        assert flow.plan(client)["backup_target"]["synced_capture_history"]["legacy_record_count"] == 1


def reviewed(owner, key="a", digest="b", target="M27", start="2025-01-01T18:00:00"):
    end = "2025-01-01T23:00:00"
    return LegacyCapture(user_id=owner, source_key=key * 64, target=target,
        original_observation_time=end, reported_integration_seconds=7300,
        evidence_hash="a" * 64, review_flags=["timezone_unconfirmed",
            {"fits_v1": digest * 64, "seconds": 7200, "start": start, "end": end}])


def test_reviewed_fits_counts_once_and_later_raw_takes_priority(db):
    alice, bob = add_owner(db), add_owner(db)
    db.add_all([reviewed(alice), reviewed(alice, "b", "c", "NGC6853"),
                reviewed(alice, "c", "b"), reviewed(alice, "d", "d", "M57", "bad"),
                reviewed(alice, "e", "e", "M57"), reviewed(alice, "f", "e", "M31")])
    db.commit()
    summary = library_summary(db, alice)
    assert summary["session_count"] == summary["stack_count"] == 1
    assert summary["targets"][0]["seconds"] == 7200
    assert summary["targets"][0]["frames"] == 0
    assert library_summary(db, bob)["session_count"] == 0
    raw = manifest(1, target="NGC6853")
    raw["sessions"][0]["captured_at"] = "2025-01-02T03:00:00Z"
    import_manifest(db, alice, CaptureManifest.model_validate(raw))
    assert library_summary(db, alice)["stack_count"] == 0


def test_timeline_uses_observing_night_and_only_credited_stacks(db):
    from app.services.hosted_history import session_history
    alice = add_owner(db)
    db.add_all([reviewed(alice), reviewed(alice, "c"), reviewed(alice, "d", "d", start="invalid")])
    db.commit()
    data = manifest(1)
    data["sessions"][0].update(captured_at="2025-02-02T08:30:00Z",
        session_name="DWARF_RAW_TELE_M27_EXP_30_GAIN_60_2025-02-02-01-30-00-000")
    import_manifest(db, alice, CaptureManifest.model_validate(data))
    raw, stack = session_history(db, alice)["items"]
    assert raw["night"] == "2025-02-01" and raw["start"] == "2025-02-02T01:30:00"
    assert raw["gain"] == "60" and raw["exposure"] == "30"
    assert stack["kind"] == "stack" and "frames" not in stack
    assert stack["seconds"] + raw["seconds"] == library_summary(db, alice)["targets"][0]["seconds"]


def test_quality_uses_only_reviewed_fits_measurements(db):
    from app.services.hosted_history import session_history
    alice, bob = add_owner(db), add_owner(db)
    row = reviewed(alice)
    metrics = dict(star_sample_count=50, median_fwhm=1.8, median_roundness=.08,
                   median_star_snr=51, background_gradient=.04, clipped_pixel_fraction=0)
    row.review_flags[1]["dwarf_mini_v2"] = metrics
    planet = reviewed(alice, "c", "d", "Jupiter")
    planet.review_flags[1]["dwarf_mini_v2"] = metrics
    db.add_all([row, planet, reviewed(alice, "e", "f", "M31")])
    db.commit()
    data = session_history(db, alice, quality=True)
    by_target = {i["object"]: i["quality"] for i in data["items"]}
    assert by_target["M27"]["quality_score"] == 100
    assert by_target["Jupiter"]["quality_score"] is None
    assert by_target["M31"] is None
    assert "fits_v1" not in str(data)
    assert session_history(db, bob, quality=True)["items"] == []
    assert all("quality" not in i for i in session_history(db, alice)["items"])
    assert sum(r["seconds"] for r in library_summary(db, alice)["targets"]) == 21600


def test_combined_time_drives_both_tabs_and_next_plan():
    from app.services.hosted_collection import collection
    with workflow() as flow, TestClient(flow.app) as client:
        assert flow.sync(client, manifest(3)).status_code == 200
        assert flow.plan(client)["recommended_target"]["object"] == "M27"
        provider = flow.app.dependency_overrides[get_db]()
        db = next(provider)
        try:
            db.add(reviewed(ALICE))
            db.commit()
            for view in ("portfolio", "catalogue"):
                row = collection(library_summary(db, ALICE), view, query="M27")["items"][0]
                assert row["total_integration_seconds"] == row["goal_hours"] * 3600 == 18000
                assert row["stack_seconds"] == 7200
                assert row["session_count"] == 2
        finally:
            provider.close()
        assert flow.sync(client, manifest(3)).json()["sessions_changed"] == 0
        after = flow.plan(client)
        assert after["recommended_target"]["object"] == "M57"
        assert after["backup_target"]["total_integration_hours"] == 5
        assert all(b["object"] != "M27" for b in after["schedule"]["blocks"])

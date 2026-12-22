import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.capture_history import router
from app.database.database import Base, get_db
from app.models import Profile
from app.models.capture_history import LibrarySyncCredential
from app.schemas.capture_history import CaptureManifest
from app.services.capture_history_service import import_manifest, library_summary, progress_map, history_advice
from scripts.sync_nas_capture_history import build_manifest
from app.services.planner_service import build_target_plan


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def manifest(seconds=33000, digest="a"):
    return CaptureManifest.model_validate({"sessions": [{"source_key": "1"*64, "target": "NGC 7000",
        "session_name": "raw session", "captured_at": "2026-09-30T03:00:00Z", "filter_name": "Duo-Band",
        "frame_count": 1100, "integration_seconds": seconds, "evidence_hash": digest*64}]})


def owner(db):
    user = uuid4()
    db.add(Profile(user_id=user))
    db.commit()
    return user


def test_filter_progress_is_unassessed_preserves_shared_goal_and_owner(db):
    alice,bob=owner(db),owner(db)
    data=manifest(3600)
    second=data.sessions[0].model_copy(update={'source_key':'2'*64,'filter_name':'Astro','integration_seconds':1800,'frame_count':60,'evidence_hash':'b'*64})
    data.sessions.append(second)
    import_manifest(db,alice,data)
    summary=library_summary(db,alice)
    target=summary['targets'][0]
    assert target['seconds']==5400
    assert target['filters']=={'Astro':1800,'Duo-Band':3600}
    assert sum(row['captured_seconds'] for row in target['filter_progress'])==5400
    for row in target['filter_progress']:
        assert row['quality_state']=='unassessed'
        assert row['accepted_seconds'] is None and row['rejected_frames'] is None
        assert row['goal_seconds'] is None
        assert row['unassessed_seconds']==row['captured_seconds']
    from app.services.capture_history_service import filter_progress_for_target
    assert filter_progress_for_target('NGC7000',progress_map(summary))==target['filter_progress']
    assert library_summary(db,bob)['targets']==[]
    assert history_advice('C 20',progress_map(summary))['current_integration_seconds']==5400


def test_idempotent_owned_history_updates_without_adding_twice(db):
    alice, bob = owner(db), owner(db)
    assert import_manifest(db, alice, manifest())["sessions_changed"] == 1
    assert import_manifest(db, alice, manifest())["sessions_changed"] == 0
    assert library_summary(db, bob)["session_count"] == 0
    assert library_summary(db, alice)["targets"][0]["object"] == "C 20"
    import_manifest(db, alice, manifest(36000, "b"))
    assert library_summary(db, alice)["targets"][0]["seconds"] == 36000
    import_manifest(db, bob, manifest(100, "c"))
    assert library_summary(db, alice)["targets"][0]["seconds"] == 36000
    with pytest.raises(ValueError):
        import_manifest(db, alice, manifest(9999, "b"))


def test_filter_display_normalizes_labels_without_changing_evidence_or_credit(db):
    from app.models.capture_history import HostedCaptureSession
    from app.services.capture_history_service import filter_progress_for_target
    from sqlalchemy import select
    user = owner(db)
    labels = ['Duo-Band', 'duo-band', ' Duo-Band ', 'Dual-Band',
              'Duo-Band (Mini)', 'Dual-Band (DWARF3)', ' Acme   H-alpha ', 'acme h-alpha']
    data = manifest(100)
    original = data.sessions[0]
    data.sessions = [original.model_copy(update={
        'source_key': str(i)*64, 'evidence_hash': str(i)*64,
        'target': 'M31' if i % 2 else 'NGC224', 'filter_name': label,
        'frame_count': 10,
    }) for i, label in enumerate(labels, 1)]
    assert import_manifest(db, user, data)['sessions_changed'] == len(labels)
    assert import_manifest(db, user, data)['sessions_changed'] == 0
    progress = progress_map(library_summary(db, user))
    rows = filter_progress_for_target('M31', progress)
    by_name = {row['filter'].casefold(): row for row in rows}
    assert len(rows) == 5
    assert by_name['duo-band']['captured_seconds'] == 300
    assert by_name['duo-band']['captured_frames'] == 30
    assert by_name['acme h-alpha']['captured_seconds'] == 200
    assert sum(row['captured_seconds'] for row in rows) == 800
    assert sum(row['captured_frames'] for row in rows) == 80
    assert history_advice('M31', progress)['current_integration_seconds'] == 800
    assert {row.filter_name for row in db.scalars(select(HostedCaptureSession)).all()} == set(labels)
    assert set().union(*(set(row['filters']) for row in progress.values())) == set(labels)
    assert all(row['accepted_seconds'] is None and row['goal_seconds'] is None for row in rows)


def test_duplicate_manifest_rejected(db):
    user = owner(db)
    data = manifest()
    data.sessions.append(data.sessions[0])
    with pytest.raises(ValueError):
        import_manifest(db, user, data)
    assert library_summary(db, user)["session_count"] == 0


def test_completed_c20_advice_uses_recorded_hours_without_quality_claim(db):
    user = owner(db)
    import_manifest(db, user, manifest())
    advice = history_advice("C 20", progress_map(library_summary(db, user)))
    assert advice["remaining_seconds"] == 0
    assert advice["current_integration_seconds"] == 33000
    assert advice["goal_hours"] == 8
    assert advice["recommendation_source"] == "catalog_fallback"
    assert history_advice("C 20", {})["remaining_seconds"] == 28800


def test_sync_token_cannot_cross_accounts_or_be_reused_after_expiry(db):
    user, other = owner(db), owner(db)
    token = "private-test-token"
    credential = LibrarySyncCredential(user_id=user, token_hash=hashlib.sha256(token.encode()).hexdigest(),
                                       expires_at=datetime.now(timezone.utc)+timedelta(days=1))
    db.add(credential); db.commit()
    app = FastAPI(); app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    payload = manifest().model_dump(mode="json")
    headers = {"Authorization": "Bearer " + token}
    assert client.post(f"/capture-sync/{other}", json=payload, headers=headers).status_code == 401
    assert client.post(f"/capture-sync/{user}", json=payload).status_code == 401
    assert client.post(f"/capture-sync/{user}", json=payload, headers=headers).status_code == 200
    assert client.post(f"/capture-sync/{user}", json=payload, headers=headers).json()["sessions_changed"] == 0
    assert library_summary(db, other)["session_count"] == 0
    credential.expires_at=datetime.now(timezone.utc)-timedelta(seconds=1); db.commit()
    assert client.post(f"/capture-sync/{user}", json=payload, headers=headers).status_code == 401


def test_manifest_counts_only_original_successful_raw_exposures():
    session = "DWARF_RAW_TELE_C 20_EXP_30_GAIN_60_2026-09-30-18-58-21-523"
    frame = "C 20_30s60_Duo-Band_20260930-185932199_28C.fits"
    def proof(relative, digest):
        return {"Relative": relative, "Hash": digest*64}
    original = proof("Astronomy\\"+session+"\\"+frame, "a")
    result = build_manifest([original, original,
        proof("Astronomy\\"+session+"\\failed_"+frame, "b"),
        proof("Astronomy\\"+session+"\\stacked-16_"+frame, "c"),
        proof("Astronomy\\RESTACKED\\"+session+"\\"+frame, "d"),
        proof("Astronomy\\CALI_FRAME\\dark.fits", "e")])
    assert len(result["sessions"]) == 1
    assert result["sessions"][0]["frame_count"] == 1
    assert result["sessions"][0]["integration_seconds"] == 30
    assert result["sessions"][0]["captured_at"] == "2026-10-01T01:58:21.523000+00:00"


def test_recorded_goal_applies_completed_target_penalty():
    start = datetime(2026, 10, 6, 3, tzinfo=timezone.utc)
    end = start + timedelta(hours=5)
    visibility = {"known_position": True, "usable_dark_minutes": 300, "usable_dark_hours": 5,
                  "maximum_dark_altitude": 65, "average_dark_altitude": 50,
                  "recommended_start_datetime": start, "recommended_end_datetime": end, "target_geometry": None}
    with (patch("app.services.planner_service.get_dark_visibility", return_value=visibility),
          patch("app.services.planner_service.get_altitude_at", return_value=50),
          patch("app.services.planner_service.get_moon_separation_at", return_value=90),
          patch("app.services.planner_service.get_moon_warning_at", return_value=None),
          patch("app.services.planner_service.get_transit_time", return_value=None)):
        empty = build_target_plan(object(), "C 20", start, end, use_capture_history=False)
        complete = build_target_plan(object(), "C 20", start, end, use_capture_history=False,
                                     capture_progress={"C 20": {"seconds": 33000}})
    assert empty["planner_score"] - complete["planner_score"] == 75
    assert "reached" in complete["selection_reason"]


def test_observer_collection_aliases_filters_and_account_boundary(db):
    from types import SimpleNamespace
    from app.core.auth import get_current_user
    from app.database.database import get_tenant_db
    from app.services.hosted_collection import collection

    alice, bob = owner(db), owner(db)
    data = manifest(3600)
    first = data.sessions[0].model_copy(update={"target": "M31"})
    data.sessions = [first, first.model_copy(update={
        "source_key": "2"*64, "target": "NGC224", "evidence_hash": "b"*64,
    })]
    import_manifest(db, alice, data)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=alice)
    with TestClient(app) as client:
        url = "/capture-history/collection"
        portfolio = client.get(url, params={"view": "portfolio", "q": "Andromeda"}).json()
        quality = client.get("/capture-history/quality")
        assert "no-store" in quality.headers["cache-control"]
        assert len(quality.json()["items"]) == 2
        timeline = client.get("/capture-history/sessions")
        assert "no-store" in timeline.headers["cache-control"]
        captures = timeline.json()["items"]
        assert len(captures) == 2 and {r["object"] for r in captures} == {"M31"}
        assert sum(r["seconds"] for r in captures) == portfolio["seconds"]
        assert "source_key" not in timeline.text and "session_name" not in timeline.text
        assert "evidence_hash" not in timeline.text
        assert portfolio["total"] == 1
        item = portfolio["items"][0]
        assert item["object"] == "M31"
        assert item["total_integration_seconds"] == 7200
        assert item["filters"][0]["captured_seconds"] == 7200
        catalog = client.get(url, params={"view": "catalogue", "q": "NGC 224", "group": "messier"}).json()
        assert catalog["items"][0] == item
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=bob)
        assert client.get("/capture-history/quality").json() == {"items": [], "targets": {}}
        assert client.get("/capture-history/sessions").json() == {"items": [], "targets": {}}
        assert client.get(url + "?view=portfolio").json()["total"] == 0
        assert client.get(url + "?view=catalogue&group=mine").json()["total"] == 0
        assert client.get(url + "?view=catalogue&offset=-1").status_code == 422
        from app.data.rig_profiles import get_rig_profile
        from app.data.targets import get_target_angular_size
        params = {"view": "catalogue", "q": "NGC 7000", "rig": "dwarf-mini"}
        c20 = client.get(url, params=params).json()["items"][0]
        assert c20["object"] == "C 20"
        rig = get_rig_profile("dwarf-mini")
        assert c20["fit"] == rig.assess_target_fit(*get_target_angular_size("C 20")).fits

    summary = library_summary(db, bob)
    summary["legacy"]["targets"] = [{"object": "M31", "record_count": 2}]
    row = collection(summary, "portfolio")["items"][0]
    assert row["legacy_record_count"] == 2
    assert row["total_integration_seconds"] is None
    assert row["session_count"] == 0


def test_private_preview_sync_and_local_deduplication(db, tmp_path):
    import os
    from io import BytesIO
    from types import SimpleNamespace
    from PIL import Image
    from app.core.auth import get_current_user
    from app.database.database import get_tenant_db
    from scripts.sync_nas_capture_history import sync_finished

    alice, bob = owner(db), owner(db)
    token = "test-preview"
    db.add(LibrarySyncCredential(user_id=alice, token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc)+timedelta(days=1)))
    db.commit()
    import_manifest(db, alice, manifest())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=alice)
    client = TestClient(app)
    auth = {"Authorization": "Bearer " + token, "Content-Type": "image/jpeg"}
    url = f"/capture-sync/{alice}/finished/C20"
    assert client.post(url).status_code == 401
    assert client.post(url, headers=auth, content=b"bad").status_code == 422
    assert client.post(url, headers=auth, content=b"x"*1500001).status_code == 413
    assert client.post(url.replace(str(alice), str(bob)), headers=auth).status_code == 401
    file = tmp_path / "NGC7000.jpg"
    original = Image.new("RGB",(2000,1000), "red")
    exif = original.getexif()
    exif[270] = "sensitive"
    original.save(file, exif=exif)
    credential = {"user_id":str(alice),"token":token}
    def send(url, content, headers, **kwargs):
        assert b"sensitive" not in content
        assert kwargs["follow_redirects"] is False
        return client.post("/capture-sync/" + url.split("/capture-sync/")[1],content=content,headers=headers)
    with patch("scripts.sync_nas_capture_history.httpx.post",side_effect=send) as post:
        assert sync_finished(tmp_path,tmp_path,credential)["deferred"] == 1
        os.utime(file,(100,100))
        result = sync_finished(tmp_path,tmp_path,credential)
        assert result["uploaded"] == 1, result
        assert sync_finished(tmp_path,tmp_path,credential)["unchanged"] == 1
        assert post.call_count == 1
        Image.new("RGB",(100,60),"blue").save(file)
        os.utime(file,(200,200))
        result = sync_finished(tmp_path,tmp_path,credential)
        assert result["uploaded"] == 1, result
        (tmp_path/"NGC7000.png").write_bytes(file.read_bytes())
        assert sync_finished(tmp_path,tmp_path,credential)["issues"]
    index = "/capture-history/finished"
    names = client.get(index).json()
    assert len(names) == 1
    path = index + "/" + names[0]
    image = client.get(path)
    assert "no-store" in image.headers["cache-control"]
    assert Image.open(BytesIO(image.content)).size == (100,60)
    assert library_summary(db,alice)["session_count"] == 1
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(user_id=bob)
    assert client.get(index).json() == []
    assert client.get(path).status_code == 404

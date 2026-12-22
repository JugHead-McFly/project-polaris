import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from app.models.capture_history import FinishedPreview
from sqlalchemy.orm import Session
from app.core.auth import CurrentUser, get_current_user
from app.database.database import get_db, get_tenant_db, TENANT_SESSION_KEY
from app.models.capture_history import LibrarySyncCredential
from app.schemas.capture_history import CaptureManifest
from app.services.capture_history_service import import_manifest, library_summary

router = APIRouter(tags=["Capture history"])


@router.get("/capture-history")
def history(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    return library_summary(db, user.user_id)


@router.get("/capture-history/sessions")
def read_sessions(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    from app.services.hosted_history import session_history
    return JSONResponse(session_history(db, user.user_id), headers={"Cache-Control": "private, no-store"})


@router.get("/capture-history/quality")
def read_quality(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    from app.services.hosted_history import session_history
    return JSONResponse(session_history(db, user.user_id, quality=True),
                        headers={"Cache-Control": "private, no-store"})


@router.get("/capture-history/collection")
def read_collection(
    view: Literal["portfolio", "catalogue"],
    group: Literal["all", "messier", "galaxy", "cluster", "nebula", "other", "mine"] = "all",
    q: str = Query("", max_length=100),
    offset: int = Query(0, ge=0),
    rig: str = Query("", max_length=80),
    user: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_tenant_db),
):
    from app.services.hosted_collection import collection
    return collection(library_summary(db, user.user_id), view, q, group, offset, rig)


@router.post("/capture-history/pair")
def pair(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    token = secrets.token_urlsafe(48)
    row = db.get(LibrarySyncCredential, user.user_id)
    if row is None:
        row = LibrarySyncCredential(user_id=user.user_id)
        db.add(row)
    row.token_hash = hashlib.sha256(token.encode()).hexdigest()
    row.expires_at = datetime.now(timezone.utc) + timedelta(days=365)
    db.commit()
    return JSONResponse({"user_id": str(user.user_id), "token": token, "expires_at": row.expires_at.isoformat()},
                        headers={"Cache-Control": "no-store"})


@router.delete("/capture-history/pair")
def revoke(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    row = db.get(LibrarySyncCredential, user.user_id)
    if row:
        db.delete(row)
        db.commit()
    return {"revoked": True}


def verify_importer(user_id, request, db):
    # The paired importer may send summaries and finished previews, never read them.
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer ") or len(auth) > 200:
        raise HTTPException(401, "Valid library sync credential required")
    db.info[TENANT_SESSION_KEY] = user_id
    row = db.get(LibrarySyncCredential, user_id)
    digest = hashlib.sha256(auth[7:].encode()).hexdigest()
    now = datetime.now(timezone.utc)
    if row is None or not secrets.compare_digest(row.token_hash, digest) or row.expires_at.replace(tzinfo=timezone.utc) <= now:
        raise HTTPException(401, "Library sync credential invalid or expired")


@router.post("/capture-sync/{user_id}")
async def sync(user_id: UUID, request: Request, db: Session = Depends(get_db)):
    verify_importer(user_id, request, db)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 2_000_000:
            raise HTTPException(413, "Capture summary too large")
    try:
        manifest = CaptureManifest.model_validate_json(raw)
        return import_manifest(db, user_id, manifest)
    except ValueError as error:
        db.rollback()
        raise HTTPException(422, "Invalid or conflicting capture summary") from error


@router.get("/capture-history/finished")
def finished_index(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    names = db.scalars(select(FinishedPreview.target).where(FinishedPreview.user_id == user.user_id)).all()
    return JSONResponse(names, headers={"Cache-Control": "private, no-store"})


@router.get("/capture-history/finished/{target}")
def finished_image(target: str, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_tenant_db)):
    row = db.get(FinishedPreview, (user.user_id, target))
    if not row:
        raise HTTPException(404, "No finished preview")
    return Response(row.jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff"})


@router.post("/capture-sync/{user_id}/finished/{target}")
async def upload_finished(user_id: UUID, target: str, request: Request, db: Session = Depends(get_db)):
    from io import BytesIO
    from PIL import Image
    from app.services.deep_sky_catalog import get_entry
    from app.schemas.capture_history import normalize_target

    verify_importer(user_id, request, db)
    if len(target) > 100 or request.headers.get("content-type") != "image/jpeg":
        raise HTTPException(422, "Expected a JPEG preview and target ID")
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > 1_500_000:
            raise HTTPException(413, "Preview too large")
        payload.extend(chunk)

    def canonical(value):
        name = normalize_target(value)
        return (get_entry(name) or {}).get("id", name)

    name = canonical(target)
    summary = library_summary(db, user_id)
    if name not in {canonical(t["object"]) for t in summary["targets"]}:
        raise HTTPException(422, "No matching capture")
    digest = hashlib.sha256(payload).hexdigest()
    row = db.get(FinishedPreview, (user_id, name))
    if row and row.digest == digest:
        return {"changed": False}
    try:
        with Image.open(BytesIO(payload), formats=["JPEG"]) as image:
            if max(image.size) > 1600:
                raise ValueError()
            output = BytesIO()
            pixels = image.convert("RGB")
            pixels.info.clear()
            pixels.save(output, "JPEG", quality=90, optimize=True)
            jpeg = output.getvalue()
            if len(jpeg) > 1_500_000:
                raise ValueError()
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError) as error:
        raise HTTPException(422, "Invalid JPEG preview") from error
    if row is None:
        row = FinishedPreview(user_id=user_id, target=name)
        db.add(row)
    row.digest, row.jpeg = digest, jpeg
    db.commit()
    return {"changed": True}

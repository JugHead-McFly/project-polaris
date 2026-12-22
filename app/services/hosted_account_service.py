from typing import List
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.auth import CurrentUser
from app.core.planning_context import LOCAL_OBSERVATORY_CONTEXT
from app.core.planning_context import ObservatoryContext
from app.models import HostedObservatory
from app.models import Profile
from app.schemas.hosted_account import ObservatoryCreate
from app.schemas.hosted_account import ObservatoryUpdate
from app.schemas.hosted_account import ProfileUpdate


class MissingObservatoryError(Exception):
    """Raised when a hosted user has not completed observing-home setup."""


from app.core.request_timing import timed

@timed("account_context")
def get_planning_context(
    db: Session,
    *,
    current_user: CurrentUser,
) -> ObservatoryContext:
    if current_user.auth_mode == "local":
        return LOCAL_OBSERVATORY_CONTEXT

    observatory = get_primary_observatory(
        db,
        user_id=current_user.user_id,
    )
    if observatory is None:
        raise MissingObservatoryError(
            "Add an observing home before requesting tonight's plan."
        )

    return planning_context_from_observatory(observatory)


def planning_context_from_observatory(
    observatory: HostedObservatory,
) -> ObservatoryContext:
    """Convert a persisted hosted observatory into planner input."""
    return ObservatoryContext(
        name=observatory.name,
        latitude=observatory.latitude,
        longitude=observatory.longitude,
        timezone_name=observatory.timezone_name,
        elevation_meters=observatory.elevation_m or 0.0,
        bortle_class=observatory.bortle_class,
        rig_profile_key=observatory.rig_profile_key,
        coordinates_are_approximate=(
            observatory.coordinates_are_approximate
        ),
    )


def get_primary_observatory(
    db: Session,
    *,
    user_id: UUID,
) -> Optional[HostedObservatory]:
    return (
        db.query(HostedObservatory)
        .filter(HostedObservatory.user_id == user_id)
        .order_by(HostedObservatory.created_at, HostedObservatory.id)
        .first()
    )


@timed("account_profile")
def get_profile(
    db: Session,
    *,
    user_id: UUID,
) -> Optional[Profile]:
    return (
        db.query(Profile)
        .filter(Profile.user_id == user_id)
        .one_or_none()
    )


def upsert_profile(
    db: Session,
    *,
    user_id: UUID,
    update: ProfileUpdate,
) -> Profile:
    profile = get_profile(db, user_id=user_id)
    if profile is None:
        profile = Profile(
            user_id=user_id,
            display_name=update.display_name,
            onboarding_state=update.onboarding_state,
        )
        db.add(profile)
    else:
        profile.display_name = update.display_name
        profile.onboarding_state = update.onboarding_state

    db.commit()
    db.refresh(profile)
    return profile


@timed("account_observatories")
def list_observatories(
    db: Session,
    *,
    user_id: UUID,
) -> List[HostedObservatory]:
    return (
        db.query(HostedObservatory)
        .filter(HostedObservatory.user_id == user_id)
        .order_by(HostedObservatory.created_at, HostedObservatory.id)
        .all()
    )


def get_observatory(
    db: Session,
    *,
    user_id: UUID,
    observatory_id: UUID,
) -> Optional[HostedObservatory]:
    return (
        db.query(HostedObservatory)
        .filter(
            HostedObservatory.id == observatory_id,
            HostedObservatory.user_id == user_id,
        )
        .one_or_none()
    )


def create_observatory(
    db: Session,
    *,
    user_id: UUID,
    create: ObservatoryCreate,
) -> HostedObservatory:
    observatory = HostedObservatory(
        user_id=user_id,
        **create.model_dump(),
    )
    db.add(observatory)
    db.commit()
    db.refresh(observatory)
    return observatory


def update_observatory(
    db: Session,
    *,
    user_id: UUID,
    observatory_id: UUID,
    update: ObservatoryUpdate,
) -> Optional[HostedObservatory]:
    observatory = (db.query(HostedObservatory)
        .filter_by(id=observatory_id, user_id=user_id).with_for_update().one_or_none())
    if observatory is None:
        return None

    changes = update.model_dump(exclude_unset=True)
    geometry_fields = {"latitude", "longitude", "elevation_m", "timezone_name", "rig_profile_key"}
    if any(key in geometry_fields and getattr(observatory, key) != value for key, value in changes.items()):
        from app.models.obstruction_spot import ObstructionSpot
        # Invalidate permanently until explicit re-review, even if coordinates revert.
        db.query(ObstructionSpot).filter_by(user_id=user_id, observatory_id=observatory_id).update(
            {ObstructionSpot.home_binding: {}, ObstructionSpot.revision: ObstructionSpot.revision + 1},
            synchronize_session=False)
    for field_name, value in changes.items():
        setattr(observatory, field_name, value)
    db.commit()
    db.refresh(observatory)
    return observatory


def delete_observatory(
    db: Session,
    *,
    user_id: UUID,
    observatory_id: UUID,
) -> bool:
    observatory = get_observatory(
        db,
        user_id=user_id,
        observatory_id=observatory_id,
    )
    if observatory is None:
        return False

    db.delete(observatory)
    db.commit()
    return True

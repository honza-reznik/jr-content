"""Interní synchronizace JR Content; bez pozvánek, hesel a e-mailových úloh."""

import os
import uuid
import unicodedata
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..middleware.auth import get_current_user
from ..models.project import Project, ProjectMember, ProjectRole, ProjectType
from ..models.user import User, UserStatus
from ..schemas.auth import DisplayName

router = APIRouter(prefix="/jrc-sync", tags=["jrc-sync"])
# Stabilní jmenný prostor; změna by přerušila vazby při obnově ze zálohy.
NAMESPACE = uuid.UUID("29c4ee9e-ab19-48c4-bb44-2fc77109b234")


def require_sync_user(current_user: User = Depends(get_current_user)):
    email = os.environ.get("JRC_FF_SYNC_EMAIL", "")
    if (not email or not current_user.is_superadmin or current_user.jrc_managed is True
            or current_user.email.lower() != email.lower()):
        raise HTTPException(status_code=403, detail="JR Content service account required")
    return current_user


def _download_file(db, service_user, asset_id, version_id):
    from .assets import _ready_media_file
    from ..models.asset import AssetType
    from ..services.downloads import managed_video_download, download_filename

    asset, media = _ready_media_file(db, asset_id, version_id, service_user)
    if asset.asset_type != AssetType.video:
        raise HTTPException(404, "Video not found")
    choice, note = managed_video_download(asset, media)
    filename = media.original_filename if choice.id == "original" else download_filename(asset, media, choice)
    return choice.s3_key, filename, note


@router.get("/assets/{asset_id}/download-info")
def download_info(
    asset_id: uuid.UUID, version_id: uuid.UUID,
    db: Session = Depends(get_db), service_user: User = Depends(require_sync_user),
):
    """Only Brightbean may select a file after checking its download policy."""
    _, filename, note = _download_file(db, service_user, asset_id, version_id)
    return {"filename": filename, "download_note": note}


@router.get("/assets/{asset_id}/download")
def download_video(
    asset_id: uuid.UUID, version_id: uuid.UUID, actor_id: uuid.UUID, request: Request,
    db: Session = Depends(get_db), service_user: User = Depends(require_sync_user),
):
    from .files import stream_file

    key, filename, _ = _download_file(db, service_user, asset_id, version_id)
    # The trusted caller supplies the real actor so all transports share the same budget.
    return stream_file(key, request, filename, f"user:{actor_id}")


@router.put("/assets/{asset_id}/release-draft", status_code=204)
def release_draft(
    asset_id: uuid.UUID,
    db: Session = Depends(get_db),
    service_user: User = Depends(require_sync_user),
):
    """Only Brightbean can release visibility after committing Create content."""
    from ..models.asset import Asset

    asset = db.query(Asset).filter(Asset.id == asset_id).filter(
        Asset.project_id.in_(
            db.query(Project.id).filter(Project.jrc_managed.is_(True), Project.created_by == service_user.id)
        ),
    ).with_for_update().first()
    if asset is not None:
        asset.jrc_pending_creation = False
        db.commit()


@router.delete("/assets/{asset_id}/versions/{version_id}", status_code=204)
def retire_version(
    asset_id: uuid.UUID, version_id: uuid.UUID,
    db: Session = Depends(get_db), service_user: User = Depends(require_sync_user),
):
    """Retire a version only after permanent removal from the JR Content Trash."""
    from ..models.asset import Asset, AssetType, AssetVersion

    asset = db.query(Asset).join(Project, Project.id == Asset.project_id).filter(
        Asset.id == asset_id, Asset.asset_type == AssetType.video, Project.created_by == service_user.id,
    ).first()
    if asset is None:
        raise HTTPException(404, "Video not found")
    version = db.query(AssetVersion).filter(
        AssetVersion.id == version_id, AssetVersion.asset_id == asset_id,
    ).with_for_update().first()
    if version and version.deleted_at is None:
        # The normal cleanup handles shared storage references and comment attachments.
        version.deleted_at = datetime.now(timezone.utc)
        db.commit()


def remote_id(kind, source_id):
    return uuid.uuid5(NAMESPACE, f"{kind}:{source_id}")


def lock_identity(db, identity):
    # Transaction lock also covers the first insert (no existing row to lock yet).
    key = int.from_bytes(identity.bytes[:8], "big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


FORBIDDEN_EMAIL_CHARS = set(',;<>"\\()[]:')


def _require_plain_email(value: str) -> str:
    # Keep local demo domains, but reject Unicode controls/formatting/surrogates
    # and enforce the database bound after case conversion (İ expands on lower()).
    value = unicodedata.normalize("NFC", value).lower()
    if len(value) > 255:
        raise ValueError("Invalid email address")
    if value.count("@") != 1 or any(
        c.isspace() or unicodedata.category(c).startswith("C") or c in FORBIDDEN_EMAIL_CHARS for c in value
    ):
        raise ValueError("Invalid email address")
    local, domain = value.split("@")
    if not local or not domain or local.startswith(".") or local.endswith(".") or ".." in local:
        raise ValueError("Invalid email address")
    try:
        labels = domain.encode("idna").decode("ascii").split(".")
    except UnicodeError:
        raise ValueError("Invalid email address") from None
    if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
           or any(not (c.isascii() and (c.isalnum() or c == "-")) for c in label) for label in labels):
        raise ValueError("Invalid email address")
    return value


SyncEmail = Annotated[str, Field(min_length=3, max_length=255), AfterValidator(_require_plain_email)]


class AccountRequest(BaseModel):
    email: SyncEmail
    name: DisplayName
    is_active: bool


class ProjectRequest(BaseModel):
    name: DisplayName


@router.put("/accounts/{source_id}")
def sync_account(
    source_id: uuid.UUID,
    body: AccountRequest,
    db: Session = Depends(get_db),
    service_user: User = Depends(require_sync_user),
):
    identity = remote_id("account", source_id)
    lock_identity(db, identity)
    user = db.query(User).filter(User.id == identity).first()
    if user and (user.deleted_at is not None or user.is_superadmin):
        raise HTTPException(status_code=409, detail="Managed account is deleted or privileged")
    # Never adopt another identity just because it has the requested e-mail (any letter case).
    if db.query(User).filter(func.lower(User.email) == body.email, User.id != identity).first():
        raise HTTPException(status_code=409, detail="Email belongs to another account")
    if user is None:
        user = User(id=identity, is_superadmin=False, password_hash=None, token_version=1)
        db.add(user)
    if user.jrc_managed is not True or (not body.is_active and user.status != UserStatus.deactivated):
        user.token_version += 1
    user.jrc_managed = True
    user.password_hash = None
    user.invite_token = None
    user.invite_token_expires_at = None
    user.email = body.email
    user.name = body.name
    user.email_verified = True
    user.status = UserStatus.active if body.is_active else UserStatus.deactivated
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Never adopt another identity just because it has the requested e-mail.
        raise HTTPException(status_code=409, detail="Email belongs to another account") from None
    return {"id": str(identity)}


@router.post("/accounts/{source_id}/deactivate")
def deactivate_account(
    source_id: uuid.UUID,
    db: Session = Depends(get_db),
    service_user: User = Depends(require_sync_user),
):
    """Deactivate a managed account by its derived identity; never creates one."""
    identity = remote_id("account", source_id)
    lock_identity(db, identity)
    user = db.query(User).filter(User.id == identity).first()
    if user is None or user.deleted_at is not None:
        return {"id": str(identity), "found": False}
    if user.is_superadmin:
        raise HTTPException(status_code=409, detail="Managed account is privileged")
    user.status = UserStatus.deactivated
    user.token_version += 1
    db.commit()
    return {"id": str(identity), "found": True}


@router.post("/accounts/{source_id}/revoke-sessions")
def revoke_account_sessions(
    source_id: uuid.UUID,
    db: Session = Depends(get_db),
    service_user: User = Depends(require_sync_user),
):
    """End every video session of a managed account (retry path of a sign-out).

    Same effect as /auth/jrc-logout, but called by the service account, so it works
    when the person's own ticket exchange cannot (FreeFrame was down at sign-out).
    The increment is done in SQL; repeating the call only signs the person out again.
    """
    identity = remote_id("account", source_id)
    lock_identity(db, identity)
    user = db.query(User).filter(User.id == identity).first()
    if user is None or user.deleted_at is not None or user.is_superadmin or user.jrc_managed is not True:
        return {"id": str(identity), "found": False}
    db.query(User).filter(User.id == identity).update(
        {User.token_version: User.token_version + 1}, synchronize_session=False,
    )
    db.commit()
    return {"id": str(identity), "found": True}


@router.put("/projects/{source_id}")
def sync_project(
    source_id: uuid.UUID,
    body: ProjectRequest,
    db: Session = Depends(get_db),
    service_user: User = Depends(require_sync_user),
):
    identity = remote_id("project", source_id)
    lock_identity(db, identity)
    project = db.query(Project).filter(Project.id == identity).first()
    if project and (project.deleted_at is not None or project.created_by != service_user.id):
        raise HTTPException(status_code=409, detail="Managed project is deleted or owned by another account")
    if project is None:
        project = Project(id=identity, name=body.name, created_by=service_user.id, project_type=ProjectType.team)
        db.add(project)
        db.flush()
    project.jrc_managed = True
    project.name = body.name
    project.is_public = False
    owner = db.query(ProjectMember).filter(
        ProjectMember.project_id == identity, ProjectMember.user_id == service_user.id,
    ).first()
    if owner is None:
        owner = ProjectMember(project_id=identity, user_id=service_user.id)
        db.add(owner)
    owner.role = ProjectRole.owner
    owner.deleted_at = None
    db.commit()
    return {"id": str(identity), "service_user_id": str(service_user.id)}

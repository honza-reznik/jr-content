from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert

from ..models.asset import AssetVersion, MediaFile
from ..models.background_upload import BackgroundUpload
from ..schemas.upload import InitiateUploadResponse


def lock_receipt(db, user, project_id, job_id):
    if user.jrc_managed is not True:
        raise HTTPException(
            status_code=403, detail="This upload requires a JR Content account."
        )
    # Insert and lock in the same transaction that creates the multipart upload.
    # A replay or a cancellation waits even if the first response never reached Brightbean.
    key = {"project_id": project_id, "user_id": user.id, "job_id": job_id}
    created = db.execute(
        insert(BackgroundUpload)
        .values(**key)
        .on_conflict_do_nothing()
        .returning(BackgroundUpload.job_id)
    ).scalar_one_or_none()
    return db.get(BackgroundUpload, key, with_for_update=True), created is not None


def receipt_file(db, receipt):
    if receipt.version_id is None:
        return None, None
    version = db.get(AssetVersion, receipt.version_id)
    if version is None or version.deleted_at is not None:
        return None, None
    return version, db.query(MediaFile).filter(
        MediaFile.version_id == version.id
    ).first()


def replay_start(db, receipt, body, asset_id):
    version, media = receipt_file(db, receipt)
    if version is None:
        raise HTTPException(
            status_code=409, detail="This upload is no longer available."
        )
    if (
        (asset_id is not None and version.asset_id != asset_id)
        or media is None
        or (media.original_filename, media.mime_type, media.file_size_bytes)
        != (body.original_filename, body.mime_type, body.file_size_bytes)
        or not version.upload_id
    ):
        raise HTTPException(
            status_code=409,
            detail="This upload already has a different file or destination.",
        )
    return InitiateUploadResponse(
        upload_id=version.upload_id,
        s3_key=media.s3_key_raw,
        asset_id=version.asset_id,
        version_id=version.id,
        chunk_size_bytes=version.chunk_size_bytes,
        version_number=version.version_number,
    )

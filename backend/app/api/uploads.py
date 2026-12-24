"""Source-image uploads for img2img jobs, isolated to the owner or an admin."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse

from app.auth.deps import get_current_user, get_db, get_settings
from app.auth.service import UserRecord
from app.config import Settings
from app.db import Database

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
ALLOWED_CONTENT_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def _format_upload_row(row: Any) -> dict[str, Any]:
    upload_id = str(row["id"])
    return {
        "id": upload_id,
        "user_id": str(row["user_id"]),
        "filename": str(row["filename"]),
        "content_type": str(row["content_type"]),
        "size_bytes": int(row["size_bytes"]),
        "url": f"/api/uploads/{upload_id}",
        "created_at": str(row["created_at"]),
    }


def _require_upload_read_access(user: UserRecord, owner_id: str) -> None:
    if owner_id != user.id and not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the upload owner or an admin can read this source image",
        )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_upload(
    request: Request,
    user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    suffix = ALLOWED_CONTENT_TYPES.get(content_type)
    if suffix is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload a PNG, JPEG, or WebP image",
        )

    data = await request.body()
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source image body is empty",
        )
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Source image exceeds {MAX_UPLOAD_BYTES} bytes",
        )

    upload_id = str(uuid.uuid4())
    dest = settings.uploads_dir / f"{upload_id}{suffix}"
    dest.write_bytes(data)
    now_iso = datetime.now(UTC).isoformat()
    filename = f"source{suffix}"
    await db.execute(
        """
        INSERT INTO source_uploads (
            id, user_id, filename, content_type, path, size_bytes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (upload_id, user.id, filename, content_type, str(dest), len(data), now_iso),
    )
    row = await db.fetchone("SELECT * FROM source_uploads WHERE id = ?", (upload_id,))
    assert row is not None
    return {"upload": _format_upload_row(row)}


@router.get("/{upload_id}")
async def get_upload(
    upload_id: str,
    user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> FileResponse:
    row = await db.fetchone("SELECT * FROM source_uploads WHERE id = ?", (upload_id,))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload not found")
    _require_upload_read_access(user, str(row["user_id"]))
    path = Path(str(row["path"]))
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload file missing")
    return FileResponse(path, media_type=str(row["content_type"]))

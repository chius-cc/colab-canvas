"""Source-image uploads for img2img jobs, isolated to the owner or an admin."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError

from app.auth.deps import get_current_user, get_db, get_settings
from app.auth.service import UserRecord
from app.config import Settings
from app.db import Database

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
VERIFIED_IMAGE_FORMATS = {
    "PNG": (".png", "image/png"),
    "JPEG": (".jpg", "image/jpeg"),
    "WEBP": (".webp", "image/webp"),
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


def _reject_oversized_content_length(request: Request) -> None:
    raw_length = request.headers.get("content-length")
    if raw_length is None:
        return
    try:
        declared = int(raw_length)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Content-Length",
        ) from None
    if declared > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Source image exceeds {MAX_UPLOAD_BYTES} bytes",
        )


async def _read_limited_body(request: Request) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Source image exceeds {MAX_UPLOAD_BYTES} bytes",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _verified_image_format(raw: bytes) -> tuple[str, str]:
    try:
        with Image.open(BytesIO(raw)) as img:
            img.verify()
            detected = (img.format or "").upper()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload a PNG, JPEG, or WebP image",
        ) from exc
    mapped = VERIFIED_IMAGE_FORMATS.get(detected)
    if mapped is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Upload a PNG, JPEG, or WebP image",
        )
    return mapped


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_upload(
    request: Request,
    user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    _reject_oversized_content_length(request)
    data = await _read_limited_body(request)
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source image body is empty",
        )

    suffix, content_type = _verified_image_format(data)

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

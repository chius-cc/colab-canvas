"""LoRA registry endpoints (admin-only registration, authenticated listing)."""

from __future__ import annotations

import io
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from app.auth.deps import get_current_user, get_db, get_settings, require_admin
from app.auth.service import UserRecord
from app.config import Settings
from app.db import Database
from app.worker.manager import WorkerManager

router = APIRouter(prefix="/api/loras", tags=["loras"])

SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.safetensors$")
ALLOWED_HOSTS = {
    "hf": ("huggingface.co", "hf.co"),
    "civitai": ("civitai.com", "cdn.civitai.com"),
}
MAX_PREVIEW_BYTES = 2 * 1024 * 1024
ALLOWED_PREVIEW_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
CACHE_STATUSES = ("none", "pending", "cached", "error")


class CreateLoraRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    source_type: Literal["hf", "civitai"]
    source_url: str = Field(..., min_length=10, max_length=512)
    filename: str = Field(..., min_length=13, max_length=133)
    sha256: str | None = Field(default=None, min_length=64, max_length=64)
    size_bytes: int | None = Field(default=None, ge=1)
    default_weight: float = Field(default=0.8, ge=-2.0, le=2.0)
    trigger_words: str = Field(default="", max_length=500)


def _validate_lora_inputs(body: CreateLoraRequest) -> tuple[str, str]:
    filename = body.filename.strip()
    if (
        "/" in filename
        or "\\" in filename
        or ".." in filename
        or not SAFE_FILENAME_RE.fullmatch(filename)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="filename must be a safe bare '<name>.safetensors' identifier",
        )

    parsed = urlparse(body.source_url.strip())
    host = (parsed.hostname or "").lower()
    allowed = ALLOWED_HOSTS[body.source_type]
    if parsed.scheme != "https" or not any(
        host == h or host.endswith(f".{h}") for h in allowed
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"source_url must use https and an allowed {body.source_type} domain",
        )
    return filename, body.source_url.strip()


def format_lora_row(row: Any) -> dict[str, Any]:
    data = dict(row)
    preview_path = data.get("preview_path")
    cache_status = "none"
    raw_status = data.get("cache_status")
    if raw_status:
        cache_status = str(raw_status)
        if cache_status not in CACHE_STATUSES:
            cache_status = "none"
    lora_id = str(data["id"])
    has_preview = bool(preview_path)
    return {
        "id": lora_id,
        "name": str(data["name"]),
        "source_type": str(data["source_type"]),
        "source_url": str(data["source_url"]),
        "filename": str(data["filename"]),
        "sha256": data.get("sha256"),
        "size_bytes": data.get("size_bytes"),
        "default_weight": float(data["default_weight"]),
        "trigger_words": str(data.get("trigger_words") or ""),
        "created_by": str(data["created_by"]),
        "created_at": str(data["created_at"]),
        "has_preview": has_preview,
        "preview_url": f"/api/loras/{lora_id}/preview" if has_preview else None,
        "precache": bool(data.get("precache")),
        "cache_status": cache_status,
        "cached_at": data.get("cached_at"),
        "cache_error": data.get("cache_error"),
    }


def _preview_suffix_for_bytes(data: bytes, declared_type: str) -> tuple[str, str]:
    suffix = ALLOWED_PREVIEW_TYPES.get(declared_type)
    if suffix is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Preview must be a PNG, JPEG, or WebP image",
        )
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
            detected = (img.format or "").upper()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Preview file is not a valid image",
        ) from exc
    format_types = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
    content_type = format_types.get(detected)
    if content_type is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Preview must be a PNG, JPEG, or WebP image",
        )
    return ALLOWED_PREVIEW_TYPES[content_type], content_type


def _delete_preview_file(path_value: str | None) -> None:
    if not path_value:
        return
    path = Path(path_value)
    if path.is_file():
        path.unlink()


@router.get("")
async def list_loras(
    _user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict:
    rows = await db.fetchall("SELECT * FROM loras ORDER BY created_at DESC")
    return {"loras": [format_lora_row(r) for r in rows]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def register_lora(
    body: CreateLoraRequest,
    admin: UserRecord = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict:
    filename, source_url = _validate_lora_inputs(body)
    existing = await db.fetchone("SELECT id FROM loras WHERE filename = ?", (filename,))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"LoRA filename '{filename}' is already registered",
        )

    lora_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    await db.execute(
        """
        INSERT INTO loras (
            id, name, source_type, source_url, filename, sha256,
            size_bytes, default_weight, trigger_words, created_by, created_at,
            preview_path, preview_content_type, precache, cache_status, cached_at, cache_error
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, 'none', NULL, NULL)
        """,
        (
            lora_id,
            body.name.strip(),
            body.source_type,
            source_url,
            filename,
            body.sha256.lower() if body.sha256 else None,
            body.size_bytes,
            body.default_weight,
            body.trigger_words.strip(),
            admin.id,
            now,
        ),
    )
    row = await db.fetchone("SELECT * FROM loras WHERE id = ?", (lora_id,))
    assert row is not None
    return {"lora": format_lora_row(row)}


@router.get("/{lora_id}/preview")
async def get_lora_preview(
    lora_id: str,
    _user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> FileResponse:
    row = await db.fetchone("SELECT * FROM loras WHERE id = ?", (lora_id,))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="LoRA not found")
    preview_path = row["preview_path"]
    if not preview_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="LoRA preview not found"
        )
    path = Path(str(preview_path))
    if not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="LoRA preview file missing"
        )
    media_type = str(row["preview_content_type"] or "application/octet-stream")
    return FileResponse(path, media_type=media_type)


@router.post("/{lora_id}/preview")
async def upload_lora_preview(
    lora_id: str,
    request: Request,
    _admin: UserRecord = Depends(require_admin),
    db: Database = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict:
    row = await db.fetchone("SELECT * FROM loras WHERE id = ?", (lora_id,))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="LoRA not found")

    content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    data = await request.body()
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Preview image body is empty",
        )
    if len(data) > MAX_PREVIEW_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Preview image exceeds {MAX_PREVIEW_BYTES} bytes",
        )
    suffix, stored_type = _preview_suffix_for_bytes(data, content_type)

    dest = settings.lora_previews_dir / f"{lora_id}{suffix}"
    dest.write_bytes(data)
    old_path = str(row["preview_path"]) if row["preview_path"] else None
    if old_path and Path(old_path) != dest:
        _delete_preview_file(old_path)

    await db.execute(
        """
        UPDATE loras
        SET preview_path = ?, preview_content_type = ?
        WHERE id = ?
        """,
        (str(dest), stored_type, lora_id),
    )
    updated = await db.fetchone("SELECT * FROM loras WHERE id = ?", (lora_id,))
    assert updated is not None
    return {"lora": format_lora_row(updated)}


@router.post("/{lora_id}/precache")
async def precache_lora(
    lora_id: str,
    request: Request,
    _admin: UserRecord = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict:
    row = await db.fetchone("SELECT * FROM loras WHERE id = ?", (lora_id,))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="LoRA not found")

    worker_manager: WorkerManager = request.app.state.worker_manager
    updated = await worker_manager.request_lora_precache(lora_id)
    return {"lora": format_lora_row(updated)}


@router.delete("/{lora_id}")
async def delete_lora(
    lora_id: str,
    _admin: UserRecord = Depends(require_admin),
    db: Database = Depends(get_db),
) -> dict:
    row = await db.fetchone("SELECT * FROM loras WHERE id = ?", (lora_id,))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="LoRA not found")
    _delete_preview_file(str(row["preview_path"]) if row["preview_path"] else None)
    await db.execute("DELETE FROM loras WHERE id = ?", (lora_id,))
    return {"ok": True}

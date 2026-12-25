"""Per-user CU usage estimates with member read isolation."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app.auth.deps import get_current_user, get_db
from app.auth.service import UserRecord, get_user_by_id
from app.db import Database
from app.usage import build_usage_report

router = APIRouter(prefix="/api/usage", tags=["usage"])


def _require_usage_read_access(user: UserRecord, owner_id: str) -> None:
    if owner_id != user.id and not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the usage owner or an admin can read this CU report",
        )


@router.get("")
async def get_usage_report(
    user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    if user.is_admin:
        report = await build_usage_report(db)
        report["scope"] = "all"
        return report
    report = await build_usage_report(db, user_id=user.id)
    report["scope"] = "self"
    return report


@router.get("/users/{user_id}")
async def get_user_usage_report(
    user_id: str,
    user: UserRecord = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    _require_usage_read_access(user, user_id)
    target = await get_user_by_id(db, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    report = await build_usage_report(db, user_id=user_id)
    report["scope"] = "self" if user_id == user.id else "user"
    return report

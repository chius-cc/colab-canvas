"""Estimate per-user CU usage from job GPU occupancy and published hourly rates."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.db import Database

# Product UI documents L4 at about 1.54 CU/h. A100 and G4 use the July 2026
# measured rates that sit next to that L4 figure. These are estimates, not invoices.
GPU_CU_PER_HOUR: dict[str, float] = {
    "L4": 1.54,
    "A100": 5.30,
    "G4": 8.90,
}

ACTIVE_STATUSES = frozenset({"booting", "running"})
STARTED_STATUSES = frozenset({"booting", "running", "completed", "failed"})


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def normalize_gpu(gpu_type: str | None) -> str:
    key = (gpu_type or "L4").strip().upper()
    if key in GPU_CU_PER_HOUR:
        return key
    return "L4"


def gpu_rate(gpu_type: str | None) -> float:
    return GPU_CU_PER_HOUR[normalize_gpu(gpu_type)]


def job_gpu_type(params_json: str, worker_gpu: str | None) -> str:
    if worker_gpu:
        return normalize_gpu(worker_gpu)
    try:
        params = json.loads(params_json)
    except json.JSONDecodeError:
        params = {}
    if not isinstance(params, dict):
        params = {}
    return normalize_gpu(str(params.get("gpu_type") or "L4"))


def occupancy_seconds(
    *,
    status: str,
    started_at: str | None,
    created_at: str,
    finished_at: str | None,
    worker_id: str | None,
    now: datetime,
) -> float:
    """Seconds of GPU occupancy attributed to one job.

    Queue wait is excluded when ``started_at`` is present. Historical rows
    without ``started_at`` fall back to ``created_at`` only after the job
    reached a worker or a started/terminal run status.
    """
    if status == "queued" or not worker_id:
        return 0.0

    start = parse_iso(started_at)
    if start is None:
        reached_gpu = bool(worker_id) or status in STARTED_STATUSES
        if status == "cancelled" and not worker_id:
            return 0.0
        if not reached_gpu:
            return 0.0
        start = parse_iso(created_at)
    if start is None:
        return 0.0

    if finished_at:
        end = parse_iso(finished_at)
    elif status in ACTIVE_STATUSES:
        end = now
    else:
        return 0.0
    if end is None:
        return 0.0
    return max(0.0, (end - start).total_seconds())


def _empty_gpu_bucket() -> dict[str, float | int]:
    return {"job_count": 0, "gpu_seconds": 0.0, "estimated_cu": 0.0}


def _round_cu(value: float) -> float:
    return round(value, 4)


def _round_seconds(value: float) -> float:
    return round(value, 1)


async def build_usage_report(
    db: Database,
    *,
    user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a CU estimate report.

    ``user_id`` limits the report to one user. ``None`` includes every user.
    The payload never includes prompts or other job parameters.
    """
    clock = now or datetime.now(UTC)
    user_sql = "SELECT id, username, role FROM users"
    user_params: tuple[Any, ...] = ()
    if user_id is not None:
        user_sql += " WHERE id = ?"
        user_params = (user_id,)
    user_sql += " ORDER BY username ASC"
    user_rows = await db.fetchall(user_sql, user_params)

    job_sql = """
        SELECT j.id, j.user_id, j.worker_id, j.params_json, j.status,
               j.created_at, j.started_at, j.finished_at, w.gpu_type AS worker_gpu
        FROM jobs j
        LEFT JOIN workers w ON w.id = j.worker_id
    """
    job_params: tuple[Any, ...] = ()
    if user_id is not None:
        job_sql += " WHERE j.user_id = ?"
        job_params = (user_id,)
    job_rows = await db.fetchall(job_sql, job_params)

    image_sql = "SELECT user_id, COUNT(*) AS image_count FROM images"
    image_params: tuple[Any, ...] = ()
    if user_id is not None:
        image_sql += " WHERE user_id = ?"
        image_params = (user_id,)
    image_sql += " GROUP BY user_id"
    image_rows = await db.fetchall(image_sql, image_params)
    image_counts = {str(row["user_id"]): int(row["image_count"]) for row in image_rows}

    by_user: dict[str, dict[str, Any]] = {}
    for row in user_rows:
        uid = str(row["id"])
        by_user[uid] = {
            "user_id": uid,
            "username": str(row["username"]),
            "role": str(row["role"]),
            "job_count": 0,
            "image_count": image_counts.get(uid, 0),
            "gpu_seconds": 0.0,
            "estimated_cu": 0.0,
            "by_gpu": {gpu: _empty_gpu_bucket() for gpu in GPU_CU_PER_HOUR},
        }

    for job in job_rows:
        uid = str(job["user_id"])
        bucket = by_user.get(uid)
        if bucket is None:
            continue
        seconds = occupancy_seconds(
            status=str(job["status"]),
            started_at=job["started_at"],
            created_at=str(job["created_at"]),
            finished_at=job["finished_at"],
            worker_id=job["worker_id"],
            now=clock,
        )
        if seconds <= 0:
            continue
        gpu = job_gpu_type(str(job["params_json"]), job["worker_gpu"])
        cu = (seconds / 3600.0) * gpu_rate(gpu)
        bucket["job_count"] += 1
        bucket["gpu_seconds"] += seconds
        bucket["estimated_cu"] += cu
        gpu_bucket = bucket["by_gpu"][gpu]
        gpu_bucket["job_count"] += 1
        gpu_bucket["gpu_seconds"] += seconds
        gpu_bucket["estimated_cu"] += cu

    users: list[dict[str, Any]] = []
    totals = {
        "job_count": 0,
        "image_count": 0,
        "gpu_seconds": 0.0,
        "estimated_cu": 0.0,
    }
    for bucket in by_user.values():
        bucket["gpu_seconds"] = _round_seconds(float(bucket["gpu_seconds"]))
        bucket["estimated_cu"] = _round_cu(float(bucket["estimated_cu"]))
        for gpu_bucket in bucket["by_gpu"].values():
            gpu_bucket["gpu_seconds"] = _round_seconds(float(gpu_bucket["gpu_seconds"]))
            gpu_bucket["estimated_cu"] = _round_cu(float(gpu_bucket["estimated_cu"]))
        users.append(bucket)
        totals["job_count"] += int(bucket["job_count"])
        totals["image_count"] += int(bucket["image_count"])
        totals["gpu_seconds"] += float(bucket["gpu_seconds"])
        totals["estimated_cu"] += float(bucket["estimated_cu"])

    totals["gpu_seconds"] = _round_seconds(float(totals["gpu_seconds"]))
    totals["estimated_cu"] = _round_cu(float(totals["estimated_cu"]))

    return {
        "generated_at": clock.isoformat(),
        "rates_cu_per_hour": dict(GPU_CU_PER_HOUR),
        "totals": totals,
        "users": users,
    }

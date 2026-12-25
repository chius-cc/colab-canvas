"""Member read isolation: jobs, prompts, gallery thumbnails, and originals."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import httpx

from app.main import create_app
from tests.conftest import make_png_bytes, make_test_settings


async def _insert_job(app, *, user_id: str, prompt: str, status: str = "completed") -> str:
    job_id = str(uuid.uuid4())
    now_iso = datetime.now(UTC).isoformat()
    finished_at = now_iso if status in {"completed", "failed", "cancelled"} else None
    await app.state.db.execute(
        """
        INSERT INTO jobs (
            id, user_id, worker_id, workflow_id, variant,
            params_json, status, comfy_prompt_id, progress, error_msg, created_at, finished_at
        ) VALUES (?, ?, NULL, 'anima', 'turbo', ?, ?, NULL, ?, NULL, ?, ?)
        """,
        (
            job_id,
            user_id,
            json.dumps({"prompt": prompt, "gpu_type": "L4"}),
            status,
            1.0 if status == "completed" else 0.0,
            now_iso,
            finished_at,
        ),
    )
    return job_id


async def test_member_read_isolation_jobs_and_images(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
    )
    app = create_app(settings, start_background_uploader=False)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await client.post(
            "/api/auth/login",
            json={"identifier": "admin@example.com", "password": "adminpassword123"},
        )
        admin_id = (await client.get("/api/auth/me")).json()["user"]["id"]

        invite_a = (await client.post("/api/admin/invites", json={"max_uses": 1})).json()["invite"][
            "code"
        ]
        invite_b = (await client.post("/api/admin/invites", json={"max_uses": 1})).json()["invite"][
            "code"
        ]

        await client.post("/api/auth/logout")
        member_a = (
            await client.post(
                "/api/auth/register",
                json={
                    "invite_code": invite_a,
                    "email": "alice@example.com",
                    "username": "alice",
                    "password": "memberpassword123",
                },
            )
        ).json()["user"]
        await client.post("/api/auth/logout")
        member_b = (
            await client.post(
                "/api/auth/register",
                json={
                    "invite_code": invite_b,
                    "email": "bob@example.com",
                    "username": "bob",
                    "password": "memberpassword123",
                },
            )
        ).json()["user"]

        job_a = await _insert_job(app, user_id=member_a["id"], prompt="alice secret prompt")
        job_b = await _insert_job(
            app, user_id=member_b["id"], prompt="bob secret prompt", status="queued"
        )
        job_admin = await _insert_job(app, user_id=admin_id, prompt="admin secret prompt")

        png_bytes = make_png_bytes(80, 64)
        image_a = await app.state.image_store.ingest_png(
            user_id=member_a["id"],
            job_id=job_a,
            workflow_id="anima",
            variant="turbo",
            png_bytes=png_bytes,
            seed=11,
            meta={"prompt": "alice secret prompt"},
        )
        image_b = await app.state.image_store.ingest_png(
            user_id=member_b["id"],
            job_id=job_b,
            workflow_id="anima",
            variant="turbo",
            png_bytes=png_bytes,
            seed=22,
            meta={"prompt": "bob secret prompt"},
        )
        image_admin = await app.state.image_store.ingest_png(
            user_id=admin_id,
            job_id=job_admin,
            workflow_id="anima",
            variant="turbo",
            png_bytes=png_bytes,
            seed=33,
            meta={"prompt": "admin secret prompt"},
        )

        # Member A sees only their own jobs and images, even when mine=false.
        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/login",
            json={"identifier": "alice", "password": "memberpassword123"},
        )

        listed_jobs = (await client.get("/api/jobs", params={"mine": "false"})).json()["jobs"]
        listed_job_ids = {job["id"] for job in listed_jobs}
        assert listed_job_ids == {job_a}
        assert listed_jobs[0]["params"]["prompt"] == "alice secret prompt"

        own_job = await client.get(f"/api/jobs/{job_a}")
        assert own_job.status_code == 200
        assert own_job.json()["job"]["params"]["prompt"] == "alice secret prompt"

        assert (await client.get(f"/api/jobs/{job_b}")).status_code == 403
        assert (await client.get(f"/api/jobs/{job_admin}")).status_code == 403

        listed_images = (await client.get("/api/images", params={"mine": "false"})).json()
        listed_image_ids = {img["id"] for img in listed_images["images"]}
        assert listed_images["total"] == 1
        assert listed_image_ids == {image_a["id"]}
        assert listed_images["images"][0]["meta"]["prompt"] == "alice secret prompt"

        assert (await client.get(f"/api/images/{image_a['id']}/thumb")).status_code == 200
        assert (await client.get(f"/api/images/{image_a['id']}/original")).status_code == 200
        assert (await client.get(f"/api/images/{image_b['id']}/thumb")).status_code == 403
        assert (await client.get(f"/api/images/{image_b['id']}/original")).status_code == 403
        assert (await client.get(f"/api/images/{image_admin['id']}/thumb")).status_code == 403
        assert (await client.get(f"/api/images/{image_admin['id']}/original")).status_code == 403

        # Write isolation stays: cancel, favorite, and delete remain owner-or-admin.
        assert (await client.post(f"/api/jobs/{job_b}/cancel")).status_code == 403
        assert (
            await client.patch(f"/api/images/{image_b['id']}", json={"is_favorite": True})
        ).status_code == 403
        assert (await client.delete(f"/api/images/{image_b['id']}")).status_code == 403

        # Admin still sees every job and image, including by id.
        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/login",
            json={"identifier": "admin@example.com", "password": "adminpassword123"},
        )

        admin_jobs = (await client.get("/api/jobs")).json()["jobs"]
        admin_job_ids = {job["id"] for job in admin_jobs}
        assert admin_job_ids == {job_a, job_b, job_admin}
        assert (await client.get(f"/api/jobs/{job_a}")).status_code == 200
        assert (await client.get(f"/api/jobs/{job_b}")).json()["job"]["params"]["prompt"] == (
            "bob secret prompt"
        )

        admin_images = (await client.get("/api/images")).json()
        admin_image_ids = {img["id"] for img in admin_images["images"]}
        assert admin_images["total"] == 3
        assert admin_image_ids == {image_a["id"], image_b["id"], image_admin["id"]}
        assert (await client.get(f"/api/images/{image_b['id']}/thumb")).status_code == 200
        assert (await client.get(f"/api/images/{image_b['id']}/original")).status_code == 200

        admin_mine = (await client.get("/api/jobs", params={"mine": "true"})).json()["jobs"]
        assert {job["id"] for job in admin_mine} == {job_admin}

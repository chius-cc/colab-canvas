"""Per-user CU usage estimates and member read isolation."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx

from app.main import create_app
from app.usage import occupancy_seconds
from tests.conftest import make_test_settings


async def _insert_worker(app, *, worker_id: str, gpu_type: str = "L4") -> None:
    now = datetime.now(UTC).isoformat()
    account_id = f"acc-{worker_id}"
    await app.state.db.execute(
        """
        INSERT INTO colab_accounts (
            id, label, email, cred_encrypted, home_dir, priority, enabled, created_at
        ) VALUES (?, ?, ?, 'x', ?, 100, 1, ?)
        """,
        (account_id, account_id, f"{account_id}@example.com", f"/tmp/{account_id}", now),
    )
    await app.state.db.execute(
        """
        INSERT INTO workers (
            id, account_id, endpoint, session_name, origin, gpu_type, status,
            cached_files, started_at
        ) VALUES (?, ?, ?, ?, 'managed', ?, 'stopped', '[]', ?)
        """,
        (worker_id, account_id, f"ep-{worker_id}", f"sess-{worker_id}", gpu_type, now),
    )


async def _insert_job(
    app,
    *,
    user_id: str,
    prompt: str,
    gpu_type: str = "L4",
    status: str = "completed",
    started_at: str | None = None,
    finished_at: str | None = None,
    created_at: str | None = None,
    worker_id: str | None = None,
) -> str:
    job_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    created = created_at or now.isoformat()
    started = started_at
    finished = finished_at
    if status in {"completed", "failed", "cancelled"} and finished is None:
        finished = now.isoformat()
    await app.state.db.execute(
        """
        INSERT INTO jobs (
            id, user_id, worker_id, workflow_id, variant,
            params_json, status, comfy_prompt_id, progress, error_msg,
            created_at, started_at, finished_at
        ) VALUES (?, ?, ?, 'anima', 'turbo', ?, ?, NULL, ?, NULL, ?, ?, ?)
        """,
        (
            job_id,
            user_id,
            worker_id,
            json.dumps({"prompt": prompt, "gpu_type": gpu_type}),
            status,
            1.0 if status == "completed" else 0.0,
            created,
            started,
            finished,
        ),
    )
    return job_id


def test_occupancy_excludes_queue_and_unstarted_cancels() -> None:
    now = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)
    created = (now - timedelta(hours=2)).isoformat()
    started = (now - timedelta(hours=1)).isoformat()
    finished = now.isoformat()

    billed = occupancy_seconds(
        status="completed",
        started_at=started,
        created_at=created,
        finished_at=finished,
        worker_id="w1",
        now=now,
    )
    assert billed == 3600.0

    queued = occupancy_seconds(
        status="queued",
        started_at=None,
        created_at=created,
        finished_at=None,
        worker_id=None,
        now=now,
    )
    assert queued == 0.0

    cancelled_queued = occupancy_seconds(
        status="cancelled",
        started_at=None,
        created_at=created,
        finished_at=finished,
        worker_id=None,
        now=now,
    )
    assert cancelled_queued == 0.0

    failed_unassigned = occupancy_seconds(
        status="failed",
        started_at=started,
        created_at=created,
        finished_at=(datetime.fromisoformat(started) + timedelta(seconds=90)).isoformat(),
        worker_id=None,
        now=now,
    )
    assert failed_unassigned == 0.0


async def test_cu_usage_report_isolation_and_estimate(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
    )
    app = create_app(
        settings,
        start_background_uploader=False,
        start_background_workers=False,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        unauth = await client.get("/api/usage")
        assert unauth.status_code == 401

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

        hour_ago = datetime.now(UTC) - timedelta(hours=1)
        now_iso = datetime.now(UTC).isoformat()
        started_iso = hour_ago.isoformat()

        await _insert_worker(app, worker_id="w-alice", gpu_type="L4")
        await _insert_worker(app, worker_id="w-bob", gpu_type="A100")
        await _insert_worker(app, worker_id="w-admin", gpu_type="L4")
        await _insert_job(
            app,
            user_id=member_a["id"],
            prompt="alice secret prompt",
            gpu_type="L4",
            started_at=started_iso,
            finished_at=now_iso,
            created_at=(hour_ago - timedelta(minutes=20)).isoformat(),
            worker_id="w-alice",
        )
        await _insert_job(
            app,
            user_id=member_b["id"],
            prompt="bob secret prompt",
            gpu_type="A100",
            started_at=started_iso,
            finished_at=now_iso,
            worker_id="w-bob",
        )
        await _insert_job(
            app,
            user_id=member_b["id"],
            prompt="bob queued prompt",
            status="queued",
        )
        await _insert_job(
            app,
            user_id=admin_id,
            prompt="admin secret prompt",
            gpu_type="L4",
            started_at=(datetime.now(UTC) - timedelta(minutes=30)).isoformat(),
            finished_at=now_iso,
            worker_id="w-admin",
        )

        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/login",
            json={"identifier": "alice", "password": "memberpassword123"},
        )

        own = await client.get("/api/usage")
        assert own.status_code == 200
        own_body = own.json()
        assert own_body["scope"] == "self"
        assert [row["username"] for row in own_body["users"]] == ["alice"]
        assert own_body["users"][0]["job_count"] == 1
        assert own_body["users"][0]["estimated_cu"] == 1.54
        assert "alice secret prompt" not in json.dumps(own_body)
        assert "bob secret prompt" not in json.dumps(own_body)
        assert own_body["totals"]["estimated_cu"] == 1.54

        own_by_id = await client.get(f"/api/usage/users/{member_a['id']}")
        assert own_by_id.status_code == 200
        assert own_by_id.json()["users"][0]["username"] == "alice"

        blocked_bob = await client.get(f"/api/usage/users/{member_b['id']}")
        assert blocked_bob.status_code == 403
        blocked_admin = await client.get(f"/api/usage/users/{admin_id}")
        assert blocked_admin.status_code == 403

        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/login",
            json={"identifier": "bob", "password": "memberpassword123"},
        )
        bob_usage = (await client.get("/api/usage")).json()
        assert [row["username"] for row in bob_usage["users"]] == ["bob"]
        assert bob_usage["users"][0]["job_count"] == 1
        assert bob_usage["users"][0]["estimated_cu"] == 5.3
        assert (await client.get(f"/api/usage/users/{member_a['id']}")).status_code == 403

        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/login",
            json={"identifier": "admin@example.com", "password": "adminpassword123"},
        )
        admin_usage = await client.get("/api/usage")
        assert admin_usage.status_code == 200
        admin_body = admin_usage.json()
        assert admin_body["scope"] == "all"
        names = {row["username"] for row in admin_body["users"]}
        assert names == {"admin", "alice", "bob"}
        by_name = {row["username"]: row for row in admin_body["users"]}
        assert by_name["alice"]["estimated_cu"] == 1.54
        assert by_name["bob"]["estimated_cu"] == 5.3
        assert by_name["admin"]["estimated_cu"] == 0.77
        assert admin_body["totals"]["estimated_cu"] == 7.61
        assert "bob secret prompt" not in json.dumps(admin_body)

        bob_as_admin = await client.get(f"/api/usage/users/{member_b['id']}")
        assert bob_as_admin.status_code == 200
        assert bob_as_admin.json()["users"][0]["username"] == "bob"
        missing = await client.get(f"/api/usage/users/{uuid.uuid4()}")
        assert missing.status_code == 404

        # Existing member read isolation for jobs stays in place.
        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/login",
            json={"identifier": "alice", "password": "memberpassword123"},
        )
        listed = (await client.get("/api/jobs")).json()["jobs"]
        assert {job["params"]["prompt"] for job in listed} == {"alice secret prompt"}


async def test_failed_unassigned_job_is_not_billed_cu(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
    )
    app = create_app(
        settings,
        start_background_uploader=False,
        start_background_workers=False,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await client.post(
            "/api/auth/login",
            json={"identifier": "admin@example.com", "password": "adminpassword123"},
        )
        admin_id = (await client.get("/api/auth/me")).json()["user"]["id"]
        started = datetime.now(UTC) - timedelta(seconds=90)
        finished = started + timedelta(seconds=90)
        await _insert_job(
            app,
            user_id=admin_id,
            prompt="failed before gpu assign",
            status="failed",
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            created_at=started.isoformat(),
            worker_id=None,
        )
        usage = await client.get("/api/usage")
        assert usage.status_code == 200
        body = usage.json()
        assert body["users"][0]["estimated_cu"] == 0
        assert body["totals"]["estimated_cu"] == 0

"""LoRA preview images, pre-cache, and member isolation around the shared catalog."""

from __future__ import annotations

import asyncio
import base64
import re
from typing import Any

import httpx

from app.colab.gateway import AssignedSession
from app.main import create_app
from tests.conftest import make_png_bytes, make_test_settings
from tests.test_worker_and_jobs_e2e import FakeComfyClient, FakeTunnel, FakeWorkerGateway


class SlowKernelGateway(FakeWorkerGateway):
    def __init__(self, *args: Any, delay: float = 0.2, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.delay = delay
        self.in_flight = 0
        self.max_in_flight = 0

    async def exec_in_kernel(
        self, session: AssignedSession, code: str, *, timeout: float = 600.0
    ) -> str:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
            return await super().exec_in_kernel(session, code, timeout=timeout)
        finally:
            self.in_flight -= 1


def _sample_adc(tag: str) -> dict[str, Any]:
    return {
        "type": "authorized_user",
        "client_id": f"cid-{tag}",
        "client_secret": f"csec-{tag}",
        "refresh_token": f"rtoken-{tag}",
    }


async def _login(client: httpx.AsyncClient, identifier: str, password: str) -> None:
    resp = await client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": password},
    )
    assert resp.status_code == 200


async def _register_member(
    client: httpx.AsyncClient, *, email: str, username: str, password: str
) -> None:
    invite = (await client.post("/api/admin/invites", json={"max_uses": 1})).json()["invite"][
        "code"
    ]
    await client.post("/api/auth/logout")
    registered = await client.post(
        "/api/auth/register",
        json={
            "invite_code": invite,
            "email": email,
            "username": username,
            "password": password,
        },
    )
    assert registered.status_code == 201


async def test_lora_preview_register_list_and_member_isolation(tmp_path) -> None:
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
    preview_png = make_png_bytes(48, 48, color=(210, 90, 70))

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")
        created = await client.post(
            "/api/loras",
            json={
                "name": "Preview Boost",
                "source_type": "hf",
                "source_url": "https://huggingface.co/circlestone-labs/Anima-Official-LoRAs/resolve/main/preview-boost.safetensors",
                "filename": "preview-boost.safetensors",
            },
        )
        assert created.status_code == 201
        lora = created.json()["lora"]
        lora_id = lora["id"]
        assert lora["has_preview"] is False
        assert lora["preview_url"] is None
        assert lora["cache_status"] == "none"
        assert "preview_path" not in lora

        uploaded = await client.post(
            f"/api/loras/{lora_id}/preview",
            content=preview_png,
            headers={"Content-Type": "image/png"},
        )
        assert uploaded.status_code == 200
        stored = uploaded.json()["lora"]
        assert stored["has_preview"] is True
        assert stored["preview_url"] == f"/api/loras/{lora_id}/preview"
        assert "preview_path" not in stored

        listed = (await client.get("/api/loras")).json()["loras"]
        assert listed[0]["preview_url"] == f"/api/loras/{lora_id}/preview"
        preview = await client.get(f"/api/loras/{lora_id}/preview")
        assert preview.status_code == 200
        assert preview.content == preview_png
        assert preview.headers["content-type"].startswith("image/png")

        await _register_member(
            client,
            email="alice@example.com",
            username="alice",
            password="memberpassword123",
        )
        member_list = (await client.get("/api/loras")).json()["loras"]
        assert member_list[0]["id"] == lora_id
        assert member_list[0]["preview_url"] == f"/api/loras/{lora_id}/preview"
        member_preview = await client.get(f"/api/loras/{lora_id}/preview")
        assert member_preview.status_code == 200
        assert member_preview.content == preview_png

        assert (
            await client.post(
                f"/api/loras/{lora_id}/preview",
                content=preview_png,
                headers={"Content-Type": "image/png"},
            )
        ).status_code == 403
        assert (await client.post(f"/api/loras/{lora_id}/precache")).status_code == 403
        assert (await client.delete(f"/api/loras/{lora_id}")).status_code == 403

        await client.post("/api/auth/logout")
        assert (await client.get("/api/loras")).status_code == 401
        assert (await client.get(f"/api/loras/{lora_id}/preview")).status_code == 401


async def test_lora_precache_pending_then_worker_download_and_job_fallback(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
        worker_idle_timeout_seconds=900,
    )
    gw = FakeWorkerGateway(ssh_dir=tmp_path / "data" / "ssh")
    gw.mode_by_token = {"rtoken-ok": "ok"}
    fake_comfy = FakeComfyClient(make_png_bytes(64, 64))

    def make_tunnel(**kw: Any) -> FakeTunnel:
        return FakeTunnel(**kw)

    app = create_app(
        settings,
        colab_gateway=gw,
        comfy_client_factory=lambda _url: fake_comfy,
        tunnel_factory=make_tunnel,
        start_background_uploader=False,
        start_background_workers=False,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")
        created = await client.post(
            "/api/loras",
            json={
                "name": "Precache Boost",
                "source_type": "hf",
                "source_url": "https://huggingface.co/circlestone-labs/Anima-Official-LoRAs/resolve/main/precache-boost.safetensors",
                "filename": "precache-boost.safetensors",
            },
        )
        lora_id = created.json()["lora"]["id"]

        pending = await client.post(f"/api/loras/{lora_id}/precache")
        assert pending.status_code == 200
        assert pending.json()["lora"]["precache"] is True
        assert pending.json()["lora"]["cache_status"] == "pending"
        assert gw.kernel_calls == []

        acc = await client.post(
            "/api/pool/accounts",
            json={"label": "AccOk", "adc_json": _sample_adc("ok"), "priority": 10},
        )
        assert acc.status_code == 201

        job_resp = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "anima",
                "variant": "turbo",
                "prompt": "1girl, precache lantern",
                "lora_ids": [{"id": lora_id, "strength": 0.7}],
                "seed": 42,
            },
        )
        assert job_resp.status_code == 202
        processed = await app.state.worker_manager.process_next_job_once()
        assert processed is True

        listed = (await client.get("/api/loras")).json()["loras"][0]
        assert listed["cache_status"] == "cached"
        assert listed["cached_at"]
        assert len(gw.kernel_calls) == 2
        decoded = base64.b64decode(
            re.search(r'b64decode\("([^"]+)"\)', gw.kernel_calls[1]).group(1)  # type: ignore[union-attr]
        ).decode("utf-8")
        assert "precache-boost.safetensors" in decoded
        job_id = job_resp.json()["job"]["id"]
        job_detail = (await client.get(f"/api/jobs/{job_id}")).json()["job"]
        assert job_detail["status"] == "completed"

        fallback = await client.post(
            "/api/loras",
            json={
                "name": "On Demand",
                "source_type": "hf",
                "source_url": "https://huggingface.co/circlestone-labs/Anima-Official-LoRAs/resolve/main/ondemand.safetensors",
                "filename": "ondemand.safetensors",
            },
        )
        fallback_id = fallback.json()["lora"]["id"]
        job2 = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "anima",
                "variant": "turbo",
                "prompt": "1girl, fallback lantern",
                "lora_ids": [{"id": fallback_id, "strength": 0.6}],
                "seed": 7,
            },
        )
        assert job2.status_code == 202
        assert await app.state.worker_manager.process_next_job_once() is True
        assert len(gw.kernel_calls) == 3
        decoded_fallback = base64.b64decode(
            re.search(r'b64decode\("([^"]+)"\)', gw.kernel_calls[2]).group(1)  # type: ignore[union-attr]
        ).decode("utf-8")
        assert "ondemand.safetensors" in decoded_fallback
        fallback_row = next(
            item
            for item in (await client.get("/api/loras")).json()["loras"]
            if item["id"] == fallback_id
        )
        assert fallback_row["cache_status"] == "none"
        job2_detail = (await client.get(f"/api/jobs/{job2.json()['job']['id']}")).json()["job"]
        assert job2_detail["status"] == "completed"


async def test_lora_precache_returns_immediately_and_skips_error_retries(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
        worker_idle_timeout_seconds=900,
    )
    gw = FakeWorkerGateway(ssh_dir=tmp_path / "data" / "ssh")
    gw.mode_by_token = {"rtoken-ok": "ok"}
    fake_comfy = FakeComfyClient(make_png_bytes(64, 64))

    app = create_app(
        settings,
        colab_gateway=gw,
        comfy_client_factory=lambda _url: fake_comfy,
        tunnel_factory=lambda **kw: FakeTunnel(**kw),
        start_background_uploader=False,
        start_background_workers=False,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")
        created = await client.post(
            "/api/loras",
            json={
                "name": "Idle Precache",
                "source_type": "hf",
                "source_url": "https://huggingface.co/circlestone-labs/Anima-Official-LoRAs/resolve/main/idle-precache.safetensors",
                "filename": "idle-precache.safetensors",
            },
        )
        lora_id = created.json()["lora"]["id"]
        await client.post(
            "/api/pool/accounts",
            json={"label": "AccOk", "adc_json": _sample_adc("ok"), "priority": 10},
        )
        job_resp = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "anima",
                "variant": "turbo",
                "prompt": "1girl, idle worker",
                "seed": 3,
            },
        )
        assert job_resp.status_code == 202
        assert await app.state.worker_manager.process_next_job_once() is True
        await app.state.worker_manager.wait_for_precache()
        kernel_before = len(gw.kernel_calls)

        pending = await client.post(f"/api/loras/{lora_id}/precache")
        assert pending.status_code == 200
        assert pending.json()["lora"]["cache_status"] == "pending"
        await app.state.worker_manager.wait_for_precache()
        listed = (await client.get("/api/loras")).json()["loras"][0]
        assert listed["cache_status"] == "cached"
        assert len(gw.kernel_calls) == kernel_before + 1

        await app.state.db.execute(
            "UPDATE loras SET cache_status = 'error', cache_error = 'sha mismatch' WHERE id = ?",
            (lora_id,),
        )
        kernel_after_error = len(gw.kernel_calls)
        await app.state.worker_manager.heartbeat_and_idle_step()
        await app.state.worker_manager.wait_for_precache()
        errored = (await client.get("/api/loras")).json()["loras"][0]
        assert errored["cache_status"] == "error"
        assert len(gw.kernel_calls) == kernel_after_error

        retry = await client.post(f"/api/loras/{lora_id}/precache")
        assert retry.json()["lora"]["cache_status"] == "pending"
        await app.state.worker_manager.wait_for_precache()
        retried = (await client.get("/api/loras")).json()["loras"][0]
        assert retried["cache_status"] == "cached"


async def test_reconcile_resets_cached_loras_when_last_worker_stops(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
        worker_idle_timeout_seconds=900,
    )
    gw = FakeWorkerGateway(ssh_dir=tmp_path / "data" / "ssh")
    gw.mode_by_token = {"rtoken-ok": "ok"}
    fake_comfy = FakeComfyClient(make_png_bytes(64, 64))

    app = create_app(
        settings,
        colab_gateway=gw,
        comfy_client_factory=lambda _url: fake_comfy,
        tunnel_factory=lambda **kw: FakeTunnel(**kw),
        start_background_uploader=False,
        start_background_workers=False,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")
        created = await client.post(
            "/api/loras",
            json={
                "name": "Stale Cache",
                "source_type": "hf",
                "source_url": "https://huggingface.co/circlestone-labs/Anima-Official-LoRAs/resolve/main/stale-cache.safetensors",
                "filename": "stale-cache.safetensors",
            },
        )
        lora_id = created.json()["lora"]["id"]
        await client.post(f"/api/loras/{lora_id}/precache")
        await client.post(
            "/api/pool/accounts",
            json={"label": "AccOk", "adc_json": _sample_adc("ok"), "priority": 10},
        )
        job_resp = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "anima",
                "variant": "turbo",
                "prompt": "1girl, stale cache",
                "lora_ids": [{"id": lora_id, "strength": 0.7}],
                "seed": 9,
            },
        )
        assert job_resp.status_code == 202
        assert await app.state.worker_manager.process_next_job_once() is True
        listed = (await client.get("/api/loras")).json()["loras"][0]
        assert listed["cache_status"] == "cached"

        await app.state.db.execute("UPDATE workers SET status = 'stopped'")
        app.state.worker_manager._active = None
        await app.state.worker_manager.reset_stale_precache_if_no_worker()
        reset = (await client.get("/api/loras")).json()["loras"][0]
        assert reset["cache_status"] == "pending"


async def test_precache_serializes_kernel_work_and_blocks_idle_teardown(tmp_path) -> None:
    settings = make_test_settings(
        tmp_path,
        auth_mode="local",
        initial_admin_email="admin@example.com",
        initial_admin_password="adminpassword123",
        worker_idle_timeout_seconds=0,
    )
    gw = SlowKernelGateway(ssh_dir=tmp_path / "data" / "ssh", delay=0.25)
    gw.mode_by_token = {"rtoken-ok": "ok"}
    fake_comfy = FakeComfyClient(make_png_bytes(64, 64))

    app = create_app(
        settings,
        colab_gateway=gw,
        comfy_client_factory=lambda _url: fake_comfy,
        tunnel_factory=lambda **kw: FakeTunnel(**kw),
        start_background_uploader=False,
        start_background_workers=False,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")
        created = await client.post(
            "/api/loras",
            json={
                "name": "Serialized Precache",
                "source_type": "hf",
                "source_url": "https://huggingface.co/circlestone-labs/Anima-Official-LoRAs/resolve/main/serialized.safetensors",
                "filename": "serialized.safetensors",
            },
        )
        lora_id = created.json()["lora"]["id"]
        await client.post(
            "/api/pool/accounts",
            json={"label": "AccOk", "adc_json": _sample_adc("ok"), "priority": 10},
        )
        first = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "anima",
                "variant": "turbo",
                "prompt": "1girl, warm worker",
                "seed": 1,
            },
        )
        assert first.status_code == 202
        assert await app.state.worker_manager.process_next_job_once() is True
        await app.state.worker_manager.wait_for_precache()
        gw.max_in_flight = 0

        pending = await client.post(f"/api/loras/{lora_id}/precache")
        assert pending.status_code == 200
        assert pending.json()["lora"]["cache_status"] == "pending"

        await asyncio.sleep(0.05)
        await app.state.worker_manager.heartbeat_and_idle_step()
        assert app.state.worker_manager._active is not None

        second = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "anima",
                "variant": "turbo",
                "prompt": "1girl, queued during precache",
                "seed": 2,
            },
        )
        assert second.status_code == 202
        job_task = asyncio.create_task(app.state.worker_manager.process_next_job_once())
        await app.state.worker_manager.wait_for_precache()
        assert await job_task is True
        assert gw.max_in_flight == 1
        listed = (await client.get("/api/loras")).json()["loras"][0]
        assert listed["cache_status"] == "cached"
        job_detail = (await client.get(f"/api/jobs/{second.json()['job']['id']}")).json()["job"]
        assert job_detail["status"] == "completed"

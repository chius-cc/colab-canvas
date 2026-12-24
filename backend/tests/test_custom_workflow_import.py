"""Administrator custom workflow import, binding, and member write isolation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.main import create_app
from tests.conftest import make_test_settings

FIXTURE_GRAPH = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "tiny_workflow_api.json").read_text(
        encoding="utf-8"
    )
)
TINY_SHA = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def _import_payload(**overrides: object) -> dict:
    payload = {
        "id": "tiny-custom",
        "name": "Tiny Custom",
        "description": "Fixture workflow for import tests",
        "comfyui_commit": "4a4b3409792d499cc36626d76a24fe425f40b5e7",
        "default_gpu": "L4",
        "workflow_api": FIXTURE_GRAPH,
        "bindings": {
            "positive": {"node": "4", "input": "text"},
            "negative": {"node": "5", "input": "text"},
            "width": [{"node": "6", "input": "width"}],
            "height": [{"node": "6", "input": "height"}],
            "batch_size": {"node": "6", "input": "batch_size"},
            "seed": [{"node": "7", "input": "seed"}],
            "steps": [{"node": "7", "input": "steps"}],
            "cfg": [{"node": "7", "input": "cfg"}],
            "sampler_name": [{"node": "7", "input": "sampler_name"}],
            "scheduler": [{"node": "7", "input": "scheduler"}],
            "denoise": [{"node": "7", "input": "denoise"}],
            "filename_prefix": {"node": "9", "input": "filename_prefix"},
            "unet_name": {"node": "1", "input": "unet_name"},
            "lora_model_node": "1",
            "sampler_model": [{"node": "7", "input": "model"}],
            "output_node": "9",
        },
        "variant_id": "default",
        "variant_label": "Tiny Default",
        "steps": 8,
        "cfg": 1.0,
        "sampler_name": "euler",
        "scheduler": "simple",
        "weight": {
            "repo_id": "example/tiny-fixture",
            "repo_path": "tiny-fixture.safetensors",
            "target_path": "diffusion_models/tiny-fixture.safetensors",
            "sha256": TINY_SHA,
            "size_bytes": 128,
        },
    }
    payload.update(overrides)
    return payload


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


async def test_admin_imports_custom_workflow_and_member_cannot_mutate(tmp_path) -> None:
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
        unauth_import = await client.post("/api/workflows/import", json=_import_payload())
        assert unauth_import.status_code == 401

        await _login(client, "admin@example.com", "adminpassword123")

        inspect = await client.post(
            "/api/workflows/inspect",
            json={"workflow_api": FIXTURE_GRAPH},
        )
        assert inspect.status_code == 200
        suggested = inspect.json()["suggested_bindings"]
        assert suggested["positive"] == {"node": "4", "input": "text"}
        assert suggested["seed"] == [{"node": "7", "input": "seed"}]

        created = await client.post("/api/workflows/import", json=_import_payload())
        assert created.status_code == 201
        imported = created.json()["workflow"]
        assert imported["id"] == "tiny-custom"
        assert imported["imported"] is True
        assert imported["default_gpu"] == "L4"

        listed = (await client.get("/api/workflows")).json()["workflows"]
        by_id = {item["id"]: item for item in listed}
        assert "tiny-custom" in by_id
        assert by_id["anima"]["imported"] is False
        assert by_id["tiny-custom"]["imported"] is True

        graph = app.state.workflows.render_prompt_graph(
            workflow_id="tiny-custom",
            variant="default",
            is_admin=True,
            prompt="a paper lantern on a quiet street",
            width=1024,
            height=1024,
            steps=8,
            cfg=1.0,
            sampler_name="euler",
            scheduler="simple",
            seed=7,
        )
        assert graph["4"]["inputs"]["text"] == "a paper lantern on a quiet street"
        assert graph["7"]["inputs"]["seed"] == 7
        assert graph["1"]["inputs"]["unet_name"] == "tiny-fixture.safetensors"

        queued = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "tiny-custom",
                "variant": "default",
                "prompt": "a paper lantern on a quiet street",
                "width": 1024,
                "height": 1024,
                "steps": 8,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "gpu_type": "L4",
            },
        )
        assert queued.status_code == 202
        assert queued.json()["job"]["workflow_id"] == "tiny-custom"
        assert queued.json()["job"]["status"] == "queued"

        reserved = await client.post(
            "/api/workflows/import",
            json=_import_payload(id="anima"),
        )
        assert reserved.status_code == 409

        bad_gpu = await client.post(
            "/api/workflows/import",
            json=_import_payload(id="tiny-other", default_gpu="T4"),
        )
        assert bad_gpu.status_code == 400

        replaced = await client.put(
            "/api/workflows/tiny-custom",
            json=_import_payload(name="Tiny Custom Relabeled"),
        )
        assert replaced.status_code == 200
        assert replaced.json()["workflow"]["name"] == "Tiny Custom Relabeled"

        await _register_member(
            client,
            email="alice@example.com",
            username="alice",
            password="memberpassword123",
        )
        member_list = (await client.get("/api/workflows")).json()["workflows"]
        member_ids = {item["id"] for item in member_list}
        assert "tiny-custom" in member_ids

        member_job = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "tiny-custom",
                "variant": "default",
                "prompt": "alice custom workflow prompt",
                "width": 1024,
                "height": 1024,
                "gpu_type": "L4",
            },
        )
        assert member_job.status_code == 202

        assert (
            await client.post("/api/workflows/inspect", json={"workflow_api": FIXTURE_GRAPH})
        ).status_code == 403
        member_import = await client.post("/api/workflows/import", json=_import_payload())
        assert member_import.status_code == 403
        assert (
            await client.put("/api/workflows/tiny-custom", json=_import_payload())
        ).status_code == 403
        assert (await client.delete("/api/workflows/tiny-custom")).status_code == 403
        assert (await client.delete("/api/workflows/anima")).status_code == 403

        jobs = (await client.get("/api/jobs")).json()["jobs"]
        assert all(job["params"]["prompt"] != "a paper lantern on a quiet street" for job in jobs)

        await client.post("/api/auth/logout")
        await _login(client, "admin@example.com", "adminpassword123")
        builtin_delete = await client.delete("/api/workflows/anima")
        assert builtin_delete.status_code == 403
        deleted = await client.delete("/api/workflows/tiny-custom")
        assert deleted.status_code == 200
        remaining = {
            item["id"] for item in (await client.get("/api/workflows")).json()["workflows"]
        }
        assert "tiny-custom" not in remaining
        assert "anima" in remaining

        usage = await client.get("/api/usage")
        assert usage.status_code == 200
        loras = await client.get("/api/loras")
        assert loras.status_code == 200

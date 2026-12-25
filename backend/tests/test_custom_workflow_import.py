"""Administrator custom workflow import, binding, and member write isolation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.main import create_app
from app.workflows.imported import inspect_graph
from tests.conftest import REPO_ROOT, make_test_settings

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


def test_suggest_bindings_detects_checkpoint_ckpt_name() -> None:
    graph = {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "sdxl.safetensors"},
        },
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["1", 1]}},
        "6": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": 1024, "height": 1024, "batch_size": 1},
        },
        "7": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["4", 0],
                "negative": ["4", 0],
                "latent_image": ["6", 0],
                "seed": 1,
                "steps": 8,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {"images": ["7", 0], "filename_prefix": "x"},
        },
    }
    suggested = inspect_graph(graph)["suggested_bindings"]
    assert suggested["unet_name"] == {"node": "1", "input": "ckpt_name"}


async def test_import_flux2_style_workflow_without_scheduler_binding(tmp_path) -> None:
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
    graph = json.loads((REPO_ROOT / "workflows" / "flux2" / "workflow_api.json").read_text())

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")
        inspect = await client.post("/api/workflows/inspect", json={"workflow_api": graph})
        assert inspect.status_code == 200
        assert inspect.json()["suggested_bindings"]["scheduler"] == []

        created = await client.post(
            "/api/workflows/import",
            json={
                "id": "flux2-custom",
                "name": "Flux2 Custom",
                "comfyui_commit": "908b255d84823bcd8449ce149bdd1ef3706a6490",
                "default_gpu": "L4",
                "workflow_api": graph,
                "bindings": {
                    "positive": {"node": "4", "input": "text"},
                    "negative": {"node": "5", "input": "text"},
                    "width": [
                        {"node": "6", "input": "width"},
                        {"node": "9", "input": "width"},
                    ],
                    "height": [
                        {"node": "6", "input": "height"},
                        {"node": "9", "input": "height"},
                    ],
                    "batch_size": {"node": "6", "input": "batch_size"},
                    "seed": [{"node": "7", "input": "noise_seed"}],
                    "steps": [{"node": "9", "input": "steps"}],
                    "cfg": [{"node": "10", "input": "cfg"}],
                    "sampler_name": [{"node": "8", "input": "sampler_name"}],
                    "scheduler": [],
                    "filename_prefix": {"node": "13", "input": "filename_prefix"},
                    "unet_name": {"node": "1", "input": "unet_name"},
                    "clip_name": {"node": "2", "input": "clip_name"},
                    "vae_name": {"node": "3", "input": "vae_name"},
                    "lora_model_node": "1",
                    "sampler_model": [{"node": "10", "input": "model"}],
                    "output_node": "13",
                },
                "steps": 4,
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "reuse_weights_from": "flux2",
                "shared_weights": [
                    {
                        "repo_id": "example/custom-vae",
                        "revision": "abc1234",
                        "filename": "extra-vae.safetensors",
                        "target_dir": "vae",
                        "sha256": TINY_SHA,
                    }
                ],
            },
        )
        assert created.status_code == 201
        imported = created.json()["workflow"]
        assert imported["id"] == "flux2-custom"
        assert imported["bindings"]["scheduler"] == []
        assert imported["variants"]["default"]["weight"]["repo_id"] == "Comfy-Org/Flux-2-Klein-4B"
        shared_names = {item["target_path"] for item in imported["shared_weights"]}
        assert "vae/flux2-vae.safetensors" in shared_names
        assert "vae/extra-vae.safetensors" in shared_names

        rendered = app.state.workflows.render_prompt_graph(
            workflow_id="flux2-custom",
            variant="default",
            is_admin=True,
            prompt="a quiet courtyard",
            width=1024,
            height=1024,
            steps=4,
            cfg=1.0,
            sampler_name="euler",
            scheduler="simple",
            seed=11,
        )
        assert rendered["8"]["inputs"]["sampler_name"] == "euler"
        assert "scheduler" not in rendered["9"]["inputs"]
        assert rendered["7"]["inputs"]["noise_seed"] == 11


async def _inspect_and_import(
    client: httpx.AsyncClient,
    *,
    workflow_id: str,
    graph: dict,
    commit: str,
    reuse_weights_from: str,
    steps: int,
    cfg: float,
) -> dict:
    inspect = await client.post("/api/workflows/inspect", json={"workflow_api": graph})
    assert inspect.status_code == 200
    suggested = inspect.json()["suggested_bindings"]
    created = await client.post(
        "/api/workflows/import",
        json={
            "id": workflow_id,
            "name": workflow_id,
            "comfyui_commit": commit,
            "default_gpu": "L4",
            "workflow_api": graph,
            "bindings": suggested,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": "euler",
            "scheduler": "simple",
            "reuse_weights_from": reuse_weights_from,
        },
    )
    assert created.status_code == 201, created.text
    return suggested


async def test_default_inspect_and_import_flux2_and_img2img_graphs(tmp_path) -> None:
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
    flux2_graph = json.loads((REPO_ROOT / "workflows" / "flux2" / "workflow_api.json").read_text())
    img2img_graph = json.loads(
        (REPO_ROOT / "workflows" / "img2img" / "workflow_api.json").read_text()
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        await _login(client, "admin@example.com", "adminpassword123")

        flux2_bindings = await _inspect_and_import(
            client,
            workflow_id="flux2-inspected",
            graph=flux2_graph,
            commit="908b255d84823bcd8449ce149bdd1ef3706a6490",
            reuse_weights_from="flux2",
            steps=4,
            cfg=1.0,
        )
        assert {"node": "7", "input": "noise_seed"} in flux2_bindings["seed"]
        assert {"node": "9", "input": "steps"} in flux2_bindings["steps"]
        assert {"node": "10", "input": "cfg"} in flux2_bindings["cfg"]
        assert {"node": "8", "input": "sampler_name"} in flux2_bindings["sampler_name"]
        assert flux2_bindings["scheduler"] == []
        assert {"node": "6", "input": "width"} in flux2_bindings["width"]
        assert {"node": "9", "input": "width"} in flux2_bindings["width"]
        assert {"node": "6", "input": "height"} in flux2_bindings["height"]
        assert {"node": "9", "input": "height"} in flux2_bindings["height"]

        img_bindings = await _inspect_and_import(
            client,
            workflow_id="img2img-inspected",
            graph=img2img_graph,
            commit="4a4b3409792d499cc36626d76a24fe425f40b5e7",
            reuse_weights_from="img2img",
            steps=10,
            cfg=1.0,
        )
        assert {"node": "5", "input": "width"} in img_bindings["width"]
        assert {"node": "5", "input": "height"} in img_bindings["height"]
        assert img_bindings["source_image"] == {"node": "4", "input": "image"}

        flux_rendered = app.state.workflows.render_prompt_graph(
            workflow_id="flux2-inspected",
            variant="default",
            is_admin=True,
            prompt="a quiet courtyard",
            width=832,
            height=1216,
            steps=4,
            cfg=1.0,
            sampler_name="euler",
            scheduler="simple",
            seed=11,
        )
        assert flux_rendered["6"]["inputs"]["width"] == 832
        assert flux_rendered["9"]["inputs"]["width"] == 832
        assert flux_rendered["7"]["inputs"]["noise_seed"] == 11
        assert flux_rendered["9"]["inputs"]["steps"] == 4
        assert flux_rendered["10"]["inputs"]["cfg"] == 1.0

        img_rendered = app.state.workflows.render_prompt_graph(
            workflow_id="img2img-inspected",
            variant="default",
            is_admin=True,
            prompt="watercolor study",
            width=896,
            height=1152,
            steps=10,
            cfg=1.0,
            sampler_name="euler",
            scheduler="simple",
            seed=5,
            denoise=0.55,
            source_image_name="source.png",
        )
        assert img_rendered["5"]["inputs"]["width"] == 896
        assert img_rendered["5"]["inputs"]["height"] == 1152
        assert img_rendered["4"]["inputs"]["image"] == "source.png"

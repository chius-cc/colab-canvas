"""Workflow pack loading, pinned weights, graph bindings, and img2img source isolation."""

from __future__ import annotations

import importlib.util

import pytest
from fastapi import HTTPException

from app.main import create_app
from app.worker.manager import _ENSURE_FILES_TIMEOUT_MIN, weight_sync_timeout_seconds
from app.workflows.registry import WorkflowRegistry, variant_weights
from tests.conftest import REPO_ROOT, make_png_bytes, make_test_settings

PACK_IDS = ("anima", "z-image-turbo", "flux2", "qwen-image", "hires-fix", "img2img")
NEW_PACK_IDS = ("z-image-turbo", "flux2", "qwen-image", "hires-fix", "img2img")


def test_registry_loads_all_phase2_packs() -> None:
    registry = WorkflowRegistry(REPO_ROOT / "workflows")
    listed = registry.list_for_user(is_admin=True)
    by_id = {item["id"]: item for item in listed}
    assert set(by_id) >= set(PACK_IDS)

    for pack_id in PACK_IDS:
        manifest = registry.get(pack_id).manifest
        assert manifest.default_gpu in {"L4", "A100", "G4"}
        assert manifest.default_gpu != "T4"
        assert manifest.comfyui_commit
        assert manifest.variants
        for variant in manifest.variants.values():
            weights = [variant.weight, *variant.extra_weights, *manifest.shared_weights]
            for weight in weights:
                assert weight.repo_id
                assert weight.repo_path
                assert weight.sha256
                assert len(weight.sha256) == 64
                assert weight.size_bytes > 0
        if pack_id in NEW_PACK_IDS and pack_id not in {"hires-fix", "img2img"}:
            for variant in manifest.variants.values():
                assert variant.weight.revision
                for extra in variant.extra_weights:
                    assert extra.revision
            for shared in manifest.shared_weights:
                assert shared.revision


def test_new_pack_graphs_render_with_bindings() -> None:
    registry = WorkflowRegistry(REPO_ROOT / "workflows")

    z_graph = registry.render_prompt_graph(
        workflow_id="z-image-turbo",
        variant="int8",
        is_admin=False,
        prompt="a paper crane on a wooden desk",
        width=1024,
        height=1024,
    )
    assert z_graph["1"]["inputs"]["unet_name"] == "z_image_turbo_int8_convrot.safetensors"
    assert z_graph["2"]["inputs"]["clip_name"] == "qwen_3_4b_fp8_mixed.safetensors"
    assert z_graph["5"]["inputs"]["text"] == "a paper crane on a wooden desk"
    assert z_graph["8"]["inputs"]["sampler_name"] == "res_multistep"

    flux_graph = registry.render_prompt_graph(
        workflow_id="flux2",
        variant="klein",
        is_admin=False,
        prompt="hedgehog in a party hat",
        steps=4,
        cfg=1.0,
        sampler_name="euler",
        scheduler="simple",
    )
    assert flux_graph["1"]["inputs"]["unet_name"] == "flux-2-klein-4b.safetensors"
    assert flux_graph["7"]["inputs"]["noise_seed"] == 42
    assert flux_graph["10"]["inputs"]["cfg"] == 1.0

    qwen_graph = registry.render_prompt_graph(
        workflow_id="qwen-image",
        variant="fp8",
        is_admin=False,
        prompt="neon Hong Kong street",
        width=1328,
        height=1328,
        steps=20,
        cfg=4.0,
        sampler_name="euler",
        scheduler="simple",
    )
    assert qwen_graph["1"]["inputs"]["unet_name"] == "qwen_image_fp8_e4m3fn.safetensors"
    assert qwen_graph["7"]["inputs"]["width"] == 1328

    hires_graph = registry.render_prompt_graph(
        workflow_id="hires-fix",
        variant="turbo",
        is_admin=False,
        prompt="1girl, sunlit train station",
        hires_scale=1.5,
        hires_denoise=0.4,
        hires_steps=8,
    )
    assert hires_graph["8"]["inputs"]["scale_by"] == 1.5
    assert hires_graph["9"]["inputs"]["denoise"] == 0.4
    assert hires_graph["11"]["inputs"]["filename_prefix"] == "colab_canvas"

    with pytest.raises(HTTPException) as missing_source:
        registry.render_prompt_graph(
            workflow_id="img2img",
            variant="turbo",
            is_admin=False,
            prompt="make it watercolor",
        )
    assert missing_source.value.status_code == 400

    img_graph = registry.render_prompt_graph(
        workflow_id="img2img",
        variant="turbo",
        is_admin=False,
        prompt="make it watercolor",
        denoise=0.55,
        source_image_name="source.png",
    )
    assert img_graph["4"]["inputs"]["image"] == "source.png"
    assert img_graph["9"]["inputs"]["denoise"] == 0.55


async def test_img2img_upload_isolation_and_submit_guards(tmp_path) -> None:
    import httpx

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
        invite = (await client.post("/api/admin/invites", json={"max_uses": 2})).json()["invite"][
            "code"
        ]
        await client.post("/api/auth/logout")

        await client.post(
            "/api/auth/register",
            json={
                "invite_code": invite,
                "email": "alice@example.com",
                "username": "alice",
                "password": "memberpassword123",
            },
        )
        upload = await client.post(
            "/api/uploads",
            content=make_png_bytes(),
            headers={"Content-Type": "image/png"},
        )
        assert upload.status_code == 201
        alice_upload_id = upload.json()["upload"]["id"]

        missing = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "img2img",
                "variant": "turbo",
                "prompt": "watercolor study",
            },
        )
        assert missing.status_code == 400

        ok = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "img2img",
                "variant": "turbo",
                "prompt": "watercolor study",
                "source_upload_id": alice_upload_id,
                "denoise": 0.55,
            },
        )
        assert ok.status_code == 202

        await client.post("/api/auth/logout")
        await client.post(
            "/api/auth/register",
            json={
                "invite_code": invite,
                "email": "bob@example.com",
                "username": "bob",
                "password": "memberpassword123",
            },
        )
        stolen_read = await client.get(f"/api/uploads/{alice_upload_id}")
        assert stolen_read.status_code == 403
        stolen_job = await client.post(
            "/api/jobs",
            json={
                "workflow_id": "img2img",
                "variant": "turbo",
                "prompt": "steal source",
                "source_upload_id": alice_upload_id,
            },
        )
        assert stolen_job.status_code == 403

        forged = await client.post(
            "/api/uploads",
            content=b"not-an-image-payload",
            headers={"Content-Type": "image/png"},
        )
        assert forged.status_code in {400, 415}


def test_qwen_hot_switch_timeout_and_stage_cleanup() -> None:
    registry = WorkflowRegistry(REPO_ROOT / "workflows")
    manifest = registry.get("qwen-image").manifest
    variant = manifest.variants[manifest.default_variant]
    total = sum(weight.size_bytes for weight in variant_weights(manifest, variant))
    timeout = weight_sync_timeout_seconds(total, minimum=_ENSURE_FILES_TIMEOUT_MIN)
    assert total >= 30_000_000_000
    assert timeout >= 900.0

    spec = importlib.util.spec_from_file_location(
        "colab_canvas_vm_bootstrap", REPO_ROOT / "scripts" / "vm_bootstrap.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ensure_code = module.render_ensure_files_code(
        [
            {
                "source_type": "hf_repo",
                "repo_id": "Comfy-Org/Qwen-Image_ComfyUI",
                "repo_path": "split_files/vae/qwen_image_vae.safetensors",
                "target_path": "vae/qwen_image_vae.safetensors",
                "sha256": "a" * 64,
            }
        ]
    )
    boot_code = module.render_bootstrap_code(
        {"comfyui_commit": manifest.comfyui_commit, "weights": []},
        "print('watchdog')\n",
    )
    assert "shutil.rmtree(STAGE_DIR, ignore_errors=True)" in ensure_code
    assert "shutil.rmtree(STAGE_DIR, ignore_errors=True)" in boot_code

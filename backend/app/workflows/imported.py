"""Validate, inspect, and persist administrator-imported workflow packs."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException, status
from pydantic import BaseModel, Field

from app.auth.service import ALLOWED_GPU_CHOICES
from app.workflows.registry import (
    GraphBindings,
    NodeBinding,
    ParamBounds,
    ResolutionPreset,
    VariantDefaults,
    VariantSpec,
    WeightSpec,
    WorkflowManifest,
    WorkflowRegistry,
)

WORKFLOW_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_GRAPH_BYTES = 1_000_000
MAX_NODES = 400

DEFAULT_BOUNDS = ParamBounds(
    allowed_samplers=["euler", "euler_ancestral", "er_sde", "dpmpp_2m_sde_gpu"],
    allowed_schedulers=["simple", "normal", "karras"],
)
DEFAULT_PRESETS = [
    ResolutionPreset(id="square", label="1:1 (1024x1024)", width=1024, height=1024),
    ResolutionPreset(id="portrait_std", label="3:4 Portrait (896x1152)", width=896, height=1152),
    ResolutionPreset(id="landscape_std", label="4:3 Landscape (1152x896)", width=1152, height=896),
]


class ImportBindings(BaseModel):
    positive: NodeBinding
    negative: NodeBinding | None = None
    width: list[NodeBinding] = Field(default_factory=list)
    height: list[NodeBinding] = Field(default_factory=list)
    batch_size: NodeBinding | None = None
    seed: list[NodeBinding] = Field(default_factory=list)
    steps: list[NodeBinding] = Field(default_factory=list)
    cfg: list[NodeBinding] = Field(default_factory=list)
    sampler_name: list[NodeBinding] = Field(default_factory=list)
    scheduler: list[NodeBinding] = Field(default_factory=list)
    denoise: list[NodeBinding] = Field(default_factory=list)
    filename_prefix: NodeBinding | None = None
    unet_name: NodeBinding | None = None
    clip_name: NodeBinding | None = None
    vae_name: NodeBinding | None = None
    source_image: NodeBinding | None = None
    hires_scale: NodeBinding | None = None
    hires_denoise: list[NodeBinding] = Field(default_factory=list)
    hires_steps: list[NodeBinding] = Field(default_factory=list)
    lora_model_node: str = "1"
    lora_model_output: int = 0
    sampler_model: list[NodeBinding] = Field(default_factory=list)
    output_node: str = "9"


class ImportWeightInput(BaseModel):
    repo_id: str
    revision: str | None = None
    sha256: str
    repo_path: str | None = None
    filename: str | None = None
    target_path: str | None = None
    target_dir: str | None = None
    size_bytes: int | None = Field(default=None, ge=1)


class ImportWorkflowRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=48)
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    comfyui_commit: str = Field(..., min_length=7, max_length=40)
    default_gpu: str = "L4"
    prompt_hint: str = Field(default="", max_length=500)
    supports_loras: bool = True
    max_loras: int = Field(default=4, ge=0, le=8)
    workflow_api: dict[str, Any]
    bindings: ImportBindings
    variant_id: str = Field(default="default", min_length=1, max_length=48)
    variant_label: str = Field(default="Default", min_length=1, max_length=120)
    steps: int = Field(default=20, ge=1, le=60)
    cfg: float = Field(default=7.0, ge=1.0, le=12.0)
    sampler_name: str = "euler"
    scheduler: str = "normal"
    negative_prompt: str = Field(default="", max_length=4000)
    weight: WeightSpec | ImportWeightInput | None = None
    shared_weights: list[WeightSpec | ImportWeightInput] = Field(default_factory=list)
    reuse_weights_from: str | None = None
    replace: bool = False


def _http_error(detail: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


def validate_workflow_id(workflow_id: str) -> str:
    cleaned = workflow_id.strip()
    if not WORKFLOW_ID_RE.fullmatch(cleaned):
        raise _http_error(
            "Workflow id must start with a letter and use lowercase letters, digits, '_' or '-'"
        )
    return cleaned


def validate_graph(graph: Any) -> dict[str, Any]:
    if not isinstance(graph, dict) or not graph:
        raise _http_error("workflow_api.json must be a non-empty object of ComfyUI nodes")
    encoded = json.dumps(graph, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_GRAPH_BYTES:
        raise _http_error("workflow_api.json exceeds the 1 MB import limit")
    if len(graph) > MAX_NODES:
        raise _http_error(f"workflow_api.json may contain at most {MAX_NODES} nodes")
    cleaned: dict[str, Any] = {}
    for node_id, node in graph.items():
        if not isinstance(node_id, str) or not node_id.strip():
            raise _http_error("Every workflow node id must be a non-empty string")
        if not isinstance(node, dict):
            raise _http_error(f"Node '{node_id}' must be an object")
        class_type = node.get("class_type")
        inputs = node.get("inputs")
        if not isinstance(class_type, str) or not class_type.strip():
            raise _http_error(f"Node '{node_id}' is missing class_type")
        if not isinstance(inputs, dict):
            raise _http_error(f"Node '{node_id}' is missing an inputs object")
        cleaned[str(node_id)] = node
    return cleaned


def _scalar_input_names(node: dict[str, Any]) -> list[str]:
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return []
    names: list[str] = []
    for key, value in inputs.items():
        if isinstance(value, list):
            continue
        names.append(str(key))
    return names


def inspect_graph(graph: dict[str, Any]) -> dict[str, Any]:
    validated = validate_graph(graph)
    nodes = []
    for node_id, node in validated.items():
        nodes.append(
            {
                "id": node_id,
                "class_type": str(node.get("class_type") or ""),
                "inputs": _scalar_input_names(node),
            }
        )
    return {"nodes": nodes, "suggested_bindings": suggest_bindings(validated)}


def _first_node(graph: dict[str, Any], class_types: set[str]) -> str | None:
    for node_id, node in graph.items():
        if str(node.get("class_type") or "") in class_types:
            return node_id
    return None


def _nodes_of(graph: dict[str, Any], class_types: set[str]) -> list[str]:
    return [
        node_id
        for node_id, node in graph.items()
        if str(node.get("class_type") or "") in class_types
    ]


def _has_input(graph: dict[str, Any], node_id: str | None, input_name: str) -> bool:
    if node_id is None:
        return False
    node = graph.get(node_id)
    if not isinstance(node, dict):
        return False
    inputs = node.get("inputs")
    return isinstance(inputs, dict) and input_name in inputs


def _scalar_bindings(graph: dict[str, Any], input_names: set[str]) -> list[NodeBinding]:
    found: list[NodeBinding] = []
    for node_id, node in graph.items():
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for input_name in input_names:
            value = inputs.get(input_name)
            if input_name in inputs and not isinstance(value, list):
                found.append(NodeBinding(node=node_id, input=input_name))
    return found


def _model_bindings(graph: dict[str, Any]) -> list[NodeBinding]:
    preferred = (
        "CFGGuider",
        "KSampler",
        "KSamplerAdvanced",
        "SamplerCustom",
        "SamplerCustomAdvanced",
    )
    found: list[NodeBinding] = []
    for class_type in preferred:
        for node_id in _nodes_of(graph, {class_type}):
            if _has_input(graph, node_id, "model"):
                found.append(NodeBinding(node=node_id, input="model"))
    return found


def suggest_bindings(graph: dict[str, Any]) -> dict[str, Any]:
    encode_nodes = _nodes_of(graph, {"CLIPTextEncode", "CLIPTextEncodeFlux"})
    positive = encode_nodes[0] if encode_nodes else None
    negative = encode_nodes[1] if len(encode_nodes) > 1 else None
    latent = _first_node(
        graph,
        {
            "EmptyLatentImage",
            "EmptySD3LatentImage",
            "EmptyFlux2LatentImage",
            "ImageScale",
        },
    )
    unet = _first_node(graph, {"UNETLoader", "UnetLoaderGGUF", "CheckpointLoaderSimple"})
    clip = _first_node(graph, {"CLIPLoader", "DualCLIPLoader", "CheckpointLoaderSimple"})
    vae = _first_node(graph, {"VAELoader", "CheckpointLoaderSimple"})
    save = _first_node(graph, {"SaveImage", "SaveImageWebsocket"})
    load_image = _first_node(graph, {"LoadImage"})
    width = _scalar_bindings(graph, {"width"})
    height = _scalar_bindings(graph, {"height"})
    batch_nodes = _scalar_bindings(graph, {"batch_size"})

    suggested = ImportBindings(
        positive=NodeBinding(node=positive or "4", input="text"),
        negative=NodeBinding(node=negative, input="text") if negative else None,
        width=width,
        height=height,
        batch_size=(
            batch_nodes[0]
            if batch_nodes
            else (
                NodeBinding(node=latent, input="batch_size")
                if _has_input(graph, latent, "batch_size")
                else None
            )
        ),
        seed=_scalar_bindings(graph, {"seed", "noise_seed"}),
        steps=_scalar_bindings(graph, {"steps"}),
        cfg=_scalar_bindings(graph, {"cfg"}),
        sampler_name=_scalar_bindings(graph, {"sampler_name"}),
        scheduler=_scalar_bindings(graph, {"scheduler"}),
        denoise=_scalar_bindings(graph, {"denoise"}),
        filename_prefix=NodeBinding(node=save, input="filename_prefix")
        if _has_input(graph, save, "filename_prefix")
        else None,
        unet_name=NodeBinding(node=unet, input="unet_name")
        if _has_input(graph, unet, "unet_name")
        else (
            NodeBinding(node=unet, input="ckpt_name")
            if _has_input(graph, unet, "ckpt_name")
            else None
        ),
        clip_name=NodeBinding(node=clip, input="clip_name")
        if _has_input(graph, clip, "clip_name")
        else None,
        vae_name=NodeBinding(node=vae, input="vae_name")
        if _has_input(graph, vae, "vae_name")
        else None,
        source_image=NodeBinding(node=load_image, input="image")
        if _has_input(graph, load_image, "image")
        else None,
        lora_model_node=unet or "1",
        sampler_model=_model_bindings(graph),
        output_node=save or "9",
    )
    return suggested.model_dump()


def _require_binding_target(
    graph: dict[str, Any],
    binding: NodeBinding | None,
    label: str,
    *,
    allow_connected: bool = False,
) -> None:
    if binding is None:
        return
    node = graph.get(binding.node)
    if not isinstance(node, dict):
        raise _http_error(f"Binding '{label}' refers to missing node '{binding.node}'")
    inputs = node.get("inputs")
    if not isinstance(inputs, dict) or binding.input not in inputs:
        raise _http_error(
            f"Binding '{label}' refers to missing input '{binding.input}' on node '{binding.node}'"
        )
    if not allow_connected and isinstance(inputs[binding.input], list):
        raise _http_error(
            "Binding "
            f"'{label}' cannot target connected input '{binding.input}' "
            f"on node '{binding.node}'"
        )


def validate_bindings(graph: dict[str, Any], bindings: ImportBindings) -> None:
    if not bindings.width or not bindings.height:
        raise _http_error("Bindings must include width and height")
    if not bindings.seed or not bindings.steps or not bindings.cfg:
        raise _http_error("Bindings must include seed, steps, and cfg")
    _require_binding_target(graph, bindings.positive, "positive")
    _require_binding_target(graph, bindings.negative, "negative")
    _require_binding_target(graph, bindings.batch_size, "batch_size")
    _require_binding_target(graph, bindings.filename_prefix, "filename_prefix")
    _require_binding_target(graph, bindings.unet_name, "unet_name")
    _require_binding_target(graph, bindings.clip_name, "clip_name")
    _require_binding_target(graph, bindings.vae_name, "vae_name")
    _require_binding_target(graph, bindings.source_image, "source_image")
    _require_binding_target(graph, bindings.hires_scale, "hires_scale")
    for label, items in (
        ("width", bindings.width),
        ("height", bindings.height),
        ("seed", bindings.seed),
        ("steps", bindings.steps),
        ("cfg", bindings.cfg),
        ("sampler_name", bindings.sampler_name),
        ("scheduler", bindings.scheduler),
        ("denoise", bindings.denoise),
        ("hires_denoise", bindings.hires_denoise),
        ("hires_steps", bindings.hires_steps),
    ):
        for binding in items:
            _require_binding_target(graph, binding, label)
    for binding in bindings.sampler_model:
        _require_binding_target(graph, binding, "sampler_model", allow_connected=True)
    if bindings.lora_model_node not in graph:
        raise _http_error(f"LoRA model node '{bindings.lora_model_node}' is missing from the graph")
    if bindings.output_node not in graph:
        raise _http_error(f"Output node '{bindings.output_node}' is missing from the graph")


def _normalize_weight(
    raw: WeightSpec | ImportWeightInput | dict[str, Any] | None,
) -> WeightSpec | None:
    if raw is None:
        return None
    data = raw.model_dump() if isinstance(raw, BaseModel) else dict(raw)
    filename = str(data.get("filename") or data.get("repo_path") or "").strip()
    repo_path = str(data.get("repo_path") or data.get("filename") or "").strip()
    target_dir = str(data.get("target_dir") or "").strip().strip("/")
    target_path = str(data.get("target_path") or "").strip()
    if not target_path:
        leaf = Path(filename).name
        target_path = f"{target_dir}/{leaf}" if target_dir else leaf
    size_bytes = int(data.get("size_bytes") or 1)
    weight = WeightSpec(
        repo_id=str(data.get("repo_id") or "").strip(),
        repo_path=repo_path,
        target_path=target_path,
        sha256=str(data.get("sha256") or "").strip().lower(),
        size_bytes=size_bytes,
        revision=(str(data["revision"]).strip() if data.get("revision") else None),
    )
    if not SHA256_RE.fullmatch(weight.sha256):
        raise _http_error("Weight sha256 must be a 64-character hex digest")
    if weight.size_bytes <= 0:
        raise _http_error("Weight size_bytes must be positive")
    if not weight.repo_id or not weight.repo_path or not weight.target_path:
        raise _http_error(
            "Weight repo_id, filename/repo_path, and target_dir/target_path are required"
        )
    if ".." in weight.target_path or weight.target_path.startswith("/"):
        raise _http_error("Weight target_path must be a relative path inside the models directory")
    return weight


def _filename_for_dir(weights: list[WeightSpec], prefixes: tuple[str, ...]) -> str | None:
    for weight in weights:
        path = weight.target_path.replace("\\", "/")
        if path.startswith(prefixes):
            return Path(path).name
    return None


def resolve_import_weights(
    body: ImportWorkflowRequest,
    registry: WorkflowRegistry | None = None,
) -> tuple[WeightSpec | None, list[WeightSpec], str | None, str | None]:
    weight = _normalize_weight(body.weight)
    shared = [_normalize_weight(item) for item in body.shared_weights]
    shared_weights = [item for item in shared if item is not None]
    clip_filename = _filename_for_dir(shared_weights, ("text_encoders/", "clip/"))
    vae_filename = _filename_for_dir(shared_weights, ("vae/",))
    reuse_id = (body.reuse_weights_from or "").strip()
    if reuse_id:
        if registry is None:
            raise _http_error("reuse_weights_from requires a workflow registry")
        try:
            source = registry.get(reuse_id).manifest
        except HTTPException as exc:
            raise _http_error(f"Unknown workflow pack '{reuse_id}' for weight reuse") from exc
        variant = source.variants[source.default_variant]
        if weight is None:
            weight = variant.weight
        reused_shared = [*source.shared_weights, *variant.extra_weights]
        shared_weights = [*reused_shared, *shared_weights]
        clip_filename = variant.clip_filename or clip_filename
        vae_filename = variant.vae_filename or vae_filename
    return weight, shared_weights, clip_filename, vae_filename


def build_manifest(
    body: ImportWorkflowRequest,
    registry: WorkflowRegistry | None = None,
) -> WorkflowManifest:
    workflow_id = validate_workflow_id(body.id)
    commit = body.comfyui_commit.strip().lower()
    if not COMMIT_RE.fullmatch(commit):
        raise _http_error("comfyui_commit must be a 7-40 character git hex SHA")
    gpu = body.default_gpu.strip().upper()
    if gpu not in ALLOWED_GPU_CHOICES:
        raise _http_error(f"default_gpu must be one of {', '.join(ALLOWED_GPU_CHOICES)}")
    variant_id = body.variant_id.strip()
    if not re.fullmatch(r"^[a-z][a-z0-9_-]{0,47}$", variant_id):
        raise _http_error("variant_id must be a lowercase identifier")
    sampler = body.sampler_name.strip()
    scheduler = body.scheduler.strip()
    if sampler not in DEFAULT_BOUNDS.allowed_samplers:
        raise _http_error(f"Unsupported sampler '{sampler}'")
    if scheduler not in DEFAULT_BOUNDS.allowed_schedulers:
        raise _http_error(f"Unsupported scheduler '{scheduler}'")
    weight, shared_weights, clip_filename, vae_filename = resolve_import_weights(body, registry)
    graph = validate_graph(body.workflow_api)
    validate_bindings(graph, body.bindings)
    bindings = GraphBindings(
        unet_name=body.bindings.unet_name,
        clip_name=body.bindings.clip_name,
        vae_name=body.bindings.vae_name,
        positive=body.bindings.positive,
        negative=body.bindings.negative,
        width=body.bindings.width,
        height=body.bindings.height,
        batch_size=body.bindings.batch_size,
        seed=body.bindings.seed,
        steps=body.bindings.steps,
        cfg=body.bindings.cfg,
        sampler_name=body.bindings.sampler_name,
        scheduler=body.bindings.scheduler,
        denoise=body.bindings.denoise,
        filename_prefix=body.bindings.filename_prefix,
        source_image=body.bindings.source_image,
        hires_scale=body.bindings.hires_scale,
        hires_denoise=body.bindings.hires_denoise,
        hires_steps=body.bindings.hires_steps,
        lora_model_node=body.bindings.lora_model_node,
        lora_model_output=body.bindings.lora_model_output,
        sampler_model=body.bindings.sampler_model,
        output_node=body.bindings.output_node,
    )
    return WorkflowManifest(
        id=workflow_id,
        name=body.name.strip(),
        description=body.description.strip(),
        comfyui_commit=commit,
        default_gpu=gpu,
        prompt_hint=body.prompt_hint.strip(),
        supports_loras=body.supports_loras,
        max_loras=body.max_loras,
        requires_source_image=body.bindings.source_image is not None,
        supports_denoise=bool(body.bindings.denoise),
        supports_hires=body.bindings.hires_scale is not None,
        shared_weights=shared_weights,
        default_variant=variant_id,
        variants={
            variant_id: VariantSpec(
                label=body.variant_label.strip(),
                description=body.description.strip(),
                admin_only=False,
                weight=weight,
                clip_filename=clip_filename,
                vae_filename=vae_filename,
                defaults=VariantDefaults(
                    steps=body.steps,
                    cfg=body.cfg,
                    sampler_name=sampler,
                    scheduler=scheduler,
                    negative_prompt=body.negative_prompt,
                ),
            )
        },
        resolution_presets=DEFAULT_PRESETS,
        bounds=DEFAULT_BOUNDS,
        bindings=bindings,
    )


def imported_pack_dir(registry: WorkflowRegistry, workflow_id: str) -> Path:
    if registry.imported_dir is None:
        raise _http_error(
            "Imported workflow storage is not configured",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    return registry.imported_dir / workflow_id


def save_imported_workflow(
    registry: WorkflowRegistry,
    body: ImportWorkflowRequest,
    *,
    replace: bool,
) -> dict[str, Any]:
    manifest = build_manifest(body, registry)
    graph = validate_graph(body.workflow_api)
    if manifest.id in registry.builtin_ids():
        raise _http_error(
            f"Workflow id '{manifest.id}' is reserved by a built-in pack",
            status.HTTP_409_CONFLICT,
        )
    exists = manifest.id in registry._workflows
    if exists and not registry.is_imported(manifest.id):
        raise _http_error(
            f"Workflow id '{manifest.id}' is reserved by a built-in pack",
            status.HTTP_409_CONFLICT,
        )
    if exists and not replace:
        raise _http_error(
            f"Imported workflow '{manifest.id}' already exists",
            status.HTTP_409_CONFLICT,
        )
    if replace and not exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Imported workflow '{manifest.id}' not found",
        )
    pack_dir = imported_pack_dir(registry, manifest.id)
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "workflow_api.json").write_text(
        json.dumps(graph, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    dumped = manifest.model_dump()
    (pack_dir / "manifest.yaml").write_text(
        yaml.safe_dump(dumped, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    registry.reload()
    listed = {item["id"]: item for item in registry.list_for_user(is_admin=True)}
    return listed[manifest.id]


def delete_imported_workflow(registry: WorkflowRegistry, workflow_id: str) -> None:
    cleaned = validate_workflow_id(workflow_id)
    if cleaned in registry.builtin_ids() or (
        cleaned in registry._workflows and not registry.is_imported(cleaned)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Built-in workflow packs cannot be deleted",
        )
    if not registry.is_imported(cleaned):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Imported workflow '{cleaned}' not found",
        )
    pack_dir = imported_pack_dir(registry, cleaned)
    if pack_dir.exists():
        shutil.rmtree(pack_dir)
    registry.reload()

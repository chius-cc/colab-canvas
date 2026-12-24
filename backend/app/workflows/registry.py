"""Loads declarative workflow packs and renders patched ComfyUI API graphs."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException, status
from pydantic import BaseModel, Field


class WeightSpec(BaseModel):
    repo_id: str
    repo_path: str
    target_path: str
    sha256: str
    size_bytes: int
    revision: str | None = None


class VariantDefaults(BaseModel):
    steps: int
    cfg: float
    sampler_name: str
    scheduler: str
    positive_prefix: str = ""
    negative_prompt: str = ""
    denoise: float = 1.0
    hires_scale: float = 1.5
    hires_denoise: float = 0.45
    hires_steps: int | None = None


class VariantSpec(BaseModel):
    label: str
    description: str = ""
    admin_only: bool = False
    weight: WeightSpec | None = None
    extra_weights: list[WeightSpec] = Field(default_factory=list)
    clip_filename: str | None = None
    vae_filename: str | None = None
    defaults: VariantDefaults


class ResolutionPreset(BaseModel):
    id: str
    label: str
    width: int
    height: int


class ParamBounds(BaseModel):
    min_dimension: int = 512
    max_dimension: int = 1536
    dimension_step: int = 64
    min_steps: int = 1
    max_steps: int = 60
    min_cfg: float = 1.0
    max_cfg: float = 12.0
    max_batch_size: int = 4
    min_denoise: float = 0.05
    max_denoise: float = 1.0
    min_hires_scale: float = 1.0
    max_hires_scale: float = 2.0
    allowed_samplers: list[str]
    allowed_schedulers: list[str]


class NodeBinding(BaseModel):
    node: str
    input: str


class GraphBindings(BaseModel):
    unet_name: NodeBinding | None = NodeBinding(node="1", input="unet_name")
    clip_name: NodeBinding | None = None
    vae_name: NodeBinding | None = None
    positive: NodeBinding | None = NodeBinding(node="4", input="text")
    negative: NodeBinding | None = NodeBinding(node="5", input="text")
    width: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="6", input="width")]
    )
    height: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="6", input="height")]
    )
    batch_size: NodeBinding | None = NodeBinding(node="6", input="batch_size")
    seed: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="7", input="seed")]
    )
    steps: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="7", input="steps")]
    )
    cfg: list[NodeBinding] = Field(default_factory=lambda: [NodeBinding(node="7", input="cfg")])
    sampler_name: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="7", input="sampler_name")]
    )
    scheduler: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="7", input="scheduler")]
    )
    denoise: list[NodeBinding] = Field(default_factory=list)
    filename_prefix: NodeBinding | None = NodeBinding(node="9", input="filename_prefix")
    source_image: NodeBinding | None = None
    hires_scale: NodeBinding | None = None
    hires_denoise: list[NodeBinding] = Field(default_factory=list)
    hires_steps: list[NodeBinding] = Field(default_factory=list)
    lora_model_node: str = "1"
    lora_model_output: int = 0
    sampler_model: list[NodeBinding] = Field(
        default_factory=lambda: [NodeBinding(node="7", input="model")]
    )
    output_node: str = "9"


class WorkflowManifest(BaseModel):
    id: str
    name: str
    description: str = ""
    comfyui_commit: str
    default_gpu: str = "L4"
    prompt_hint: str = ""
    supports_loras: bool = True
    max_loras: int = 4
    requires_source_image: bool = False
    supports_denoise: bool = False
    supports_hires: bool = False
    shared_weights: list[WeightSpec] = Field(default_factory=list)
    default_variant: str
    variants: dict[str, VariantSpec]
    resolution_presets: list[ResolutionPreset] = Field(default_factory=list)
    bounds: ParamBounds
    bindings: GraphBindings = Field(default_factory=GraphBindings)


class LoraSelection(BaseModel):
    filename: str
    strength: float = Field(default=0.8, ge=-2.0, le=2.0)


class LoadedWorkflow:
    def __init__(self, manifest: WorkflowManifest, template_graph: dict[str, Any]) -> None:
        self.manifest = manifest
        self.template_graph = template_graph


def variant_weights(manifest: WorkflowManifest, variant: VariantSpec) -> list[WeightSpec]:
    weights = [*manifest.shared_weights, *variant.extra_weights]
    if variant.weight is not None:
        weights.append(variant.weight)
    return weights


def _set_input(graph: dict[str, Any], binding: NodeBinding | None, value: Any) -> None:
    if binding is None:
        return
    node = graph.get(binding.node)
    if not isinstance(node, dict):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Workflow graph is missing node '{binding.node}'",
        )
    inputs = node.setdefault("inputs", {})
    inputs[binding.input] = value


def _set_inputs(graph: dict[str, Any], bindings: list[NodeBinding], value: Any) -> None:
    for binding in bindings:
        _set_input(graph, binding, value)


class WorkflowRegistry:
    """Loads `workflows/*/manifest.yaml` and `workflow_api.json` packs."""

    def __init__(self, workflows_dir: Path, imported_dir: Path | None = None) -> None:
        self.workflows_dir = workflows_dir
        self.imported_dir = imported_dir
        self._workflows: dict[str, LoadedWorkflow] = {}
        self._imported_ids: set[str] = set()
        self.reload()

    def _load_pack_dir(self, pack_dir: Path, *, imported: bool) -> None:
        manifest_path = pack_dir / "manifest.yaml"
        graph_path = pack_dir / "workflow_api.json"
        if not manifest_path.is_file() or not graph_path.is_file():
            return
        raw_manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest = WorkflowManifest.model_validate(raw_manifest)
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        if imported and manifest.id in self._workflows:
            return
        self._workflows[manifest.id] = LoadedWorkflow(manifest, graph)
        if imported:
            self._imported_ids.add(manifest.id)

    def reload(self) -> None:
        self._workflows.clear()
        self._imported_ids.clear()
        if self.workflows_dir.exists():
            for pack_dir in sorted(self.workflows_dir.iterdir()):
                if pack_dir.is_dir():
                    self._load_pack_dir(pack_dir, imported=False)
        if self.imported_dir is not None and self.imported_dir.exists():
            for pack_dir in sorted(self.imported_dir.iterdir()):
                if pack_dir.is_dir():
                    try:
                        self._load_pack_dir(pack_dir, imported=True)
                    except Exception:
                        continue

    def get(self, workflow_id: str) -> LoadedWorkflow:
        wf = self._workflows.get(workflow_id)
        if wf is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Workflow '{workflow_id}' not found",
            )
        return wf

    def list_for_user(self, *, is_admin: bool) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for wf in self._workflows.values():
            m = wf.manifest.model_copy(deep=True)
            visible_variants = {
                k: v for k, v in m.variants.items() if (is_admin or not v.admin_only)
            }
            data = m.model_dump()
            data["variants"] = {k: v.model_dump() for k, v in visible_variants.items()}
            data["imported"] = wf.manifest.id in self._imported_ids
            items.append(data)
        return items

    def is_imported(self, workflow_id: str) -> bool:
        return workflow_id in self._imported_ids

    def builtin_ids(self) -> set[str]:
        return {wf_id for wf_id in self._workflows if wf_id not in self._imported_ids}

    def render_prompt_graph(
        self,
        *,
        workflow_id: str,
        variant: str,
        is_admin: bool,
        prompt: str,
        negative_prompt: str | None = None,
        width: int = 1024,
        height: int = 1024,
        batch_size: int = 1,
        steps: int | None = None,
        cfg: float | None = None,
        sampler_name: str | None = None,
        scheduler: str | None = None,
        seed: int = 42,
        loras: list[LoraSelection] | None = None,
        filename_prefix: str = "colab_canvas",
        denoise: float | None = None,
        source_image_name: str | None = None,
        hires_scale: float | None = None,
        hires_denoise: float | None = None,
        hires_steps: int | None = None,
    ) -> dict[str, Any]:
        wf = self.get(workflow_id)
        m = wf.manifest
        bind = m.bindings

        vspec = m.variants.get(variant)
        if vspec is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown variant '{variant}' for workflow '{workflow_id}'",
            )
        if vspec.admin_only and not is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Variant '{variant}' requires admin privileges",
            )

        b = m.bounds
        for dim_name, dim_val in (("width", width), ("height", height)):
            if not (b.min_dimension <= dim_val <= b.max_dimension) or (
                dim_val % b.dimension_step != 0
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"{dim_name} must be between {b.min_dimension} and {b.max_dimension} "
                        f"in steps of {b.dimension_step}"
                    ),
                )

        if not (1 <= batch_size <= b.max_batch_size):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"batch_size must be between 1 and {b.max_batch_size}",
            )

        if m.requires_source_image and not source_image_name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Workflow '{workflow_id}' requires a source image",
            )

        eff_steps = steps if steps is not None else vspec.defaults.steps
        eff_cfg = cfg if cfg is not None else vspec.defaults.cfg
        eff_sampler = sampler_name or vspec.defaults.sampler_name
        eff_scheduler = scheduler or vspec.defaults.scheduler
        eff_negative = (
            negative_prompt if negative_prompt is not None else vspec.defaults.negative_prompt
        )
        eff_denoise = denoise if denoise is not None else vspec.defaults.denoise
        eff_hires_scale = hires_scale if hires_scale is not None else vspec.defaults.hires_scale
        eff_hires_denoise = (
            hires_denoise if hires_denoise is not None else vspec.defaults.hires_denoise
        )
        eff_hires_steps = (
            hires_steps
            if hires_steps is not None
            else (vspec.defaults.hires_steps or max(1, eff_steps // 2))
        )

        if not (b.min_steps <= eff_steps <= b.max_steps):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"steps must be between {b.min_steps} and {b.max_steps}",
            )
        if not (b.min_cfg <= eff_cfg <= b.max_cfg):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"cfg must be between {b.min_cfg} and {b.max_cfg}",
            )
        if eff_sampler not in b.allowed_samplers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported sampler '{eff_sampler}'",
            )
        if eff_scheduler not in b.allowed_schedulers:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported scheduler '{eff_scheduler}'",
            )
        if m.supports_denoise and not (b.min_denoise <= eff_denoise <= b.max_denoise):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"denoise must be between {b.min_denoise} and {b.max_denoise}",
            )
        if m.supports_hires:
            if not (b.min_hires_scale <= eff_hires_scale <= b.max_hires_scale):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"hires_scale must be between {b.min_hires_scale} and {b.max_hires_scale}"
                    ),
                )
            if not (b.min_denoise <= eff_hires_denoise <= b.max_denoise):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"hires_denoise must be between {b.min_denoise} and {b.max_denoise}",
                )
            if not (b.min_steps <= eff_hires_steps <= b.max_steps):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"hires_steps must be between {b.min_steps} and {b.max_steps}",
                )

        lora_list = loras or []
        if lora_list and not m.supports_loras:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Workflow '{workflow_id}' does not support LoRAs",
            )
        if len(lora_list) > m.max_loras:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"At most {m.max_loras} LoRAs supported per generation",
            )

        graph = copy.deepcopy(wf.template_graph)
        if vspec.weight is not None:
            _set_input(graph, bind.unet_name, Path(vspec.weight.target_path).name)
        if vspec.clip_filename:
            _set_input(graph, bind.clip_name, vspec.clip_filename)
        if vspec.vae_filename:
            _set_input(graph, bind.vae_name, vspec.vae_filename)
        _set_input(graph, bind.positive, prompt)
        _set_input(graph, bind.negative, eff_negative)
        _set_inputs(graph, bind.width, width)
        _set_inputs(graph, bind.height, height)
        _set_input(graph, bind.batch_size, batch_size)
        if source_image_name:
            _set_input(graph, bind.source_image, source_image_name)

        model_ref: list[Any] = [bind.lora_model_node, bind.lora_model_output]
        for idx, lora in enumerate(lora_list):
            node_id = str(100 + idx)
            graph[node_id] = {
                "class_type": "LoraLoaderModelOnly",
                "inputs": {
                    "model": model_ref,
                    "lora_name": lora.filename,
                    "strength_model": lora.strength,
                },
            }
            model_ref = [node_id, 0]

        for model_binding in bind.sampler_model:
            _set_input(graph, model_binding, model_ref)
        _set_inputs(graph, bind.seed, seed)
        _set_inputs(graph, bind.steps, eff_steps)
        _set_inputs(graph, bind.cfg, eff_cfg)
        _set_inputs(graph, bind.sampler_name, eff_sampler)
        _set_inputs(graph, bind.scheduler, eff_scheduler)
        if m.supports_denoise or bind.denoise:
            _set_inputs(graph, bind.denoise, eff_denoise)
        if m.supports_hires:
            _set_input(graph, bind.hires_scale, eff_hires_scale)
            _set_inputs(graph, bind.hires_denoise, eff_hires_denoise)
            _set_inputs(graph, bind.hires_steps, eff_hires_steps)
        _set_input(graph, bind.filename_prefix, filename_prefix)
        return graph

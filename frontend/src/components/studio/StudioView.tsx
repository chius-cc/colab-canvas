import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  AlertCircle,
  Ban,
  ChevronDown,
  ChevronUp,
  Clock,
  Dices,
  Download,
  ExternalLink,
  Info,
  Loader2,
  Maximize2,
  Plus,
  RotateCcw,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { interpolate, useI18n } from "@/i18n";
import { ApiError, imagesApi, jobsApi, uploadsApi } from "@/lib/api";
import { cn, formatRelativeTime } from "@/lib/utils";
import {
  GPU_TIER_META,
  sanitizeGpuTiers,
  type AuthUser,
  type GpuTier,
  type JobRecord,
  type JobStatus,
  type LoraInput,
  type ImageRecord,
  type LoraRecord,
  type StudioContextSnapshot,
  type StudioDraft,
  type WorkerRecord,
  type WorkflowManifest,
} from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Textarea } from "@/components/ui/textarea";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";

interface StudioViewProps {
  user: AuthUser;
  workflows: WorkflowManifest[];
  loras: LoraRecord[];
  jobs: JobRecord[];
  workers: WorkerRecord[];
  gpuWarning: string | null;
  pendingDraft: StudioDraft | null;
  onConsumeDraft: () => void;
  onContextChange: (ctx: StudioContextSnapshot) => void;
  onJobSubmitted: (job: JobRecord) => void;
  onJobCancelled: (job: JobRecord) => void;
  onOpenGallery: () => void;
}

function randomSeed32(): number {
  return Math.floor(Math.random() * 2_147_483_646) + 1;
}

function shortAspectLabel(label: string): string {
  const m = label.match(/^(\d+:\d+)/);
  return m ? m[1] : label;
}

function AspectGlyph({ w, h }: { w: number; h: number }) {
  const max = Math.max(w, h);
  const rw = Math.max(7, Math.round((w / max) * 14));
  const rh = Math.max(7, Math.round((h / max) * 14));
  return (
    <span
      aria-hidden="true"
      className="inline-block rounded-[2px] border border-current"
      style={{ width: `${rw}px`, height: `${rh}px` }}
    />
  );
}

const STUDIO_DRAFT_PREFIX = "cc_studio_draft_v1:";

interface PersistedStudioDraft {
  workflowId: string;
  variant: string;
  prompt: string;
  negativePrompt: string;
  width: number;
  height: number;
  steps: number;
  cfg: number;
  samplerName: string;
  scheduler: string;
  seedInput: string;
  batchSize: number;
  gpuType: GpuTier;
  selectedLoras: LoraInput[];
  denoise: number;
  hiresScale: number;
  hiresDenoise: number;
  hiresSteps: number | null;
  sourceImageId: string | null;
  sourceUploadId: string | null;
}

function draftStorageKey(userId: string): string {
  return `${STUDIO_DRAFT_PREFIX}${userId}`;
}

function readStoredDraft(userId: string): Partial<PersistedStudioDraft> | null {
  try {
    const raw = window.localStorage.getItem(draftStorageKey(userId));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object"
      ? (parsed as Partial<PersistedStudioDraft>)
      : null;
  } catch {
    return null;
  }
}

function clampSnapDimension(
  raw: string | number,
  fallback: number,
  bounds: WorkflowManifest["bounds"]
): number {
  const num = typeof raw === "number" ? raw : Number(String(raw).trim());
  if (!Number.isFinite(num) || num <= 0) return fallback;
  const step = Math.max(1, bounds.dimension_step || 64);
  const snapped = Math.round(num / step) * step;
  return Math.min(bounds.max_dimension, Math.max(bounds.min_dimension, snapped));
}

export function StudioView({
  user,
  workflows,
  loras,
  jobs,
  workers,
  gpuWarning,
  pendingDraft,
  onConsumeDraft,
  onContextChange,
  onJobSubmitted,
  onJobCancelled,
  onOpenGallery,
}: StudioViewProps) {
  const { dict } = useI18n();
  const promptRef = useRef<HTMLTextAreaElement | null>(null);

  const allowedGpus = useMemo(
    () => sanitizeGpuTiers(user.allowed_gpus),
    [user.allowed_gpus]
  );

  const [workflowId, setWorkflowId] = useState<string>(
    () => workflows[0]?.id ?? "anima"
  );

  const workflow = useMemo(
    () => workflows.find((w) => w.id === workflowId) ?? workflows[0] ?? null,
    [workflows, workflowId]
  );

  const visibleVariants = useMemo(() => {
    if (!workflow) return [];
    return Object.entries(workflow.variants).filter(
      ([, spec]) => user.role === "admin" || !spec.admin_only
    );
  }, [workflow, user.role]);

  const [variant, setVariant] = useState<string>(
    () => workflow?.default_variant ?? "turbo"
  );

  const activeVariantSpec = useMemo(() => {
    if (!workflow) return null;
    const match = visibleVariants.find(([key]) => key === variant);
    return match ? match[1] : visibleVariants[0]?.[1] ?? null;
  }, [workflow, visibleVariants, variant]);

  const [prompt, setPrompt] = useState("");
  const [negativePrompt, setNegativePrompt] = useState("");
  const [width, setWidth] = useState(1024);
  const [height, setHeight] = useState(1024);
  const [widthText, setWidthText] = useState("1024");
  const [heightText, setHeightText] = useState("1024");
  const [steps, setSteps] = useState(10);
  const [cfg, setCfg] = useState(1.0);
  const [samplerName, setSamplerName] = useState("euler");
  const [scheduler, setScheduler] = useState("simple");
  const [seedInput, setSeedInput] = useState<string>("");
  const [batchSize, setBatchSize] = useState(1);
  const [gpuType, setGpuType] = useState<GpuTier>(() => allowedGpus[0] ?? "L4");
  const [selectedLoras, setSelectedLoras] = useState<LoraInput[]>([]);
  const [loraToAdd, setLoraToAdd] = useState<string>("");
  const [denoise, setDenoise] = useState(0.55);
  const [hiresScale, setHiresScale] = useState(1.5);
  const [hiresDenoise, setHiresDenoise] = useState(0.45);
  const [hiresSteps, setHiresSteps] = useState<number | null>(null);
  const [sourceUploadId, setSourceUploadId] = useState<string | null>(null);
  const [sourceImageId, setSourceImageId] = useState<string | null>(null);
  const [sourcePreview, setSourcePreview] = useState<string | null>(null);
  const [galleryChoices, setGalleryChoices] = useState<ImageRecord[]>([]);

  const [paramsOpen, setParamsOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [draftNotice, setDraftNotice] = useState<string | null>(null);
  const [jobScope, setJobScope] = useState<"mine" | "all">("mine");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [previewImageId, setPreviewImageId] = useState<string | null>(null);
  const [initializedKey, setInitializedKey] = useState("");
  const hydratedUserRef = useRef<string | null>(null);

  const setDimensions = useCallback((nextW: number, nextH: number) => {
    setWidth(nextW);
    setWidthText(String(nextW));
    setHeight(nextH);
    setHeightText(String(nextH));
  }, []);

  useEffect(() => {
    if (!workflow && workflows.length > 0) {
      setWorkflowId(workflows[0].id);
    }
  }, [workflow, workflows]);

  useEffect(() => {
    if (!workflow?.requires_source_image) {
      setGalleryChoices([]);
      return;
    }
    let cancelled = false;
    imagesApi
      .list({ mine: user.role !== "admin", limit: 24 })
      .then((res) => {
        if (!cancelled) setGalleryChoices(res.images);
      })
      .catch(() => {
        if (!cancelled) setGalleryChoices([]);
      });
    return () => {
      cancelled = true;
    };
  }, [workflow?.requires_source_image, user.role]);

  useEffect(() => {
    if (!allowedGpus.includes(gpuType)) {
      setGpuType(allowedGpus[0] ?? "L4");
    }
  }, [allowedGpus, gpuType]);

  // Hydrate persisted Studio draft (or workflow defaults) once per user/mount
  useEffect(() => {
    if (!workflow || pendingDraft) return;
    if (hydratedUserRef.current === user.id && initializedKey !== "") {
      const validKey = visibleVariants.some(([k]) => k === variant)
        ? variant
        : visibleVariants[0]?.[0];
      if (validKey && validKey !== variant) {
        setVariant(validKey);
      }
      return;
    }

    const saved = readStoredDraft(user.id);
    const targetWf =
      (saved?.workflowId &&
        workflows.find((w) => w.id === saved.workflowId)) ||
      workflow;
    if (targetWf.id !== workflow.id) {
      setWorkflowId(targetWf.id);
    }

    const wfVariants = Object.entries(targetWf.variants).filter(
      ([, spec]) => user.role === "admin" || !spec.admin_only
    );
    const savedVarOk =
      saved?.variant && wfVariants.some(([k]) => k === saved.variant);
    const resolvedVar = savedVarOk
      ? (saved!.variant as string)
      : targetWf.default_variant in targetWf.variants &&
        (user.role === "admin" ||
          !targetWf.variants[targetWf.default_variant].admin_only)
      ? targetWf.default_variant
      : wfVariants[0]?.[0] ?? "turbo";

    setVariant(resolvedVar);
    const defaults = targetWf.variants[resolvedVar]?.defaults;
    const b = targetWf.bounds;
    const preset = targetWf.resolution_presets[0];

    if (saved) {
      setPrompt(typeof saved.prompt === "string" ? saved.prompt : "");
      setNegativePrompt(
        typeof saved.negativePrompt === "string"
          ? saved.negativePrompt
          : defaults?.negative_prompt ?? ""
      );
      const nextW =
        typeof saved.width === "number"
          ? clampSnapDimension(saved.width, preset?.width ?? 1024, b)
          : preset?.width ?? 1024;
      const nextH =
        typeof saved.height === "number"
          ? clampSnapDimension(saved.height, preset?.height ?? 1024, b)
          : preset?.height ?? 1024;
      setDimensions(nextW, nextH);
      setSteps(
        typeof saved.steps === "number" && Number.isFinite(saved.steps)
          ? Math.min(b.max_steps, Math.max(b.min_steps, Math.round(saved.steps)))
          : defaults?.steps ?? 10
      );
      setCfg(
        typeof saved.cfg === "number" && Number.isFinite(saved.cfg)
          ? Math.min(b.max_cfg, Math.max(b.min_cfg, saved.cfg))
          : defaults?.cfg ?? 1.0
      );
      setSamplerName(
        saved.samplerName && b.allowed_samplers.includes(saved.samplerName)
          ? saved.samplerName
          : defaults?.sampler_name ?? "euler"
      );
      setScheduler(
        saved.scheduler && b.allowed_schedulers.includes(saved.scheduler)
          ? saved.scheduler
          : defaults?.scheduler ?? "simple"
      );
      setSeedInput(typeof saved.seedInput === "string" ? saved.seedInput : "");
      setBatchSize(
        typeof saved.batchSize === "number" && Number.isFinite(saved.batchSize)
          ? Math.min(b.max_batch_size, Math.max(1, Math.round(saved.batchSize)))
          : 1
      );
      if (saved.gpuType && allowedGpus.includes(saved.gpuType)) {
        setGpuType(saved.gpuType);
      }
      if (Array.isArray(saved.selectedLoras)) {
        const validLoras = saved.selectedLoras
          .filter(
            (item) =>
              item &&
              typeof item.id === "string" &&
              loras.some((l) => l.id === item.id) &&
              typeof item.strength === "number" &&
              Number.isFinite(item.strength)
          )
          .slice(0, targetWf.max_loras);
        setSelectedLoras(validLoras);
      }
      if (typeof saved.denoise === "number" && Number.isFinite(saved.denoise)) {
        setDenoise(
          Math.min(
            b.max_denoise ?? 1,
            Math.max(b.min_denoise ?? 0.05, saved.denoise)
          )
        );
      } else {
        setDenoise(defaults?.denoise ?? 1);
      }
      if (typeof saved.hiresScale === "number" && Number.isFinite(saved.hiresScale)) {
        setHiresScale(
          Math.min(
            b.max_hires_scale ?? 2,
            Math.max(b.min_hires_scale ?? 1, saved.hiresScale)
          )
        );
      } else {
        setHiresScale(defaults?.hires_scale ?? 1.5);
      }
      if (
        typeof saved.hiresDenoise === "number" &&
        Number.isFinite(saved.hiresDenoise)
      ) {
        setHiresDenoise(
          Math.min(
            b.max_denoise ?? 1,
            Math.max(b.min_denoise ?? 0.05, saved.hiresDenoise)
          )
        );
      } else {
        setHiresDenoise(defaults?.hires_denoise ?? 0.45);
      }
      setHiresSteps(
        typeof saved.hiresSteps === "number" && Number.isFinite(saved.hiresSteps)
          ? Math.round(saved.hiresSteps)
          : defaults?.hires_steps ?? null
      );
      setSourceImageId(
        typeof saved.sourceImageId === "string" ? saved.sourceImageId : null
      );
      setSourceUploadId(
        typeof saved.sourceUploadId === "string" ? saved.sourceUploadId : null
      );
      if (typeof saved.sourceImageId === "string") {
        setSourcePreview(`/api/images/${saved.sourceImageId}/thumb`);
      } else if (typeof saved.sourceUploadId === "string") {
        setSourcePreview(`/api/uploads/${saved.sourceUploadId}`);
      }
    } else if (defaults) {
      setSteps(defaults.steps);
      setCfg(defaults.cfg);
      setSamplerName(defaults.sampler_name);
      setScheduler(defaults.scheduler);
      setNegativePrompt(defaults.negative_prompt);
      setDenoise(defaults.denoise ?? 1);
      setHiresScale(defaults.hires_scale ?? 1.5);
      setHiresDenoise(defaults.hires_denoise ?? 0.45);
      setHiresSteps(defaults.hires_steps ?? null);
      if (preset) {
        setDimensions(preset.width, preset.height);
      }
    }

    hydratedUserRef.current = user.id;
    setInitializedKey(`${targetWf.id}:${resolvedVar}`);
  }, [
    user.id,
    user.role,
    workflow,
    workflows,
    variant,
    visibleVariants,
    initializedKey,
    pendingDraft,
    allowedGpus,
    loras,
    setDimensions,
  ]);

  // Persist Studio draft per user
  useEffect(() => {
    if (!workflow || hydratedUserRef.current !== user.id || !initializedKey) {
      return;
    }
    try {
      const payload: PersistedStudioDraft = {
        workflowId,
        variant,
        prompt,
        negativePrompt,
        width,
        height,
        steps,
        cfg,
        samplerName,
        scheduler,
        seedInput,
        batchSize,
        gpuType,
        selectedLoras,
        denoise,
        hiresScale,
        hiresDenoise,
        hiresSteps,
        sourceImageId,
        sourceUploadId,
      };
      window.localStorage.setItem(
        draftStorageKey(user.id),
        JSON.stringify(payload)
      );
    } catch {
      // Ignore storage errors
    }
  }, [
    user.id,
    workflow,
    initializedKey,
    workflowId,
    variant,
    prompt,
    negativePrompt,
    width,
    height,
    steps,
    cfg,
    samplerName,
    scheduler,
    seedInput,
    batchSize,
    gpuType,
    selectedLoras,
    denoise,
    hiresScale,
    hiresDenoise,
    hiresSteps,
    sourceImageId,
    sourceUploadId,
  ]);

  // Apply Remix or Copilot Recipe draft
  useEffect(() => {
    if (!pendingDraft || !workflow) return;
    const targetWf =
      workflows.find((w) => w.id === pendingDraft.workflow_id) ?? workflow;
    setWorkflowId(targetWf.id);

    const requestedVar = pendingDraft.variant ?? targetWf.default_variant;
    const requestedSpec = targetWf.variants[requestedVar];
    const canUseRequested =
      Boolean(requestedSpec) &&
      (user.role === "admin" || !requestedSpec.admin_only);
    const fallbackVar =
      Object.entries(targetWf.variants).find(
        ([, v]) => user.role === "admin" || !v.admin_only
      )?.[0] ?? targetWf.default_variant;

    const resolvedVariant = canUseRequested ? requestedVar : fallbackVar;
    const defaults = targetWf.variants[resolvedVariant]?.defaults;
    setVariant(resolvedVariant);
    setInitializedKey(`${targetWf.id}:${resolvedVariant}`);
    hydratedUserRef.current = user.id;

    setPrompt(pendingDraft.prompt);
    setNegativePrompt(
      pendingDraft.negative_prompt ?? defaults?.negative_prompt ?? ""
    );

    const b = targetWf.bounds;
    const nextW = pendingDraft.width
      ? clampSnapDimension(pendingDraft.width, width, b)
      : width;
    const nextH = pendingDraft.height
      ? clampSnapDimension(pendingDraft.height, height, b)
      : height;
    setDimensions(nextW, nextH);
    setSteps(
      pendingDraft.steps !== undefined
        ? Math.min(b.max_steps, Math.max(b.min_steps, pendingDraft.steps))
        : defaults?.steps ?? 10
    );
    setCfg(
      pendingDraft.cfg !== undefined
        ? Math.min(b.max_cfg, Math.max(b.min_cfg, pendingDraft.cfg))
        : defaults?.cfg ?? 1.0
    );
    if (
      pendingDraft.sampler_name &&
      b.allowed_samplers.includes(pendingDraft.sampler_name)
    ) {
      setSamplerName(pendingDraft.sampler_name);
    } else if (defaults) {
      setSamplerName(defaults.sampler_name);
    }
    if (
      pendingDraft.scheduler &&
      b.allowed_schedulers.includes(pendingDraft.scheduler)
    ) {
      setScheduler(pendingDraft.scheduler);
    } else if (defaults) {
      setScheduler(defaults.scheduler);
    }
    if (pendingDraft.seed !== undefined && pendingDraft.seed !== null) {
      setSeedInput(String(pendingDraft.seed));
    }

    if (pendingDraft.loras) {
      const matched: LoraInput[] = [];
      for (const item of pendingDraft.loras) {
        const found =
          (item.id ? loras.find((l) => l.id === item.id) : undefined) ??
          (item.filename
            ? loras.find((l) => l.filename === item.filename)
            : undefined);
        if (found && !matched.some((m) => m.id === found.id)) {
          matched.push({ id: found.id, strength: item.strength });
        }
      }
      setSelectedLoras(matched.slice(0, targetWf.max_loras));
    }

    if (pendingDraft.gpu_type) {
      const upper = pendingDraft.gpu_type.trim().toUpperCase();
      const matchedGpu = allowedGpus.find((g) => g === upper);
      if (matchedGpu) setGpuType(matchedGpu);
    }

    if (pendingDraft.denoise !== undefined && pendingDraft.denoise !== null) {
      setDenoise(
        Math.min(
          b.max_denoise ?? 1,
          Math.max(b.min_denoise ?? 0.05, pendingDraft.denoise)
        )
      );
    } else if (defaults) {
      setDenoise(defaults.denoise ?? 1);
    }
    if (pendingDraft.hires_scale !== undefined && pendingDraft.hires_scale !== null) {
      setHiresScale(
        Math.min(
          b.max_hires_scale ?? 2,
          Math.max(b.min_hires_scale ?? 1, pendingDraft.hires_scale)
        )
      );
    } else if (defaults) {
      setHiresScale(defaults.hires_scale ?? 1.5);
    }
    if (
      pendingDraft.hires_denoise !== undefined &&
      pendingDraft.hires_denoise !== null
    ) {
      setHiresDenoise(
        Math.min(
          b.max_denoise ?? 1,
          Math.max(b.min_denoise ?? 0.05, pendingDraft.hires_denoise)
        )
      );
    } else if (defaults) {
      setHiresDenoise(defaults.hires_denoise ?? 0.45);
    }
    if (pendingDraft.hires_steps !== undefined) {
      setHiresSteps(pendingDraft.hires_steps);
    } else if (defaults) {
      setHiresSteps(defaults.hires_steps ?? null);
    }
    setSourceImageId(pendingDraft.source_image_id ?? null);
    setSourceUploadId(pendingDraft.source_upload_id ?? null);
    if (pendingDraft.source_image_id) {
      setSourcePreview(`/api/images/${pendingDraft.source_image_id}/thumb`);
    } else if (pendingDraft.source_upload_id) {
      setSourcePreview(`/api/uploads/${pendingDraft.source_upload_id}`);
    }

    if (pendingDraft.sourceLabel) {
      setDraftNotice(
        canUseRequested
          ? interpolate(dict.studio.remixLoaded, {
              id: pendingDraft.sourceLabel,
              seed: pendingDraft.seed ?? "auto",
            })
          : interpolate(dict.studio.remixFallback, {
              id: pendingDraft.sourceLabel,
              variant: requestedVar,
              fallback: resolvedVariant,
            })
      );
    }

    setSubmitError(null);
    onConsumeDraft();
  }, [
    pendingDraft,
    workflow,
    workflows,
    loras,
    user.id,
    user.role,
    allowedGpus,
    width,
    height,
    setDimensions,
    dict.studio.remixLoaded,
    dict.studio.remixFallback,
    onConsumeDraft,
  ]);

  // Publish live studio context to App for Floating Copilot quick chips
  useEffect(() => {
    onContextChange({
      workflow_id: workflow?.id ?? "anima",
      variant,
      prompt,
      negative_prompt: negativePrompt,
      width,
      height,
      steps,
      cfg,
      sampler_name: samplerName,
      scheduler,
      batch_size: batchSize,
      gpu_type: gpuType,
      loras: selectedLoras,
      source_image_id: sourceImageId,
      source_upload_id: sourceUploadId,
    });
  }, [
    workflow?.id,
    variant,
    prompt,
    negativePrompt,
    width,
    height,
    steps,
    cfg,
    samplerName,
    scheduler,
    batchSize,
    gpuType,
    selectedLoras,
    sourceImageId,
    sourceUploadId,
    onContextChange,
  ]);

  const handleVariantChange = (nextVariant: string) => {
    setVariant(nextVariant);
    if (!workflow) return;
    const spec = workflow.variants[nextVariant];
    if (!spec) return;
    setSteps(spec.defaults.steps);
    setCfg(spec.defaults.cfg);
    setSamplerName(spec.defaults.sampler_name);
    setScheduler(spec.defaults.scheduler);
    setNegativePrompt(spec.defaults.negative_prompt);
    setDenoise(spec.defaults.denoise ?? 1);
    setHiresScale(spec.defaults.hires_scale ?? 1.5);
    setHiresDenoise(spec.defaults.hires_denoise ?? 0.45);
    setHiresSteps(spec.defaults.hires_steps ?? null);
    setInitializedKey(`${workflow.id}:${nextVariant}`);
  };

  const handleWorkflowChange = (nextWorkflowId: string) => {
    const nextWf = workflows.find((item) => item.id === nextWorkflowId);
    if (!nextWf) return;
    setWorkflowId(nextWf.id);
    const wfVariants = Object.entries(nextWf.variants).filter(
      ([, spec]) => user.role === "admin" || !spec.admin_only
    );
    const nextVariant =
      nextWf.default_variant in nextWf.variants &&
      (user.role === "admin" || !nextWf.variants[nextWf.default_variant].admin_only)
        ? nextWf.default_variant
        : wfVariants[0]?.[0] ?? nextWf.default_variant;
    setVariant(nextVariant);
    const spec = nextWf.variants[nextVariant];
    if (spec) {
      setSteps(spec.defaults.steps);
      setCfg(spec.defaults.cfg);
      setSamplerName(spec.defaults.sampler_name);
      setScheduler(spec.defaults.scheduler);
      setNegativePrompt(spec.defaults.negative_prompt);
      setDenoise(spec.defaults.denoise ?? 1);
      setHiresScale(spec.defaults.hires_scale ?? 1.5);
      setHiresDenoise(spec.defaults.hires_denoise ?? 0.45);
      setHiresSteps(spec.defaults.hires_steps ?? null);
    }
    const preset = nextWf.resolution_presets[0];
    if (preset) {
      setDimensions(preset.width, preset.height);
    }
    setBatchSize((prev) => Math.min(prev, nextWf.bounds.max_batch_size));
    setSelectedLoras([]);
    setSourceUploadId(null);
    setSourceImageId(null);
    setSourcePreview(null);
    setInitializedKey(`${nextWf.id}:${nextVariant}`);
  };

  const handleAddLora = (loraId: string) => {
    if (!workflow || !loraId) return;
    if (selectedLoras.some((item) => item.id === loraId)) return;
    if (selectedLoras.length >= workflow.max_loras) return;
    const record = loras.find((l) => l.id === loraId);
    if (!record) return;
    setSelectedLoras((prev) => [
      ...prev,
      { id: record.id, strength: record.default_weight },
    ]);
    setLoraToAdd("");
  };

  const handleAppendTrigger = (words: string) => {
    const clean = words.trim();
    if (!clean) return;
    setPrompt((prev) => {
      const p = prev.trim();
      if (!p) return clean;
      if (p.toLowerCase().includes(clean.toLowerCase())) return prev;
      return `${p}, ${clean}`;
    });
  };

  const handleInsertPrefix = () => {
    const prefix = activeVariantSpec?.defaults.positive_prefix ?? "";
    if (!prefix) return;
    setPrompt((prev) => {
      if (prev.startsWith(prefix.trim())) return prev;
      return prev.trim() ? `${prefix}${prev}` : prefix;
    });
  };

  const submitGeneration = async () => {
    setSubmitError(null);
    if (!workflow) return;
    const cleanPrompt = prompt.trim();
    if (!cleanPrompt) {
      setSubmitError(dict.studio.errNoPrompt);
      return;
    }
    if (workflow.requires_source_image && !sourceUploadId && !sourceImageId) {
      setSubmitError(dict.studio.errNoSourceImage);
      return;
    }
    let parsedSeed: number | null = null;
    if (seedInput.trim() !== "") {
      const n = Number(seedInput.trim());
      if (!Number.isInteger(n) || n < 0 || n > 4_294_967_295) {
        setSubmitError(dict.studio.errBadSeed);
        return;
      }
      parsedSeed = n;
    }

    const finalW = clampSnapDimension(widthText, width, workflow.bounds);
    const finalH = clampSnapDimension(heightText, height, workflow.bounds);
    setDimensions(finalW, finalH);

    setSubmitting(true);
    try {
      const res = await jobsApi.submit({
        workflow_id: workflow.id,
        variant,
        prompt: cleanPrompt,
        negative_prompt: negativePrompt.trim() ? negativePrompt : null,
        width: finalW,
        height: finalH,
        batch_size: batchSize,
        steps,
        cfg,
        sampler_name: samplerName,
        scheduler,
        seed: parsedSeed,
        lora_ids: selectedLoras,
        gpu_type: gpuType,
        denoise: workflow.supports_denoise ? denoise : null,
        source_image_id: workflow.requires_source_image ? sourceImageId : null,
        source_upload_id: workflow.requires_source_image ? sourceUploadId : null,
        hires_scale: workflow.supports_hires ? hiresScale : null,
        hires_denoise: workflow.supports_hires ? hiresDenoise : null,
        hires_steps: workflow.supports_hires ? hiresSteps : null,
      });
      onJobSubmitted(res.job);
      setSelectedJobId(res.job.id);
    } catch (err) {
      setSubmitError(err instanceof ApiError ? err.detail : "Submit failed");
    } finally {
      setSubmitting(false);
    }
  };

  const handleReuseJobParams = (job: JobRecord) => {
    const targetWf =
      workflows.find((w) => w.id === job.workflow_id) ?? workflow;
    if (!targetWf) return;
    const spec = targetWf.variants[job.variant];
    const canUse = Boolean(spec) && (user.role === "admin" || !spec.admin_only);
    const fallbackVar =
      Object.entries(targetWf.variants).find(
        ([, v]) => user.role === "admin" || !v.admin_only
      )?.[0] ?? targetWf.default_variant;
    const resolvedVar = canUse ? job.variant : fallbackVar;
    const defaults = targetWf.variants[resolvedVar]?.defaults;
    const b = targetWf.bounds;

    setWorkflowId(targetWf.id);
    setVariant(resolvedVar);
    setPrompt(job.params.prompt ?? "");
    setNegativePrompt(
      job.params.negative_prompt ?? defaults?.negative_prompt ?? ""
    );
    setDimensions(
      clampSnapDimension(job.params.width ?? 1024, 1024, b),
      clampSnapDimension(job.params.height ?? 1024, 1024, b)
    );
    setSteps(
      job.params.steps !== undefined && job.params.steps !== null
        ? Math.min(b.max_steps, Math.max(b.min_steps, job.params.steps))
        : defaults?.steps ?? 10
    );
    setCfg(
      job.params.cfg !== undefined && job.params.cfg !== null
        ? Math.min(b.max_cfg, Math.max(b.min_cfg, job.params.cfg))
        : defaults?.cfg ?? 1.0
    );
    if (
      job.params.sampler_name &&
      b.allowed_samplers.includes(job.params.sampler_name)
    ) {
      setSamplerName(job.params.sampler_name);
    } else if (defaults) {
      setSamplerName(defaults.sampler_name);
    }
    if (
      job.params.scheduler &&
      b.allowed_schedulers.includes(job.params.scheduler)
    ) {
      setScheduler(job.params.scheduler);
    } else if (defaults) {
      setScheduler(defaults.scheduler);
    }
    setSeedInput(
      job.params.seed !== undefined && job.params.seed !== null
        ? String(job.params.seed)
        : ""
    );
    setBatchSize(
      Math.min(b.max_batch_size, Math.max(1, job.params.batch_size || 1))
    );
    const matchedLoras: LoraInput[] = [];
    for (const item of job.params.loras ?? []) {
      const found =
        loras.find((l) => l.id === item.id) ??
        loras.find((l) => l.filename === item.filename);
      if (found && !matchedLoras.some((m) => m.id === found.id)) {
        matchedLoras.push({ id: found.id, strength: item.strength ?? 0.8 });
      }
    }
    setSelectedLoras(matchedLoras.slice(0, targetWf.max_loras));
    const upperGpu = (job.params.gpu_type || "L4").toUpperCase();
    const matchedGpu = allowedGpus.find((g) => g === upperGpu);
    if (matchedGpu) setGpuType(matchedGpu);
    if (job.params.denoise !== undefined && job.params.denoise !== null) {
      setDenoise(
        Math.min(
          b.max_denoise ?? 1,
          Math.max(b.min_denoise ?? 0.05, job.params.denoise)
        )
      );
    } else if (defaults) {
      setDenoise(defaults.denoise ?? 1);
    }
    if (job.params.hires_scale !== undefined && job.params.hires_scale !== null) {
      setHiresScale(
        Math.min(
          b.max_hires_scale ?? 2,
          Math.max(b.min_hires_scale ?? 1, job.params.hires_scale)
        )
      );
    } else if (defaults) {
      setHiresScale(defaults.hires_scale ?? 1.5);
    }
    if (
      job.params.hires_denoise !== undefined &&
      job.params.hires_denoise !== null
    ) {
      setHiresDenoise(
        Math.min(
          b.max_denoise ?? 1,
          Math.max(b.min_denoise ?? 0.05, job.params.hires_denoise)
        )
      );
    } else if (defaults) {
      setHiresDenoise(defaults.hires_denoise ?? 0.45);
    }
    setHiresSteps(
      job.params.hires_steps !== undefined && job.params.hires_steps !== null
        ? job.params.hires_steps
        : defaults?.hires_steps ?? null
    );
    setSourceImageId(job.params.source_image_id ?? null);
    setSourceUploadId(job.params.source_upload_id ?? null);
    if (job.params.source_image_id) {
      setSourcePreview(`/api/images/${job.params.source_image_id}/thumb`);
    } else if (job.params.source_upload_id) {
      setSourcePreview(`/api/uploads/${job.params.source_upload_id}`);
    } else {
      setSourcePreview(null);
    }
    setSubmitError(null);
    promptRef.current?.focus();
  };

  const handleRetryJob = async (job: JobRecord) => {
    const targetWf =
      workflows.find((w) => w.id === job.workflow_id) ?? workflow;
    if (!targetWf) return;
    const spec = targetWf.variants[job.variant];
    const canUse = Boolean(spec) && (user.role === "admin" || !spec.admin_only);
    const fallbackVar =
      Object.entries(targetWf.variants).find(
        ([, v]) => user.role === "admin" || !v.admin_only
      )?.[0] ?? targetWf.default_variant;
    const resolvedVar = canUse ? job.variant : fallbackVar;
    const upperGpu = (job.params.gpu_type || "L4").toUpperCase();
    const resolvedGpu = allowedGpus.find((g) => g === upperGpu) ?? allowedGpus[0] ?? "L4";
    const b = targetWf.bounds;
    const validLoras = (job.params.loras ?? [])
      .filter((item) => loras.some((l) => l.id === item.id))
      .slice(0, targetWf.max_loras)
      .map((item) => ({ id: item.id, strength: item.strength ?? 0.8 }));

    setSubmitError(null);
    setRetryingId(job.id);
    try {
      const res = await jobsApi.submit({
        workflow_id: targetWf.id,
        variant: resolvedVar,
        prompt: job.params.prompt,
        negative_prompt: job.params.negative_prompt ?? null,
        width: clampSnapDimension(job.params.width ?? 1024, 1024, b),
        height: clampSnapDimension(job.params.height ?? 1024, 1024, b),
        batch_size: Math.min(
          b.max_batch_size,
          Math.max(1, job.params.batch_size || 1)
        ),
        steps: job.params.steps ?? null,
        cfg: job.params.cfg ?? null,
        sampler_name: job.params.sampler_name ?? null,
        scheduler: job.params.scheduler ?? null,
        seed: job.params.seed ?? null,
        lora_ids: validLoras,
        gpu_type: resolvedGpu,
        denoise: job.params.denoise ?? null,
        source_image_id: job.params.source_image_id ?? null,
        source_upload_id: job.params.source_upload_id ?? null,
        hires_scale: job.params.hires_scale ?? null,
        hires_denoise: job.params.hires_denoise ?? null,
        hires_steps: job.params.hires_steps ?? null,
      });
      onJobSubmitted(res.job);
      setSelectedJobId(res.job.id);
    } catch (err) {
      setSubmitError(err instanceof ApiError ? err.detail : "Submit failed");
    } finally {
      setRetryingId(null);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submitGeneration();
  };

  const handlePromptKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      void submitGeneration();
    }
  };

  const handleCancelJob = async (jobId: string) => {
    setCancellingId(jobId);
    try {
      const res = await jobsApi.cancel(jobId);
      onJobCancelled(res.job);
    } catch (err) {
      setSubmitError(err instanceof ApiError ? err.detail : "Cancel failed");
    } finally {
      setCancellingId(null);
    }
  };

  const activeManagedWorker = useMemo(
    () =>
      workers.find(
        (w) =>
          w.origin === "managed" &&
          (w.status === "assigning" ||
            w.status === "bootstrapping" ||
            w.status === "ready" ||
            w.status === "stopping")
      ) ?? null,
    [workers]
  );

  const isAdmin = user.role === "admin";
  const visibleJobs = useMemo(() => {
    if (!isAdmin || jobScope === "mine") {
      return jobs.filter((j) => j.user_id === user.id);
    }
    return jobs;
  }, [jobs, jobScope, user.id, isAdmin]);

  const focusedJob = useMemo(() => {
    if (selectedJobId) {
      const found = jobs.find((j) => j.id === selectedJobId);
      if (found) return found;
    }
    const mineActive = jobs.find(
      (j) =>
        j.user_id === user.id &&
        (j.status === "running" ||
          j.status === "booting" ||
          j.status === "queued")
    );
    if (mineActive) return mineActive;
    const mineCompleted = jobs.find(
      (j) =>
        j.user_id === user.id &&
        j.status === "completed" &&
        j.image_ids.length > 0
    );
    return mineCompleted ?? jobs[0] ?? null;
  }, [jobs, selectedJobId, user.id]);

  const remainingQuota =
    user.daily_quota > 0
      ? Math.max(0, user.daily_quota - user.used_today)
      : Infinity;
  const queueFull = user.active_queued >= user.max_queued;

  const availableLorasToAdd = useMemo(
    () => loras.filter((l) => !selectedLoras.some((s) => s.id === l.id)),
    [loras, selectedLoras]
  );

  const stepStageIndex = useMemo(() => {
    if (!focusedJob) return -1;
    switch (focusedJob.status) {
      case "queued":
        return 0;
      case "booting": {
        const st = focusedJob.stage;
        if (
          st === "bootstrapping" ||
          st === "tunneling" ||
          st === "loading_files"
        ) {
          return 2;
        }
        if (st === "assigning" || st === "assign_retry") {
          return 1;
        }
        return activeManagedWorker?.status === "bootstrapping" ? 2 : 1;
      }
      case "running":
        return 3;
      case "completed":
        return 4;
      default:
        return -1;
    }
  }, [focusedJob, activeManagedWorker]);

  const statusBadge = (status: JobStatus) => {
    const label = dict.studio.status[status];
    switch (status) {
      case "completed":
        return <Badge variant="sage">{label}</Badge>;
      case "running":
        return <Badge variant="slate">{label}</Badge>;
      case "booting":
        return <Badge variant="ochre">{label}</Badge>;
      case "failed":
        return <Badge variant="vermilion">{label}</Badge>;
      default:
        return <Badge variant="neutral">{label}</Badge>;
    }
  };

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-12 items-start">
      {/* Left Dock: Prompt + Collapsible Parameters + Compact Queue */}
      <div className="space-y-4 lg:col-span-5">
        <form
          onSubmit={handleSubmit}
          className="rounded-lg border border-[#E5E0D6] bg-[#FFFFFF] p-4 space-y-4"
        >
          {draftNotice && (
            <div className="flex items-start justify-between gap-2 rounded-md border border-[#C8D5E1] bg-[#EFF3F7] px-3 py-2 text-xs text-[#3E5C76]">
              <span>{draftNotice}</span>
              <button
                type="button"
                onClick={() => setDraftNotice(null)}
                className="underline shrink-0"
              >
                {dict.app.dismiss}
              </button>
            </div>
          )}

          {submitError && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-[#EBC1BC] bg-[#FDF0EE] px-3 py-2 text-xs text-[#B43B2E]"
            >
              <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" />
              <span>{submitError}</span>
            </div>
          )}

          {/* Prompt Textarea */}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <Label htmlFor="studio-prompt" className="text-[#1A1D24]">
                  {workflow?.name ?? "Anima"}
                </Label>
                {workflow?.prompt_hint && (
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        aria-label="Prompting hint"
                        className="text-[#62666F] hover:text-[#1A1D24]"
                      >
                        <Info className="h-3.5 w-3.5" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>{workflow.prompt_hint}</TooltipContent>
                  </Tooltip>
                )}
              </div>
              <div className="flex items-center gap-2.5">
                {activeVariantSpec?.defaults.positive_prefix && (
                  <button
                    type="button"
                    onClick={handleInsertPrefix}
                    className="text-[11px] font-medium text-[#3E5C76] hover:underline"
                  >
                    {dict.studio.addQualityPrefix}
                  </button>
                )}
                {prompt.length > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      setPrompt("");
                      setSubmitError(null);
                      promptRef.current?.focus();
                    }}
                    className="inline-flex items-center gap-0.5 text-[11px] text-[#62666F] hover:text-[#B43B2E]"
                  >
                    <X className="h-3 w-3" />
                    {dict.studio.clearPrompt}
                  </button>
                )}
              </div>
            </div>

            <Textarea
              ref={promptRef}
              id="studio-prompt"
              rows={4}
              placeholder={dict.studio.promptPlaceholder}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={handlePromptKeyDown}
              className="leading-relaxed bg-[#FAF8F4]/50"
            />
          </div>

          {workflows.length > 0 && (
            <div className="space-y-1.5">
              <Label>{dict.studio.workflowLabel}</Label>
              <div className="flex flex-wrap gap-1.5">
                {workflows.map((item) => {
                  const active = workflowId === item.id;
                  return (
                    <Tooltip key={item.id}>
                      <TooltipTrigger asChild>
                        <button
                          type="button"
                          onClick={() => handleWorkflowChange(item.id)}
                          className={cn(
                            "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
                            active
                              ? "border-[#1A1D24] bg-[#1A1D24] text-white"
                              : "border-[#E5E0D6] bg-[#FAF8F4] text-[#4A4E58] hover:border-[#D4CEC2] hover:text-[#1A1D24]"
                          )}
                        >
                          <span>{item.name}</span>
                        </button>
                      </TooltipTrigger>
                      <TooltipContent>{item.description}</TooltipContent>
                    </Tooltip>
                  );
                })}
              </div>
            </div>
          )}

          {workflow?.requires_source_image && (
            <div className="space-y-1.5">
              <Label>{dict.studio.sourceImage}</Label>
              <p className="text-[11px] text-[#62666F]">{dict.studio.sourceImageHint}</p>
              <div className="flex flex-wrap items-center gap-2">
                <label className="inline-flex cursor-pointer items-center rounded-md border border-[#E5E0D6] bg-[#FAF8F4] px-3 py-1.5 text-xs">
                  {dict.studio.sourceImageUpload}
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="hidden"
                    onChange={async (event) => {
                      const file = event.target.files?.[0];
                      event.target.value = "";
                      if (!file) return;
                      try {
                        const res = await uploadsApi.create(file);
                        setSourceUploadId(res.upload.id);
                        setSourceImageId(null);
                        setSourcePreview(res.upload.url);
                      } catch (err) {
                        setSubmitError(
                          err instanceof ApiError ? err.detail : "Upload failed"
                        );
                      }
                    }}
                  />
                </label>
                <Select
                  value={sourceImageId ?? ""}
                  onValueChange={(value) => {
                    setSourceImageId(value || null);
                    setSourceUploadId(null);
                    const chosen = galleryChoices.find((img) => img.id === value);
                    setSourcePreview(chosen?.thumb_url ?? null);
                  }}
                >
                  <SelectTrigger className="h-8 w-[180px] text-xs">
                    <SelectValue placeholder={dict.studio.sourceImageGallery} />
                  </SelectTrigger>
                  <SelectContent>
                    {galleryChoices.map((img) => (
                      <SelectItem key={img.id} value={img.id}>
                        {img.id.slice(0, 8)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              {sourcePreview && (
                <img
                  src={sourcePreview}
                  alt=""
                  className="h-20 w-20 rounded-md border border-[#E5E0D6] object-cover"
                />
              )}
            </div>
          )}

          {/* Inline Variant Pills */}
          <div className="space-y-1.5">
            <Label>{dict.studio.variantLabel}</Label>
            <div className="flex flex-wrap gap-1.5">
              {visibleVariants.map(([key, spec]) => {
                const active = variant === key;
                return (
                  <Tooltip key={key}>
                    <TooltipTrigger asChild>
                      <button
                        type="button"
                        onClick={() => handleVariantChange(key)}
                        className={cn(
                          "inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
                          active
                            ? "border-[#1A1D24] bg-[#1A1D24] text-white"
                            : "border-[#E5E0D6] bg-[#FAF8F4] text-[#4A4E58] hover:border-[#D4CEC2] hover:text-[#1A1D24]"
                        )}
                      >
                        <span>{spec.label}</span>
                        {spec.admin_only && (
                          <span
                            className={cn(
                              "rounded px-1 text-[9px]",
                              active
                                ? "bg-white/20 text-white"
                                : "bg-[#FDF1EE] text-[#C85642]"
                            )}
                          >
                            admin
                          </span>
                        )}
                      </button>
                    </TooltipTrigger>
                    <TooltipContent>{spec.description}</TooltipContent>
                  </Tooltip>
                );
              })}
            </div>
          </div>

          {/* Visual Aspect Ratio Pills */}
          {workflow && (
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <Label>{dict.studio.aspectLabel}</Label>
                <span className="font-mono text-[11px] text-[#62666F] tabular-nums">
                  {width}×{height}
                </span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {workflow.resolution_presets.map((preset) => {
                  const active =
                    width === preset.width && height === preset.height;
                  return (
                    <Tooltip key={preset.id}>
                      <TooltipTrigger asChild>
                        <button
                          type="button"
                          onClick={() => {
                            setDimensions(preset.width, preset.height);
                          }}
                          className={cn(
                            "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 font-mono text-xs transition-colors tabular-nums",
                            active
                              ? "border-[#C85642] bg-[#FDF1EE] text-[#C85642] font-medium"
                              : "border-[#E5E0D6] bg-[#FFFFFF] text-[#4A4E58] hover:bg-[#FAF8F4]"
                          )}
                        >
                          <AspectGlyph w={preset.width} h={preset.height} />
                          <span>{shortAspectLabel(preset.label)}</span>
                        </button>
                      </TooltipTrigger>
                      <TooltipContent>{preset.label}</TooltipContent>
                    </Tooltip>
                  );
                })}
              </div>
            </div>
          )}

          {/* Collapsible Progressive Disclosure: Fine Parameters */}
          {workflow && (
            <div className="rounded-md border border-[#E5E0D6] bg-[#FAF8F4]">
              <button
                type="button"
                aria-expanded={paramsOpen}
                onClick={() => setParamsOpen((o) => !o)}
                className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs font-medium text-[#1A1D24] hover:bg-[#F2EFE9]/70 transition-colors rounded-md"
              >
                <span className="flex items-center gap-1.5">
                  <SlidersHorizontal className="h-3.5 w-3.5 text-[#62666F]" />
                  <span>{dict.studio.parametersBtn}</span>
                </span>
                <span className="flex items-center gap-1.5 font-mono text-[11px] text-[#62666F] tabular-nums">
                  <span>
                    {steps}s · CFG {cfg.toFixed(1)} · {gpuType}
                    {selectedLoras.length > 0
                      ? ` · ${selectedLoras.length} LoRA`
                      : ""}
                  </span>
                  {paramsOpen ? (
                    <ChevronUp className="h-3.5 w-3.5" />
                  ) : (
                    <ChevronDown className="h-3.5 w-3.5" />
                  )}
                </span>
              </button>

              {paramsOpen && (
                <div className="border-t border-[#E5E0D6] p-3 space-y-3.5 bg-[#F2EFE9]/45">
                  {/* Negative Prompt */}
                  <div className="space-y-1">
                    <div className="flex items-center justify-between">
                      <Label htmlFor="studio-negative">
                        {dict.studio.negativePrompt}
                      </Label>
                      {activeVariantSpec?.defaults.negative_prompt && (
                        <button
                          type="button"
                          onClick={() =>
                            setNegativePrompt(
                              activeVariantSpec.defaults.negative_prompt
                            )
                          }
                          className="inline-flex items-center gap-1 text-[11px] text-[#62666F] hover:text-[#1A1D24]"
                        >
                          <RotateCcw className="h-3 w-3" />
                          {dict.studio.resetDefault}
                        </button>
                      )}
                    </div>
                    <Textarea
                      id="studio-negative"
                      rows={2}
                      value={negativePrompt}
                      onChange={(e) => setNegativePrompt(e.target.value)}
                      className="min-h-[56px] text-xs"
                    />
                  </div>

                  {/* Custom Dimensions */}
                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1">
                      <Label htmlFor="studio-width" className="text-[11px]">
                        {dict.studio.width}
                      </Label>
                      <Input
                        id="studio-width"
                        type="number"
                        min={workflow.bounds.min_dimension}
                        max={workflow.bounds.max_dimension}
                        step={workflow.bounds.dimension_step}
                        value={widthText}
                        onChange={(e) => {
                          const raw = e.target.value;
                          setWidthText(raw);
                          const num = Number(raw);
                          if (raw.trim() !== "" && Number.isFinite(num) && num > 0) {
                            setWidth(Math.round(num));
                          }
                        }}
                        onBlur={() => {
                          const snapped = clampSnapDimension(
                            widthText,
                            width,
                            workflow.bounds
                          );
                          setWidth(snapped);
                          setWidthText(String(snapped));
                        }}
                        className="h-8 font-mono text-xs tabular-nums"
                      />
                    </div>
                    <div className="space-y-1">
                      <Label htmlFor="studio-height" className="text-[11px]">
                        {dict.studio.height}
                      </Label>
                      <Input
                        id="studio-height"
                        type="number"
                        min={workflow.bounds.min_dimension}
                        max={workflow.bounds.max_dimension}
                        step={workflow.bounds.dimension_step}
                        value={heightText}
                        onChange={(e) => {
                          const raw = e.target.value;
                          setHeightText(raw);
                          const num = Number(raw);
                          if (raw.trim() !== "" && Number.isFinite(num) && num > 0) {
                            setHeight(Math.round(num));
                          }
                        }}
                        onBlur={() => {
                          const snapped = clampSnapDimension(
                            heightText,
                            height,
                            workflow.bounds
                          );
                          setHeight(snapped);
                          setHeightText(String(snapped));
                        }}
                        className="h-8 font-mono text-xs tabular-nums"
                      />
                    </div>
                  </div>

                  {/* Steps & CFG */}
                  <div className="grid grid-cols-2 gap-4">
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between">
                        <Label className="text-[11px]">{dict.studio.steps}</Label>
                        <span className="font-mono text-xs tabular-nums">
                          {steps}
                        </span>
                      </div>
                      <Slider
                        min={workflow.bounds.min_steps}
                        max={workflow.bounds.max_steps}
                        step={1}
                        value={[steps]}
                        onValueChange={([v]) => setSteps(v)}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between">
                        <Label className="text-[11px]">{dict.studio.cfg}</Label>
                        <span className="font-mono text-xs tabular-nums">
                          {cfg.toFixed(1)}
                        </span>
                      </div>
                      <Slider
                        min={workflow.bounds.min_cfg}
                        max={workflow.bounds.max_cfg}
                        step={0.5}
                        value={[cfg]}
                        onValueChange={([v]) => setCfg(v)}
                      />
                    </div>
                  </div>

                  {workflow.supports_denoise && (
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between">
                        <Label className="text-[11px]">{dict.studio.denoise}</Label>
                        <span className="font-mono text-xs tabular-nums">
                          {denoise.toFixed(2)}
                        </span>
                      </div>
                      <Slider
                        min={workflow.bounds.min_denoise ?? 0.05}
                        max={workflow.bounds.max_denoise ?? 1}
                        step={0.05}
                        value={[denoise]}
                        onValueChange={([v]) => setDenoise(v)}
                      />
                    </div>
                  )}

                  {workflow.supports_hires && (
                    <div className="grid grid-cols-2 gap-3">
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between">
                          <Label className="text-[11px]">{dict.studio.hiresScale}</Label>
                          <span className="font-mono text-xs tabular-nums">
                            {hiresScale.toFixed(2)}
                          </span>
                        </div>
                        <Slider
                          min={workflow.bounds.min_hires_scale ?? 1}
                          max={workflow.bounds.max_hires_scale ?? 2}
                          step={0.05}
                          value={[hiresScale]}
                          onValueChange={([v]) => setHiresScale(v)}
                        />
                      </div>
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between">
                          <Label className="text-[11px]">{dict.studio.hiresDenoise}</Label>
                          <span className="font-mono text-xs tabular-nums">
                            {hiresDenoise.toFixed(2)}
                          </span>
                        </div>
                        <Slider
                          min={workflow.bounds.min_denoise ?? 0.05}
                          max={workflow.bounds.max_denoise ?? 1}
                          step={0.05}
                          value={[hiresDenoise]}
                          onValueChange={([v]) => setHiresDenoise(v)}
                        />
                      </div>
                    </div>
                  )}

                  {/* Sampler & Scheduler */}
                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1">
                      <Label className="text-[11px]">{dict.studio.sampler}</Label>
                      <Select value={samplerName} onValueChange={setSamplerName}>
                        <SelectTrigger className="h-8 text-xs">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {workflow.bounds.allowed_samplers.map((s) => (
                            <SelectItem key={s} value={s}>
                              {s}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[11px]">{dict.studio.scheduler}</Label>
                      <Select value={scheduler} onValueChange={setScheduler}>
                        <SelectTrigger className="h-8 text-xs">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {workflow.bounds.allowed_schedulers.map((s) => (
                            <SelectItem key={s} value={s}>
                              {s}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>
                  </div>

                  {/* Seed & Batch */}
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
                    <div className="space-y-1 sm:col-span-7">
                      <Label htmlFor="studio-seed" className="text-[11px]">
                        {dict.studio.seed}
                      </Label>
                      <div className="flex gap-1.5">
                        <Input
                          id="studio-seed"
                          type="number"
                          min={0}
                          max={4294967295}
                          placeholder={dict.studio.seedRandomPlaceholder}
                          value={seedInput}
                          onChange={(e) => setSeedInput(e.target.value)}
                          className="h-8 font-mono text-xs tabular-nums"
                        />
                        <Button
                          type="button"
                          variant="outline"
                          size="icon"
                          aria-label="Randomize seed"
                          onClick={() => setSeedInput(String(randomSeed32()))}
                        >
                          <Dices className="h-3.5 w-3.5" />
                        </Button>
                        {seedInput !== "" && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            onClick={() => setSeedInput("")}
                            className="h-8 px-2 text-[11px]"
                          >
                            {dict.studio.seedAuto}
                          </Button>
                        )}
                      </div>
                    </div>

                    <div className="space-y-1 sm:col-span-5">
                      <Label className="text-[11px]">{dict.studio.batchSize}</Label>
                      <div className="grid grid-cols-4 gap-1">
                        {Array.from(
                          { length: workflow.bounds.max_batch_size },
                          (_, idx) => idx + 1
                        ).map((n) => {
                          const exceeds = n > remainingQuota;
                          return (
                            <button
                              key={n}
                              type="button"
                              disabled={exceeds}
                              onClick={() => setBatchSize(n)}
                              className={cn(
                                "h-8 rounded-md border font-mono text-xs font-medium transition-colors tabular-nums",
                                batchSize === n
                                  ? "border-[#1A1D24] bg-[#1A1D24] text-white"
                                  : "border-[#E5E0D6] bg-[#FFFFFF] text-[#4A4E58] hover:bg-[#FAF8F4]",
                                exceeds && "opacity-40 cursor-not-allowed"
                              )}
                            >
                              {n}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  </div>

                  {/* LoRAs */}
                  {workflow.supports_loras && (
                    <div className="space-y-2">
                      <div className="flex items-center justify-between">
                        <Label className="text-[11px]">
                          {dict.studio.loras} ({selectedLoras.length}/
                          {workflow.max_loras})
                        </Label>
                        {loras.length === 0 && (
                          <span className="text-[11px] text-[#62666F]">
                            {dict.studio.loraEmpty}
                          </span>
                        )}
                      </div>

                      {loras.length > 0 &&
                        selectedLoras.length < workflow.max_loras && (
                          <Select
                            value={loraToAdd}
                            onValueChange={handleAddLora}
                          >
                            <SelectTrigger className="h-8 text-xs">
                              <SelectValue
                                placeholder={dict.studio.loraAddPlaceholder}
                              />
                            </SelectTrigger>
                            <SelectContent>
                              {availableLorasToAdd.map((l) => (
                                <SelectItem key={l.id} value={l.id}>
                                  {l.name} ({l.source_type})
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        )}

                      {selectedLoras.map((sel) => {
                        const meta = loras.find((l) => l.id === sel.id);
                        if (!meta) return null;
                        return (
                          <div
                            key={sel.id}
                            className="rounded-md border border-[#E5E0D6] bg-[#FFFFFF] p-2.5 space-y-1.5"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex min-w-0 items-center gap-2">
                                {meta.preview_url ? (
                                  <img
                                    src={meta.preview_url}
                                    alt={dict.studio.loraPreviewAlt}
                                    className="h-8 w-8 shrink-0 rounded border border-[#E5E0D6] object-cover"
                                  />
                                ) : null}
                                <span className="truncate text-xs font-medium text-[#1A1D24]">
                                  {meta.name}
                                </span>
                              </div>
                              <div className="flex items-center gap-2 shrink-0">
                                <span className="font-mono text-xs tabular-nums">
                                  {sel.strength.toFixed(2)}
                                </span>
                                <button
                                  type="button"
                                  aria-label={`Remove ${meta.name}`}
                                  onClick={() =>
                                    setSelectedLoras((prev) =>
                                      prev.filter((item) => item.id !== sel.id)
                                    )
                                  }
                                  className="text-[#62666F] hover:text-[#B43B2E]"
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </button>
                              </div>
                            </div>
                            <Slider
                              min={-2.0}
                              max={2.0}
                              step={0.05}
                              value={[sel.strength]}
                              onValueChange={([v]) =>
                                setSelectedLoras((prev) =>
                                  prev.map((item) =>
                                    item.id === sel.id
                                      ? { ...item, strength: v }
                                      : item
                                  )
                                )
                              }
                            />
                            {meta.trigger_words && (
                              <button
                                type="button"
                                onClick={() =>
                                  handleAppendTrigger(meta.trigger_words)
                                }
                                className="inline-flex items-center gap-1 text-[10px] font-medium text-[#3E5C76] hover:underline"
                              >
                                <Plus className="h-2.5 w-2.5" />
                                {dict.studio.loraInsertTriggers}:{" "}
                                {meta.trigger_words}
                              </button>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {/* GPU Tier Selector (Strictly allowed BF16 Colab accelerators) */}
                  <div className="space-y-1.5">
                    <Label className="text-[11px]">{dict.studio.gpuTier}</Label>
                    <div className="flex flex-wrap gap-1.5">
                      {allowedGpus.map((tier) => {
                        const meta = GPU_TIER_META[tier];
                        const active = gpuType === tier;
                        return (
                          <Tooltip key={tier}>
                            <TooltipTrigger asChild>
                              <button
                                type="button"
                                onClick={() => setGpuType(tier)}
                                className={cn(
                                  "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 font-mono text-xs transition-colors",
                                  active
                                    ? "border-[#1A1D24] bg-[#1A1D24] text-white"
                                    : "border-[#E5E0D6] bg-[#FFFFFF] text-[#4A4E58] hover:bg-[#FAF8F4]"
                                )}
                              >
                                <span className="font-semibold">{tier}</span>
                                <span className="text-[10px] opacity-75">
                                  {meta.vram}
                                </span>
                              </button>
                            </TooltipTrigger>
                            <TooltipContent>
                              {dict.studio.gpuNotes[tier]}
                            </TooltipContent>
                          </Tooltip>
                        );
                      })}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Primary Vermilion Seal CTA */}
          <Button
            type="submit"
            disabled={
              submitting || queueFull || remainingQuota < batchSize || !workflow
            }
            className="w-full h-10 text-sm font-medium"
          >
            {submitting ? (
              <>
                <Loader2 className="animate-spin" />
                {dict.studio.submittingBtn}
              </>
            ) : queueFull ? (
              interpolate(dict.studio.queueFullBtn, {
                active: user.active_queued,
                max: user.max_queued,
              })
            ) : remainingQuota < batchSize ? (
              interpolate(dict.studio.quotaLowBtn, {
                left: remainingQuota,
              })
            ) : (
              <>
                <Sparkles />
                {batchSize > 1
                  ? interpolate(dict.studio.generateBatchBtn, {
                      count: batchSize,
                    })
                  : dict.studio.generateBtn}
              </>
            )}
          </Button>
        </form>

        {/* Compact Queue Strip */}
        <div className="rounded-lg border border-[#E5E0D6] bg-[#FFFFFF]">
          <div className="flex items-center justify-between border-b border-[#E5E0D6] px-4 py-2.5">
            <span className="text-xs font-semibold text-[#1A1D24]">
              {dict.studio.queueTitle}
            </span>
            {isAdmin && (
              <div className="flex items-center gap-1 rounded-full border border-[#E5E0D6] bg-[#F2EFE9] p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setJobScope("mine")}
                  className={cn(
                    "rounded-full px-2.5 py-0.5 font-medium transition-colors",
                    jobScope === "mine"
                      ? "bg-[#FFFFFF] text-[#1A1D24]"
                      : "text-[#62666F] hover:text-[#1A1D24]"
                  )}
                >
                  {dict.studio.queueMine}
                </button>
                <button
                  type="button"
                  onClick={() => setJobScope("all")}
                  className={cn(
                    "rounded-full px-2.5 py-0.5 font-medium transition-colors tabular-nums",
                    jobScope === "all"
                      ? "bg-[#FFFFFF] text-[#1A1D24]"
                      : "text-[#62666F] hover:text-[#1A1D24]"
                  )}
                >
                  {dict.studio.queueAll} ({jobs.length})
                </button>
              </div>
            )}
          </div>

          {visibleJobs.length === 0 ? (
            <div className="px-4 py-6 text-center text-xs text-[#62666F]">
              {dict.studio.queueEmpty}
            </div>
          ) : (
            <ul className="divide-y divide-[#E5E0D6] max-h-[300px] overflow-y-auto">
              {visibleJobs.slice(0, 12).map((job) => {
                const selected = focusedJob?.id === job.id;
                const canCancel =
                  (job.status === "queued" || job.status === "booting") &&
                  (job.user_id === user.id || user.role === "admin");
                return (
                  <li
                    key={job.id}
                    className={cn(
                      "flex items-center justify-between gap-2.5 px-4 py-2.5 transition-colors",
                      selected ? "bg-[#F2EFE9]/75" : "hover:bg-[#FAF8F4]"
                    )}
                  >
                    <button
                      type="button"
                      onClick={() => setSelectedJobId(job.id)}
                      className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
                    >
                      {job.image_ids[0] ? (
                        <img
                          src={`/api/images/${job.image_ids[0]}/thumb`}
                          alt=""
                          className="h-9 w-9 shrink-0 rounded border border-[#E5E0D6] object-cover bg-[#F2EFE9]"
                        />
                      ) : (
                        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded border border-[#E5E0D6] bg-[#FAF8F4] font-mono text-[10px] text-[#62666F] tabular-nums">
                          {Math.round(job.progress * 100)}%
                        </div>
                      )}
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          {statusBadge(job.status)}
                          <span className="font-mono text-[11px] text-[#1A1D24]">
                            {job.variant}
                          </span>
                          <span className="text-[10px] text-[#62666F]">
                            {formatRelativeTime(job.created_at)}
                          </span>
                        </div>
                        <p className="mt-0.5 truncate text-xs text-[#4A4E58]">
                          {(job.status === "queued" ||
                            job.status === "booting" ||
                            job.status === "running") &&
                          job.stage_detail
                            ? job.stage_detail
                            : job.params.prompt}
                        </p>
                      </div>
                    </button>
                    {canCancel && (
                      <Button
                        variant="destructiveOutline"
                        size="sm"
                        disabled={cancellingId === job.id}
                        onClick={() => void handleCancelJob(job.id)}
                        className="h-7 px-2 text-[11px] shrink-0"
                      >
                        {dict.studio.cancelJob}
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>

      {/* Right Dominant Stage: Primary Artboard */}
      <div className="space-y-3 lg:col-span-7">
        {gpuWarning && (
          <div
            role="status"
            className="flex items-start gap-2 rounded-lg border border-[#E5D0AD] bg-[#FBF4E8] px-4 py-3 text-xs text-[#8D5B1B]"
          >
            <Clock className="h-4 w-4 shrink-0 mt-0.5" />
            <div>
              <div className="font-semibold">
                {dict.studio.gpuUnavailableTitle}
              </div>
              <p className="mt-0.5">{gpuWarning}</p>
            </div>
          </div>
        )}

        <div className="rounded-lg border border-[#E5E0D6] bg-[#FFFFFF] overflow-hidden">
          {/* Artboard Top Strip */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E5E0D6] px-5 py-3">
            <div className="flex items-center gap-2">
              {user.role === "admin" &&
                (activeManagedWorker ? (
                  <Badge variant="sage" className="font-mono">
                    {activeManagedWorker.gpu_type} · {activeManagedWorker.status}
                  </Badge>
                ) : (
                  <Badge variant="neutral">{dict.studio.workerStandby}</Badge>
                ))}
              {focusedJob && (
                <>
                  {statusBadge(focusedJob.status)}
                  <span className="font-mono text-xs text-[#62666F] tabular-nums">
                    {focusedJob.variant} · {focusedJob.params.width}×
                    {focusedJob.params.height}
                  </span>
                </>
              )}
            </div>

            {focusedJob && (
              <div className="flex items-center gap-2">
                <span className="font-mono text-xs font-medium text-[#1A1D24] tabular-nums">
                  {Math.round(focusedJob.progress * 100)}%
                </span>
                {(focusedJob.status === "completed" ||
                  focusedJob.status === "failed" ||
                  focusedJob.status === "cancelled") && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => handleReuseJobParams(focusedJob)}
                    className="h-7 px-2.5 text-[11px]"
                  >
                    <SlidersHorizontal className="h-3 w-3" />
                    {dict.studio.reuseParams}
                  </Button>
                )}
                {(focusedJob.status === "queued" ||
                  focusedJob.status === "booting") &&
                  (focusedJob.user_id === user.id || user.role === "admin") && (
                    <Button
                      variant="destructiveOutline"
                      size="sm"
                      disabled={cancellingId === focusedJob.id}
                      onClick={() => void handleCancelJob(focusedJob.id)}
                      className="h-7 px-2.5 text-[11px]"
                    >
                      {dict.studio.cancelJob}
                    </Button>
                  )}
              </div>
            )}
          </div>

          {/* Artboard Canvas */}
          <div className="p-5">
            {focusedJob ? (
              <div className="space-y-4">
                {focusedJob.status !== "failed" &&
                  focusedJob.status !== "cancelled" &&
                  focusedJob.status !== "completed" && (
                    <div className="space-y-2">
                      <div className="grid grid-cols-4 gap-2 text-[11px]">
                        {dict.studio.stages.map((label, idx) => {
                          const done = stepStageIndex > idx;
                          const current = stepStageIndex === idx;
                          return (
                            <div
                              key={label}
                              className={cn(
                                "rounded-md border px-2.5 py-1.5 text-center transition-colors",
                                done &&
                                  "border-[#BBD8C9] bg-[#ECF5F0] text-[#2F6F52]",
                                current &&
                                  "border-[#ECC5BD] bg-[#FDF1EE] text-[#C85642] font-medium",
                                !done &&
                                  !current &&
                                  "border-[#E5E0D6] bg-[#FAF8F4] text-[#62666F]"
                              )}
                            >
                              {label}
                            </div>
                          );
                        })}
                      </div>
                      <div className="h-1 w-full overflow-hidden rounded-full bg-[#E5E0D6]">
                        <div
                          className="h-full rounded-full bg-[#C85642] transition-all duration-300"
                          style={{
                            width: `${Math.max(
                              focusedJob.status === "queued" ? 8 : 16,
                              Math.round(focusedJob.progress * 100)
                            )}%`,
                          }}
                        />
                      </div>
                    </div>
                  )}

                {focusedJob.status === "failed" && focusedJob.error_msg && (
                  <div className="flex items-start gap-2 rounded-md border border-[#EBC1BC] bg-[#FDF0EE] px-3 py-2.5 text-xs text-[#B43B2E]">
                    <XCircle className="h-4 w-4 shrink-0 mt-0.5" />
                    <span className="break-all">{focusedJob.error_msg}</span>
                  </div>
                )}

                {focusedJob.image_ids.length > 0 ? (
                  <div className="space-y-3">
                    <div
                      className={cn(
                        "grid gap-3",
                        focusedJob.image_ids.length === 1
                          ? "grid-cols-1"
                          : "grid-cols-2"
                      )}
                    >
                      {focusedJob.image_ids.map((imgId) => (
                        <div
                          key={imgId}
                          className="overflow-hidden rounded-lg border border-[#E5E0D6] bg-[#F2EFE9]"
                        >
                          <button
                            type="button"
                            onClick={() => setPreviewImageId(imgId)}
                            title={dict.studio.zoomPreview}
                            aria-label={dict.studio.zoomPreview}
                            className="group/img relative block w-full cursor-zoom-in focus:outline-none"
                          >
                            <img
                              src={`/api/images/${imgId}/original`}
                              alt={focusedJob.params.prompt}
                              className="max-h-[580px] w-full object-contain mx-auto"
                            />
                            <span className="absolute right-2.5 top-2.5 inline-flex items-center gap-1 rounded-full bg-[#1A1D24]/65 px-2.5 py-1 text-[11px] font-medium text-white opacity-0 transition-opacity group-hover/img:opacity-100">
                              <Maximize2 className="h-3 w-3" />
                              {dict.studio.zoomPreview}
                            </span>
                          </button>
                          <div className="flex items-center justify-between border-t border-[#E5E0D6] bg-[#FFFFFF] px-3.5 py-2 text-xs">
                            <span className="font-mono text-[#62666F] tabular-nums">
                              seed {focusedJob.params.seed}
                            </span>
                            <div className="flex items-center gap-3">
                              <a
                                href={`/api/images/${imgId}/original`}
                                download={`colab-canvas-${imgId.slice(0, 8)}.png`}
                                className="inline-flex items-center gap-1 font-medium text-[#3E5C76] hover:underline"
                              >
                                <Download className="h-3.5 w-3.5" />
                                {dict.studio.downloadPng}
                              </a>
                              <button
                                type="button"
                                onClick={onOpenGallery}
                                className="inline-flex items-center gap-1 font-medium text-[#1A1D24] hover:underline"
                              >
                                {dict.studio.toGallery}
                                <ExternalLink className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                ) : focusedJob.status === "failed" ||
                  focusedJob.status === "cancelled" ? (
                  <div className="flex min-h-[420px] flex-col items-center justify-center rounded-lg border border-dashed border-[#D4CEC2] bg-[#FAF8F4] p-8 text-center">
                    {focusedJob.status === "failed" ? (
                      <XCircle className="h-7 w-7 text-[#B43B2E]" />
                    ) : (
                      <Ban className="h-7 w-7 text-[#62666F]" />
                    )}
                    <p className="mt-3 text-sm font-medium text-[#1A1D24]">
                      {focusedJob.status === "failed"
                        ? dict.studio.failedHint
                        : dict.studio.cancelledHint}
                    </p>
                    <p className="mt-1.5 max-w-md text-xs text-[#62666F] line-clamp-2">
                      {focusedJob.params.prompt}
                    </p>
                    <div className="mt-5 flex flex-wrap items-center justify-center gap-2.5">
                      <Button
                        size="sm"
                        disabled={
                          retryingId === focusedJob.id ||
                          queueFull ||
                          remainingQuota < (focusedJob.params.batch_size || 1)
                        }
                        onClick={() => void handleRetryJob(focusedJob)}
                      >
                        {retryingId === focusedJob.id ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RotateCcw className="h-3.5 w-3.5" />
                        )}
                        {dict.studio.retryJob}
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => handleReuseJobParams(focusedJob)}
                      >
                        <SlidersHorizontal className="h-3.5 w-3.5" />
                        {dict.studio.reuseParams}
                      </Button>
                    </div>
                  </div>
                ) : (
                  <div className="flex min-h-[420px] flex-col items-center justify-center rounded-lg border border-dashed border-[#D4CEC2] bg-[#FAF8F4] p-8 text-center">
                    <Loader2 className="h-6 w-6 animate-spin text-[#C85642]" />
                    <p className="mt-3 text-sm font-medium text-[#1A1D24]">
                      {focusedJob.stage_detail
                        ? focusedJob.stage_detail
                        : focusedJob.status === "queued"
                        ? dict.studio.stageQueued
                        : focusedJob.status === "booting"
                        ? dict.studio.stageBooting
                        : focusedJob.status === "running"
                        ? interpolate(dict.studio.stageRunning, {
                            pct: Math.round(focusedJob.progress * 100),
                          })
                        : interpolate(dict.studio.stageEmpty, {
                            status: dict.studio.status[focusedJob.status],
                          })}
                    </p>
                    <p className="mt-1.5 max-w-md text-xs text-[#62666F] line-clamp-2">
                      {focusedJob.params.prompt}
                    </p>
                  </div>
                )}
              </div>
            ) : (
              <div className="flex min-h-[480px] flex-col items-center justify-center rounded-lg border border-dashed border-[#D4CEC2] bg-[#FAF8F4] px-6 py-10 text-center">
                <h2 className="font-display text-2xl font-semibold text-[#1A1D24]">
                  {dict.studio.stageIdleTitle}
                </h2>
                <p className="mt-1.5 text-xs text-[#62666F]">
                  {dict.studio.stageIdleSubtitle}
                </p>

                <div className="mt-6 grid w-full max-w-lg grid-cols-1 gap-2 sm:grid-cols-2">
                  {dict.studio.starterPrompts.map((chip) => (
                    <button
                      key={chip.label}
                      type="button"
                      onClick={() => {
                        setPrompt(chip.prompt);
                        promptRef.current?.focus();
                      }}
                      className="rounded-md border border-[#E5E0D6] bg-[#FFFFFF] px-3.5 py-2.5 text-left transition-colors hover:border-[#C85642] hover:bg-[#FDF1EE]/40"
                    >
                      <div className="text-xs font-medium text-[#1A1D24]">
                        {chip.label}
                      </div>
                      <div className="mt-0.5 truncate text-[11px] text-[#62666F]">
                        {chip.prompt}
                      </div>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
      {/* Full-size Preview Modal */}
      <Dialog
        open={previewImageId !== null}
        onOpenChange={(open) => {
          if (!open) setPreviewImageId(null);
        }}
      >
        <DialogContent className="max-w-4xl p-0 overflow-hidden">
          {previewImageId && (
            <>
              <DialogHeader className="px-5 py-3">
                <DialogTitle className="font-mono text-xs">
                  {focusedJob?.variant ?? "image"} · #{previewImageId.slice(0, 8)}
                </DialogTitle>
              </DialogHeader>
              <div className="flex items-center justify-center bg-[#F2EFE9] p-4">
                <img
                  src={`/api/images/${previewImageId}/original`}
                  alt={focusedJob?.params.prompt ?? "Generated preview"}
                  className="max-h-[78vh] w-auto rounded border border-[#E5E0D6] object-contain"
                />
              </div>
            </>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}

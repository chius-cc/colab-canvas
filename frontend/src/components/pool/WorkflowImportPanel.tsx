import { useMemo, useState, type FormEvent } from "react";
import { Trash2, Upload } from "lucide-react";
import { useI18n } from "@/i18n";
import { ApiError, workflowsApi } from "@/lib/api";
import {
  ALLOWED_GPU_TIERS,
  type GpuTier,
  type ImportWeightInput,
  type NodeBinding,
  type WorkflowBindings,
  type WorkflowManifest,
  type WorkflowNodeInfo,
} from "@/types/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

interface WorkflowImportPanelProps {
  workflows: WorkflowManifest[];
  onChanged: () => Promise<void>;
}

type BindingKey =
  | "positive"
  | "negative"
  | "width"
  | "height"
  | "seed"
  | "steps"
  | "cfg"
  | "sampler_name"
  | "scheduler";

const BINDING_FIELDS: BindingKey[] = [
  "positive",
  "negative",
  "width",
  "height",
  "seed",
  "steps",
  "cfg",
  "sampler_name",
  "scheduler",
];

function firstBinding(
  bindings: WorkflowBindings,
  key: BindingKey
): NodeBinding | null {
  if (key === "positive") return bindings.positive ?? null;
  if (key === "negative") return bindings.negative ?? null;
  const value = bindings[key];
  if (Array.isArray(value)) return value[0] ?? null;
  return null;
}

function extraBindings(
  bindings: WorkflowBindings,
  key: BindingKey
): NodeBinding[] {
  if (key === "positive" || key === "negative") return [];
  const value = bindings[key];
  return Array.isArray(value) ? value.slice(1) : [];
}

const EMPTY_WEIGHT: ImportWeightInput = {
  repo_id: "",
  revision: "",
  filename: "",
  target_dir: "diffusion_models",
  sha256: "",
};

function weightIsFilled(weight: ImportWeightInput): boolean {
  return Boolean(
    weight.repo_id.trim() &&
      (weight.filename ?? "").trim() &&
      (weight.target_dir ?? "").trim() &&
      weight.sha256.trim()
  );
}

function withBinding(
  bindings: WorkflowBindings,
  key: BindingKey,
  next: NodeBinding | null
): WorkflowBindings {
  if (key === "positive") {
    return { ...bindings, positive: next ?? bindings.positive };
  }
  if (key === "negative") {
    return { ...bindings, negative: next };
  }
  const existing = Array.isArray(bindings[key])
    ? (bindings[key] as NodeBinding[])
    : [];
  if (!next) {
    return {
      ...bindings,
      [key]: key === "width" || key === "height" ? existing.slice(1) : [],
    };
  }
  const rest = existing
    .slice(1)
    .filter((item) => item.node !== next.node || item.input !== next.input);
  return { ...bindings, [key]: [next, ...rest] };
}

export function WorkflowImportPanel({
  workflows,
  onChanged,
}: WorkflowImportPanelProps) {
  const { dict } = useI18n();
  const [fileName, setFileName] = useState("");
  const [graph, setGraph] = useState<Record<string, unknown> | null>(null);
  const [nodes, setNodes] = useState<WorkflowNodeInfo[]>([]);
  const [bindings, setBindings] = useState<WorkflowBindings | null>(null);
  const [workflowId, setWorkflowId] = useState("custom-workflow");
  const [name, setName] = useState("");
  const [commit, setCommit] = useState("4a4b3409792d499cc36626d76a24fe425f40b5e7");
  const [gpu, setGpu] = useState<GpuTier>("L4");
  const [variantLabel, setVariantLabel] = useState("Default");
  const [steps, setSteps] = useState(20);
  const [cfg, setCfg] = useState(7);
  const [sampler, setSampler] = useState("euler");
  const [scheduler, setScheduler] = useState("normal");
  const [replaceId, setReplaceId] = useState<string | null>(null);
  const [reuseWeightsFrom, setReuseWeightsFrom] = useState("");
  const [weight, setWeight] = useState<ImportWeightInput>(EMPTY_WEIGHT);
  const [sharedWeights, setSharedWeights] = useState<ImportWeightInput[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const imported = useMemo(
    () => workflows.filter((item) => item.imported),
    [workflows]
  );

  const bindingLabel = (key: BindingKey): string => {
    switch (key) {
      case "positive":
        return dict.pool.workflowPositive;
      case "negative":
        return dict.pool.workflowNegative;
      case "width":
        return dict.pool.workflowWidth;
      case "height":
        return dict.pool.workflowHeight;
      case "seed":
        return dict.pool.workflowSeed;
      case "steps":
        return dict.pool.workflowStepsBind;
      case "cfg":
        return dict.pool.workflowCfgBind;
      case "sampler_name":
        return dict.pool.workflowSamplerBind;
      case "scheduler":
        return dict.pool.workflowSchedulerBind;
    }
  };

  const inspectGraph = async (parsed: Record<string, unknown>) => {
    setBusy("inspect");
    setError(null);
    try {
      const result = await workflowsApi.inspect(parsed);
      setNodes(result.nodes);
      setBindings(result.suggested_bindings);
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : dict.pool.workflowNeedInspect);
    } finally {
      setBusy(null);
    }
  };

  const handleFile = async (file: File | null) => {
    setSuccess(null);
    setError(null);
    setReplaceId(null);
    if (!file) {
      setGraph(null);
      setNodes([]);
      setBindings(null);
      setFileName("");
      return;
    }
    setFileName(file.name);
    try {
      const parsed = JSON.parse(await file.text()) as Record<string, unknown>;
      setGraph(parsed);
      if (!name) {
        setName(file.name.replace(/\.json$/i, ""));
      }
      await inspectGraph(parsed);
    } catch {
      setError(dict.pool.workflowNeedFile);
    }
  };

  const updateBinding = (key: BindingKey, nodeId: string, inputName: string) => {
    if (!bindings) return;
    if (!nodeId || !inputName) {
      setBindings(
        withBinding(
          bindings,
          key,
          key === "negative" || key === "sampler_name" || key === "scheduler"
            ? null
            : firstBinding(bindings, key)
        )
      );
      return;
    }
    setBindings(withBinding(bindings, key, { node: nodeId, input: inputName }));
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setSuccess(null);
    if (!graph) {
      setError(dict.pool.workflowNeedFile);
      return;
    }
    if (!bindings) {
      setError(dict.pool.workflowNeedInspect);
      return;
    }
    const payload = {
      id: replaceId ?? workflowId.trim(),
      name: name.trim(),
      description: fileName,
      comfyui_commit: commit.trim(),
      default_gpu: gpu,
      workflow_api: graph,
      bindings,
      variant_id: "default",
      variant_label: variantLabel.trim() || "Default",
      steps,
      cfg,
      sampler_name: sampler,
      scheduler,
      reuse_weights_from: reuseWeightsFrom || null,
      weight: weightIsFilled(weight)
        ? {
            repo_id: weight.repo_id.trim(),
            revision: weight.revision?.trim() || null,
            filename: weight.filename?.trim(),
            target_dir: weight.target_dir?.trim(),
            sha256: weight.sha256.trim(),
          }
        : null,
      shared_weights: sharedWeights.filter(weightIsFilled).map((item) => ({
        repo_id: item.repo_id.trim(),
        revision: item.revision?.trim() || null,
        filename: item.filename?.trim(),
        target_dir: item.target_dir?.trim(),
        sha256: item.sha256.trim(),
      })),
    };
    setBusy(replaceId ? "replace" : "import");
    try {
      if (replaceId) {
        await workflowsApi.replace(replaceId, payload);
        setSuccess(dict.pool.workflowReplacedMsg);
      } else {
        await workflowsApi.importWorkflow(payload);
        setSuccess(dict.pool.workflowImportedMsg);
      }
      await onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : dict.pool.workflowMemberDenied);
    } finally {
      setBusy(null);
    }
  };

  const handleDelete = async (id: string) => {
    setBusy(`delete:${id}`);
    setError(null);
    setSuccess(null);
    try {
      await workflowsApi.remove(id);
      if (replaceId === id) setReplaceId(null);
      setSuccess(dict.pool.workflowDeletedMsg);
      await onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : dict.pool.workflowMemberDenied);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
      <form
        onSubmit={(event) => void handleSubmit(event)}
        className="space-y-3 rounded-lg border border-[#E5E0D6] bg-[#FFFFFF] p-4 lg:col-span-6"
      >
        <h2 className="text-sm font-semibold text-[#1A1D24]">
          {dict.pool.workflowFormTitle}
        </h2>
        <p className="text-[11px] leading-relaxed text-[#62666F]">
          {dict.pool.workflowFormHint}
        </p>
        {error && (
          <p className="rounded-md border border-[#E8C4BC] bg-[#FBF1EE] px-3 py-2 text-xs text-[#8A3B2A]">
            {error}
          </p>
        )}
        {success && (
          <p className="rounded-md border border-[#C9D7C4] bg-[#F3F7F1] px-3 py-2 text-xs text-[#2F5D32]">
            {success}
          </p>
        )}
        <div className="space-y-1">
          <Label htmlFor="workflow-file">{dict.pool.workflowFile}</Label>
          <Input
            id="workflow-file"
            type="file"
            accept="application/json,.json"
            onChange={(event) => void handleFile(event.target.files?.[0] ?? null)}
          />
        </div>
        <div className="grid grid-cols-2 gap-2.5">
          <div className="space-y-1">
            <Label htmlFor="workflow-id">{dict.pool.workflowId}</Label>
            <Input
              id="workflow-id"
              className="font-mono text-xs"
              value={replaceId ?? workflowId}
              disabled={Boolean(replaceId)}
              onChange={(event) => setWorkflowId(event.target.value)}
              required
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="workflow-name">{dict.pool.workflowName}</Label>
            <Input
              id="workflow-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              required
            />
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2.5">
          <div className="space-y-1">
            <Label htmlFor="workflow-commit">{dict.pool.workflowCommit}</Label>
            <Input
              id="workflow-commit"
              className="font-mono text-xs"
              value={commit}
              onChange={(event) => setCommit(event.target.value)}
              required
            />
          </div>
          <div className="space-y-1">
            <Label>{dict.pool.workflowGpu}</Label>
            <Select value={gpu} onValueChange={(value) => setGpu(value as GpuTier)}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {ALLOWED_GPU_TIERS.map((tier) => (
                  <SelectItem key={tier} value={tier}>
                    {tier}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2.5">
          <div className="space-y-1">
            <Label htmlFor="workflow-variant">{dict.pool.workflowVariant}</Label>
            <Input
              id="workflow-variant"
              value={variantLabel}
              onChange={(event) => setVariantLabel(event.target.value)}
            />
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <div className="space-y-1">
              <Label htmlFor="workflow-steps">{dict.pool.workflowSteps}</Label>
              <Input
                id="workflow-steps"
                type="number"
                min={1}
                max={60}
                value={steps}
                onChange={(event) => setSteps(Number(event.target.value))}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="workflow-cfg">{dict.pool.workflowCfg}</Label>
              <Input
                id="workflow-cfg"
                type="number"
                min={1}
                max={12}
                step={0.1}
                value={cfg}
                onChange={(event) => setCfg(Number(event.target.value))}
              />
            </div>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2.5">
          <div className="space-y-1">
            <Label>{dict.pool.workflowSampler}</Label>
            <Select value={sampler} onValueChange={setSampler}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {["euler", "euler_ancestral", "er_sde", "dpmpp_2m_sde_gpu"].map(
                  (item) => (
                    <SelectItem key={item} value={item}>
                      {item}
                    </SelectItem>
                  )
                )}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label>{dict.pool.workflowScheduler}</Label>
            <Select value={scheduler} onValueChange={setScheduler}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {["simple", "normal", "karras"].map((item) => (
                  <SelectItem key={item} value={item}>
                    {item}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
        <div className="space-y-1">
          <Label>{dict.pool.workflowReuseWeights}</Label>
          <Select
            value={reuseWeightsFrom || "__none__"}
            onValueChange={(value) =>
              setReuseWeightsFrom(value === "__none__" ? "" : value)
            }
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="__none__">{dict.pool.workflowReuseNone}</SelectItem>
              {workflows.map((item) => (
                <SelectItem key={item.id} value={item.id}>
                  {item.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-2 rounded-md border border-[#E5E0D6] bg-[#FAF8F4] p-3">
          <h3 className="text-xs font-semibold text-[#1A1D24]">
            {dict.pool.workflowCustomWeight}
          </h3>
          <div className="grid grid-cols-2 gap-2">
            {(
              [
                ["repo_id", dict.pool.workflowRepoId],
                ["revision", dict.pool.workflowRevision],
                ["filename", dict.pool.workflowFilename],
                ["target_dir", dict.pool.workflowTargetDir],
                ["sha256", dict.pool.workflowSha256],
              ] as const
            ).map(([field, label]) => (
              <div key={field} className="space-y-1">
                <Label className="text-[11px]">{label}</Label>
                <Input
                  className="font-mono text-xs"
                  value={String(weight[field] ?? "")}
                  onChange={(event) =>
                    setWeight((prev) => ({ ...prev, [field]: event.target.value }))
                  }
                />
              </div>
            ))}
          </div>
          {sharedWeights.map((item, index) => (
            <div key={`shared-${index}`} className="space-y-2 border-t border-[#E5E0D6] pt-2">
              <p className="text-[11px] font-medium text-[#1A1D24]">
                {dict.pool.workflowSharedWeight}
              </p>
              <div className="grid grid-cols-2 gap-2">
                {(
                  [
                    ["repo_id", dict.pool.workflowRepoId],
                    ["revision", dict.pool.workflowRevision],
                    ["filename", dict.pool.workflowFilename],
                    ["target_dir", dict.pool.workflowTargetDir],
                    ["sha256", dict.pool.workflowSha256],
                  ] as const
                ).map(([field, label]) => (
                  <div key={field} className="space-y-1">
                    <Label className="text-[11px]">{label}</Label>
                    <Input
                      className="font-mono text-xs"
                      value={String(item[field] ?? "")}
                      onChange={(event) =>
                        setSharedWeights((prev) =>
                          prev.map((row, rowIndex) =>
                            rowIndex === index
                              ? { ...row, [field]: event.target.value }
                              : row
                          )
                        )
                      }
                    />
                  </div>
                ))}
              </div>
            </div>
          ))}
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() =>
              setSharedWeights((prev) => [
                ...prev,
                { ...EMPTY_WEIGHT, target_dir: "vae" },
              ])
            }
          >
            {dict.pool.workflowAddSharedWeight}
          </Button>
        </div>

        {bindings && nodes.length > 0 && (
          <div className="space-y-2 rounded-md border border-[#E5E0D6] bg-[#FAF8F4] p-3">
            <h3 className="text-xs font-semibold text-[#1A1D24]">
              {dict.pool.workflowBindTitle}
            </h3>
            <p className="text-[11px] text-[#62666F]">{dict.pool.workflowBindHint}</p>
            {BINDING_FIELDS.map((key) => {
              const current = firstBinding(bindings, key);
              const extras = extraBindings(bindings, key);
              const selectedNode = nodes.find((node) => node.id === current?.node);
              return (
                <div key={key} className="space-y-1">
                <div className="grid grid-cols-3 items-center gap-2">
                  <Label className="text-[11px]">{bindingLabel(key)}</Label>
                  <Select
                    value={
                      current?.node ??
                      (key === "sampler_name" || key === "scheduler"
                        ? "__builtin__"
                        : "")
                    }
                    onValueChange={(nodeId) => {
                      if (nodeId === "__builtin__") {
                        updateBinding(key, "", "");
                        return;
                      }
                      const node = nodes.find((item) => item.id === nodeId);
                      updateBinding(key, nodeId, node?.inputs[0] ?? "");
                    }}
                  >
                    <SelectTrigger className="h-8 text-xs">
                      <SelectValue placeholder="node" />
                    </SelectTrigger>
                    <SelectContent>
                      {(key === "sampler_name" || key === "scheduler") && (
                        <SelectItem value="__builtin__">
                          {dict.pool.workflowKeepBuiltin}
                        </SelectItem>
                      )}
                      {nodes.map((node) => (
                        <SelectItem key={node.id} value={node.id}>
                          {node.id} · {node.class_type}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select
                    value={current?.input ?? ""}
                    onValueChange={(inputName) =>
                      updateBinding(key, current?.node ?? "", inputName)
                    }
                  >
                    <SelectTrigger className="h-8 text-xs">
                      <SelectValue placeholder="input" />
                    </SelectTrigger>
                    <SelectContent>
                      {(selectedNode?.inputs ?? []).map((inputName) => (
                        <SelectItem key={inputName} value={inputName}>
                          {inputName}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                {extras.length > 0 && (
                  <p className="pl-[33%] font-mono text-[10px] text-[#62666F]">
                    {extras
                      .map((item) => `${item.node}.${item.input}`)
                      .join(", ")}
                  </p>
                )}
                </div>
              );
            })}
          </div>
        )}

        <Button type="submit" size="sm" disabled={busy !== null} className="w-full">
          <Upload className="h-3.5 w-3.5" />
          {replaceId
            ? busy === "replace"
              ? dict.pool.workflowReplacing
              : dict.pool.workflowReplace
            : busy === "import"
              ? dict.pool.workflowSubmitting
              : dict.pool.workflowSubmit}
        </Button>
      </form>

      <div className="rounded-lg border border-[#E5E0D6] bg-[#FFFFFF] lg:col-span-6">
        <div className="border-b border-[#E5E0D6] px-4 py-3">
          <h2 className="text-sm font-semibold text-[#1A1D24]">
            {dict.pool.tabs.workflows}
          </h2>
        </div>
        {imported.length === 0 ? (
          <div className="px-4 py-12 text-center text-xs text-[#62666F]">
            {dict.pool.workflowEmpty}
          </div>
        ) : (
          <ul className="divide-y divide-[#E5E0D6]">
            {imported.map((item) => (
              <li
                key={item.id}
                className="flex items-center justify-between gap-3 px-4 py-3"
              >
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs font-semibold text-[#1A1D24]">
                      {item.name}
                    </span>
                    <Badge variant="slate" className="text-[10px]">
                      {dict.pool.workflowImportedBadge}
                    </Badge>
                    <code className="font-mono text-[11px] text-[#62666F]">
                      {item.id}
                    </code>
                  </div>
                  <p className="truncate text-[11px] text-[#62666F]">
                    {item.description || item.comfyui_commit}
                  </p>
                </div>
                <div className="flex shrink-0 gap-2">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-7 px-2.5 text-[11px]"
                    onClick={() => {
                      setReplaceId(item.id);
                      setWorkflowId(item.id);
                      setName(item.name);
                      setCommit(item.comfyui_commit);
                      if (
                        item.default_gpu === "L4" ||
                        item.default_gpu === "A100" ||
                        item.default_gpu === "G4"
                      ) {
                        setGpu(item.default_gpu);
                      }
                    }}
                  >
                    {dict.pool.workflowLoadExisting}
                  </Button>
                  <Button
                    type="button"
                    variant="destructiveOutline"
                    size="sm"
                    className="h-7 px-2.5 text-[11px]"
                    disabled={busy === `delete:${item.id}`}
                    onClick={() => void handleDelete(item.id)}
                  >
                    <Trash2 className="h-3 w-3" />
                    {dict.pool.workflowDelete}
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
        <ul className="divide-y divide-[#E5E0D6] border-t border-[#E5E0D6]">
          {workflows
            .filter((item) => !item.imported)
            .map((item) => (
              <li key={item.id} className="flex items-center justify-between px-4 py-2">
                <span className="text-xs text-[#1A1D24]">{item.name}</span>
                <Badge variant="neutral" className="text-[10px]">
                  {dict.pool.workflowBuiltinBadge}
                </Badge>
              </li>
            ))}
        </ul>
      </div>
    </div>
  );
}

# `colab-canvas` 系统架构设计

> **项目定位**：Bring Your Own Paid Colab Accounts — Self-Hosted AI Art Studio & Colab GPU Pool
> **代码仓库**：`github.com/chius-cc/colab-canvas`
> **文档状态**：v0.3.0 架构（对齐当前代码；Drive / P0-4 仍延期；成员读隔离已落地）

---

## 1. 项目定位与核心原则

`colab-canvas` 是一个自托管的 AI 绘图工作台：常驻 WebUI 运行在一台小 VPS 上，GPU 算力按需从使用者**自己的付费 Google Colab 账号**里临时借用。当前主存储是**本地磁盘**；Google Drive 适配器代码仍在仓库中，但 P0-4 继续延期。

### 核心原则

1. **控制面常驻、算力面按需**：控制面（FastAPI + SQLite + React SPA）单容器常驻（预期 ~150–250 MB 内存）；没有任务时 **0 台活跃 Colab VM = 0 CU/h**。浏览画廊、改参数、看队列都不会触发开机。
2. **算力账号与存储账号解耦**：Colab 账号只提供临时 GPU；原图写入主存储。当前默认主存储为本地盘：控制面保留 WebP 缩略图、SQLite 元数据、原图与待处理 outbox。
3. **全链路异步**：`POST /api/jobs` 立即返回 `job_id`，进度通过 SSE 推送，规避 Cloudflare 100 秒超时（524）。
4. **失败默认安全（Fail-safe Billing）**：任何一环（控制面崩溃、VPS 重启、网络中断）失效，都必须有**另一层**保证 GPU 被释放；且绝不误停使用者手动开的 Colab 会话。

> [!WARNING]
> **服务条款风险（已知、接受、需明示）**：Colab 条款不允许“使用多个账号规避资源限制”，并对把运行时作为 Web 服务对外提供有限制。因此：
> - 默认调度为**轮换（Rollover）**：一个账号余额低于底线才切到下一个，**不做跨账号并发**；
> - README 明确要求每个账号必须是**使用者本人的付费订阅**；
> - 触发风控时的典型后果是对应账号 Colab 受限，部署者需自行评估。

---

## 2. 总体系统拓扑

```mermaid
flowchart LR
    User["User Browser (WebUI)"] -->|"HTTPS / SSE"| CF["Cloudflare (Tunnel + Optional Access)"]
    CF -->|"cloudflared to 127.0.0.1"| App["VPS Container (FastAPI + React SPA + SQLite)"]

    App -->|"In-process colab_cli.client (assign / list / unassign / ccu-info)"| ColabAPI["Colab Backend (per-account ADC)"]
    App -->|"Single multiplexed SSH (ControlMaster) via colab ssh --proxy-mode"| VM["Colab GPU VM (Headless ComfyUI :8188 + Watchdog :8189)"]
    App -->|"colab exec (Jupyter kernel channel)"| VM
    ColabAPI -.->|"Provision / Release"| VM
    VM -.->|"In-VM runtime.unassign (fail-safe)"| ColabAPI

    App -->|"Thumbnails + originals + metadata + outbox"| LocalDisk["Primary Storage: VPS Local Disk /data"]
    App -.->|"Drive adapter present, P0-4 deferred"| Drive["Google Drive (not the current product path)"]
```

---

## 3. 核心子系统设计

### 3.1 Colab Gateway & Account Pool（多账号算力池）

**审计结论**：`colab --config` **只隔离 `sessions.json`**。以下路径在 0.8.0 中写死于 `~`，多账号共用会串台：`~/.config/colab-cli/settings.json`、`~/.config/colab-cli/history/<session>.jsonl`、`~/.config/colab-cli/colab.log`（DEBUG 级、无轮转），以及 `~/.ssh/id_ed25519.pub` 公钥查找。因此采用 **“库优先 + 子进程 HOME 隔离”**：

- **控制类操作走进程内库调用**（不起子进程、不解析 stdout）：
  ```python
  from google.oauth2.credentials import Credentials
  from google.auth.transport.requests import AuthorizedSession
  from colab_cli.client import Client, Prod

  creds = Credentials.from_authorized_user_info(decrypted_adc_json)  # 每账号一份
  client = Client(Prod(), AuthorizedSession(creds))
  client.assign(...)                     # 开机（L4 / 已授权的 A100 或 G4）
  client.list_assignments()              # 对账
  client.unassign(endpoint)              # 停机
  client.get_consumption_user_info()     # 余额 / 消耗速率 / 活跃分配数
  ```
  `colab_cli.client` 是**内部 API**：依赖锁定 `google-colab-cli==0.8.0`，升级前必须重跑 Phase 0 的集成脚本。全部调用封装在 `backend/app/colab/gateway.py`，业务层不直接 import `colab_cli`。
- **只有 SSH 代理需要子进程**，并强制每账号独立 HOME：
  ```bash
  HOME=/data/accounts/<id>/home \
    GOOGLE_APPLICATION_CREDENTIALS=/data/accounts/<id>/home/adc.json \
    python -m colab_cli.cli --auth adc --config /data/accounts/<id>/home/sessions.json \
    ssh --proxy-mode -s <session> --identity /data/ssh/id_ed25519
  ```
  每个账号 HOME 下预置 `settings.json`：`{"enable_update_check": false}`（否则每日升级横幅会写入 stdout）；`colab.log` 由后台任务按大小轮转。
- **凭据**：Authorized User ADC JSON，按下列 scopes 签发（`openid`、`cloud-platform` 是 gcloud 自身要求，`userinfo.email` 是 session backend 要求）：
  ```bash
  gcloud auth application-default login \
    --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory
  ```
  这份 JSON 持有 `cloud-platform` 级刷新令牌，**等同账号 GCP 全权**：入库时用 `CANVAS_SECRET_KEY`（Fernet）加密，只在需要时解密到账号 HOME（`0600`），任何 API 都不返回其内容，仅管理员可导入。
- **调度（轮换）**：按管理员设定的 `priority` 选第一个健康账号；`balance < min_balance_cu`（默认 `5.0`）的账号不再用于新开机。余额轮询：空闲时每 10 分钟，有活跃 Worker 时每 1 分钟。
- **开机错误映射**（来自 `client.assign` 行为）：
  | 后端返回 | 含义 | 处理 |
  | :--- | :--- | :--- |
  | `412`（`TooManyAssignmentsError`） | 活跃会话过多 / 临时容量不足 | 换下一个账号重试；全部失败则任务保持排队并在 SSE 提示“GPU 暂不可用” |
  | `400` | 该账号无此卡权限 | 账号标记 `unsupported_gpus`，换下一个账号 |
  | `502/503/504` / 读超时 | 后端抖动 | 使用 `COLAB_ASSIGN_RETRIES`；**已决定默认保持 `4`**。路线图 P0-5 实测记录曾建议 `>=5`，不改代码默认值。 |
  - **禁止回退到 T4**（不支持原生 BF16，Anima 会极慢）；UI 与 API 均不提供 T4。
  - **GPU 档位（v0.3.0）**：允许集合为 `L4` / `A100` / `G4`。成员默认仅 `L4`。管理员默认可使用三档，并可按用户授权。`G4` 是可授权档位，**没有**自动回退。`A100` 仅在请求 `L4` 且管理员打开 `ALLOW_A100_FALLBACK` 时可作为回退。

### 3.2 Worker Manager & Cost Guard（按需启停与三层防烧钱）

- **单 Worker + 全局 FIFO**：全局最多 1 台活跃 GPU（默认 L4，约 `1.54 CU/h`），所有用户任务排队复用同一台暖机 VM。
- **冷启动流水线**：
  1. `client.assign(GPU)` → 记录 `workers(endpoint, account_id, origin=managed)`。
  2. **Bootstrap 走 `colab exec`（Jupyter kernel 通道，不占 SSH 连接）**：执行 `scripts/vm_bootstrap.py`：
     - `git clone` ComfyUI 并 checkout **锁定的 commit**；`pip install -r requirements.txt` 时**排除 torch/torchvision/torchaudio**（复用 Colab 预装 CUDA torch，避免重装数 GB）；
     - 用 `huggingface_hub`（开启 `HF_XET_HIGH_PERFORMANCE=1`；`HF_HUB_ENABLE_HF_TRANSFER` 已弃用）**只下载本次请求所需的变体**（见 3.3）到 `/content/ComfyUI/models/`；
     - 后台启动 ComfyUI（`--listen 127.0.0.1 --port 8188`）；
     - **从 kernel 内 `subprocess.Popen` 启动 Watchdog**，使其继承 kernel 的运行时环境变量（含 `TBE_RUNTIME_ADDR`，SSH 启动的进程不一定有）。
  3. 建立**唯一一条**复用的 SSH 连接（见下），同时转发 `8188`（ComfyUI）与 `8189`（Watchdog）。
- **SSH：单连接复用**。0.8.0 源码中 SSH 并发上限为 `_MAX_SSH_SESSIONS = 5`，服务端还会按套餐返回 `429 already-active-session`（可能只允许 1 条）。因此：
  ```bash
  ssh -N -M -S /data/run/<worker>.sock \
      -i /data/ssh/id_ed25519 -o IdentitiesOnly=yes \
      -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
      -o ControlPersist=no -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
      -o ExitOnForwardFailure=yes \
      -o ProxyCommand="<3.1 中的 HOME 隔离 proxy 命令>" \
      -L 127.0.0.1:<p1>:127.0.0.1:8188 -L 127.0.0.1:<p2>:127.0.0.1:8189 \
      root@colab-runtime
  ```
  *（注：实测必须设 `ControlPersist=no`，否则 `-N -M -S` 会后台派生并让父 `ssh` 进程以 `rc=0` 立即退出，导致进程守护误判断连。）*
  后续需要的远程命令（如拉 LoRA）复用 `-S <sock>`；能走 `colab exec` 的优先走 kernel。隧道守护协程断线后指数退避重连（重连前由库刷新 runtime proxy token）。
- **三层防烧钱（Cost Guard）**：
  1. **控制面空闲计时**：队列清空后倒计时（默认 15 分钟，可配置）→ `client.unassign(endpoint)`。
  2. **VM 内 Watchdog（`scripts/vm_watchdog.py`）**：在 `127.0.0.1:8189` 提供 `POST /heartbeat`、`GET /status`。控制面在“希望 VM 存活”期间每 60 秒发心跳。触发条件：**心跳中断超过 `WATCHDOG_TIMEOUT`（默认 20 分钟）且 ComfyUI `/queue` 为空**，或超过**硬上限 `MAX_LIFETIME`（默认 6 小时）**。触发动作：调用 `google.colab.runtime.unassign()`（底层即 `POST http://$TBE_RUNTIME_ADDR/unassign`）**释放分配**——仅杀 ComfyUI 进程**不会**停止计费。
  3. **对账（Reconcile）**：控制面启动时及每 5 分钟，对每个账号 `list_assignments()` 与 `workers` 表比对：
     - 表中有、后端无 → 标记 `stopped`；
     - 表中 `managed` 且超时无心跳 → `unassign`；
     - **后端有、表中无 → 标记为 `external`，只在界面展示，绝不自动停机**（避免误杀使用者手动开的 notebook）。
  - 外加界面上的 **Emergency Stop**（只对 `managed` Worker 生效）以及实时余额 / 运行时长 / 消耗速率。`origin=external` 的会话只读且不可停止。

### 3.3 Workflow Registry（插件化 ComfyUI 工作流）

```text
workflows/<id>/
├── manifest.yaml        # 变体、权重来源、GPU 要求、表单 Schema、节点绑定规则
└── workflow_api.json    # ComfyUI API Format 图

当前包：anima、z-image-turbo、flux2、qwen-image、hires-fix、img2img
管理员还可把自定义 `workflow_api.json` 导入到数据目录 `imported_workflows/<id>/`，并绑定提示词与采样参数。导入包与内置包共用同一 Registry 与任务队列。
```

- **一个包、变体做成参数**：`variant` 枚举，权重均来自 Hugging Face `circlestone-labs/Anima`（`split_files/` 布局）：
  | 变体 | DiT 文件 | 默认参数 | 用途 |
  | :--- | :--- | :--- | :--- |
  | `turbo`（默认抽卡） | `diffusion_models/anima-turbo-v1.1.safetensors` | 8–12 步，CFG=1 | 高频快速出图 |
  | `aesthetic`（默认精修） | `diffusion_models/anima-aesthetic-v1.1.safetensors` | 约 30 步 | 日常高质量出图 |
  | `base`（管理员可见） | `diffusion_models/anima-base-v1.0.safetensors` | 约 30–35 步 | 未精调底模，多用于 LoRA 训练 / 对照 |
  | 公共 | `text_encoders/qwen_3_06b_base.safetensors`、`vae/qwen_image_vae.safetensors` | — | 所有变体共用 |
  具体文件名、ComfyUI commit 与 SHA256 已写入 `workflows/anima/manifest.yaml`，升级需显式改 manifest。
- **按需拉取**：Worker 记录已缓存的文件；切换变体时只补下缺失文件。切换到不同 ComfyUI commit 的包时，会拆掉当前 Worker 并按该包锁定的 commit 重新 bootstrap。
- **提示词说明**：Anima 使用 Qwen3-0.6B 文本编码器，`(tag:1.3)` / `((tag))` 这类 CLIP 权重语法**不生效**，前端在输入框给出提示，建议 Danbooru 标签 + 自然语言混写。
- **LoRA**：只有**管理员**可登记 LoRA（来源限 Hugging Face / Civitai，Civitai 令牌走环境变量），普通用户只能从已登记列表中选择；文件名清洗、单文件大小上限。管理员登记时可上传可选预览图，列表返回 `preview_url`。管理员可请求预缓存：若已有受管 Worker 在跑，就把权重提前下载到 `/content/ComfyUI/models/loras/`；若当前没有 Worker，只把状态记为 pending，等下一台受管 Worker 就绪后再下载，**不会为预缓存新开 Colab 会话**。任务执行仍按需下载，作为缓存未命中时的回退。提交前把 LoRA patch 进 `workflow_api.json`（支持强度与多 LoRA 串联）。LoRA 目录对已登录用户共享；预览读取要求登录。成员读隔离仍只约束任务、提示词、图库与源图，不把 LoRA 目录当成某个成员的私有数据。
- **Phase 2 工作流包**（默认 GPU 均为 L4，禁止回退 T4）：
  | 包 | 默认变体 | 权重来源 | 锁定 |
  | :--- | :--- | :--- | :--- |
  | `z-image-turbo` | `int8`（另有 `bf16`） | `Comfy-Org/Z-Image-Turbo` | revision `6fc90a3b1b653e935a0d175e260736de25b84df5`，ComfyUI `908b255d84823bcd8449ce149bdd1ef3706a6490` |
  | `flux2` | `klein`（另有 `klein_raw`） | `Comfy-Org/Flux-2-Klein-4B` | revision `5b3abca5c0dc1ecd4eaf3340868d09063fc1c965`，同一 ComfyUI commit |
  | `qwen-image` | `fp8` | `Comfy-Org/Qwen-Image_ComfyUI` | revision `1f12b17be14c89b026c51a91d67c32f84bb047bc`，同一 ComfyUI commit |
  | `hires-fix` | Anima `turbo` / `aesthetic` | `circlestone-labs/Anima` | 与 Anima 相同 SHA256 与 ComfyUI `4a4b3409792d499cc36626d76a24fe425f40b5e7` |
  | `img2img` | Anima `turbo` / `aesthetic` | `circlestone-labs/Anima` | 同上；源图来自本人上传或本人图库，读隔离仍然生效 |
  各文件的 filename、SHA256 与 size 写在对应 `manifest.yaml`。FLUX.2 选用 Klein 4B，以便成员默认 L4 能加载；完整 FLUX.2 Dev 权重体积超出该档位。
- **自定义工作流导入**：仅管理员可 `POST /api/workflows/inspect`、`POST /api/workflows/import`、`PUT /api/workflows/{id}`、`DELETE /api/workflows/{id}`。成员可以在 `GET /api/workflows` 看到已导入工作流并提交任务，但不能导入、替换或删除。内置包不可删除。默认 GPU 仍只能是 L4 / A100 / G4。

### 3.4 Storage Adapter（本地主存储 + Outbox）

- 接口：`put_original(key, stream)`、`get_stream(key, range=None)`、`delete(key)`；实现：`LocalStorage`、`GoogleDriveStorage`。
- **当前产品路径**：`STORAGE_BACKEND` 默认 `local`。主存储是本地盘。P0-4 / Drive 长期授权继续延期；没有管理 API 或 UI 写入 Drive token 或 `root_folder_id`。
- **不使用 `colab drivemount`**：它需要交互授权，且会把文件绑到各个临时算力账号。
- **资产流转（Outbox 模式，不丢图）**：
  1. ComfyUI 出图 → 经隧道拉回 PNG，写入 `/data/outbox/<image_id>.png`（保留完整 PNG 元数据）；
  2. 生成 WebP 缩略图（约 30–80 KB）到 `/data/thumbs/`，写 SQLite（`upload_state=pending`），SSE 通知前端；
  3. 后台上传器把 outbox 推送到主存储，成功后回写 `storage_key` 并置 `upload_state=uploaded`，**确认后才删除 outbox 文件**；失败指数退避重试，超过阈值置 `failed` 并在管理面板告警；
  4. 查看/下载原图：若仍在 outbox 直接读本地，否则从主存储流式透传（支持 HTTP Range）。
- **Google Drive（延期，非当前默认）**：适配器与 mock 测试仍在。若日后启用，方案仍是自建 GCP OAuth 客户端、只申请 `drive.file`、同意屏幕发布为 In production。未完成 P0-4 前保持本地盘。

### 3.5 Auth, Quota & Isolation（双模式鉴权、配额与隔离）

| `AUTH_MODE` | 行为 | 适用场景 |
| :--- | :--- | :--- |
| `cloudflare` | 校验 `Cf-Access-Jwt-Assertion`（团队 JWKS 验签，**同时校验 `aud` 与团队域名**），读取邮箱，首次访问自动建用户 | Cloudflare Zero Trust 后的私人部署 |
| `local` | 内置多用户：首个管理员由环境变量/初始化向导创建；邀请码注册；Argon2 + HttpOnly 签名 Cookie | 通用开源自托管 |
| `hybrid`（默认） | 有合法 CF Access JWT 则直接放行，否则走内置登录 | 自用 + 开源两不误 |

- **网络边界**：本地运行绑定 `127.0.0.1`。Compose 宿主机映射为 `127.0.0.1:8000:8000`。容器内进程可监听 `0.0.0.0` 以便 compose 网内转发，**宿主机不得把应用端口发布到公网**。
- **配额护栏**：单次批量上限 4；每人同时排队任务上限 2；每日出图配额；GPU 档位权限（成员默认只用 L4）。
- **成员读隔离已落地**：成员只能读取自己的任务、提示词、图库缩略图和原图。`GET /api/jobs` 与 `GET /api/images` 对成员强制按本人过滤；按他人 id 读取任务、缩略图或原图返回 403。管理员仍可见全部。
- **写隔离保持**：取消任务、改收藏、删图要求本人或管理员。SSE 已按 `user_id` / `admin_only` 过滤；管理与账号池接口要求管理员。
- **SSE 规范**：响应头 `Cache-Control: no-cache`、`X-Accel-Buffering: no`；每 15–30 秒发送 `: ping` 心跳注释，防止 Cloudflare 空闲断连；前端断线自动重连并带 `Last-Event-ID` 补发。

### 3.6 Frontend 架构与视觉规范

- **技术栈**：React 19 + Vite + TypeScript + Tailwind CSS v4 + shadcn/ui（Radix）+ Lucide；构建产物由 FastAPI 托管（`/assets` + SPA fallback）。前端包版本与后端同为 `0.3.0`。
- **视觉（现代极简工具风 × 轻日系柔色画室感）**：浅暖纸底、白卡片、1px 细线、深墨灰文字、低饱和点缀色；以作品为视觉中心。
- **双语**：界面提供中文 / 英文切换。
- **导航**：绘图 / AI 对话 / 图库 / 管理或个人中心。
- **主要视图**：
  1. **Studio**：变体切换、正负提示词、比例预设、Steps / CFG / Seed、Batch 1–4、LoRA（有预览时显示预览图）、已授权 GPU 档位；草稿持久化；失败任务可重试。
  2. **AI 对话**：OpenAI 兼容助手（`/api/assistant`），管理员配置上游。
  3. **Gallery**：WebP 瀑布流，关键词搜索，按变体 / 收藏筛选；管理员可在全部作品与自己的作品之间切换，成员默认且仅能看到自己的作品。Lightbox 支持方向键；完整参数、原图下载、上传状态，以及 Remix。
  4. **Pool & Admin**（管理员）：账号余额、`managed` / `external` 会话、Emergency Stop、队列、LoRA 登记 / 预览 / 预缓存、邀请码、配额与 GPU 授权，以及按人 CU 估算报表。
  5. **个人中心**（成员）：账号信息、配额、已授权 GPU，以及本人 CU 估算。
- **GPU UI**：可选档为 `L4` / `A100` / `G4`。`frontend/src/` 不得出现 `T4`。

### 3.7 Assistant（OpenAI 兼容助手）

- 路由前缀 `/api/assistant`：登录用户可读状态并对话；管理员读写配置、探测模型。
- API key 加密存储，不回传明文。
- 助手可结合 Studio 上下文做对话、润色、变体与诊断，不直接绕过配额或 GPU 授权。

---

## 4. 数据模型与生成时序

### 4.1 SQLite Schema

| 表 | 关键字段 |
| :--- | :--- |
| `users` | `id`, `email`, `username`, `password_hash`, `role`, `daily_quota`, `max_queued`, `allowed_gpus`, `created_at` |
| `invite_codes` | `code`, `created_by`, `max_uses`, `used_count`, `expires_at`, `disabled` |
| `colab_accounts` | `id`, `label`, `email`, `cred_encrypted`, `home_dir`, `priority`, `min_balance_cu`, `unsupported_gpus`, `last_balance_cu`, `last_rate_hr`, `last_assignments`, `enabled`, `last_checked_at` |
| `workers` | `id`, `account_id`, `endpoint`, `session_name`, `origin`（`managed`/`external`）, `gpu_type`, `status`（`assigning`/`bootstrapping`/`ready`/`stopping`/`stopped`/`error`）, `comfy_port`, `watchdog_port`, `cached_files`, `started_at`, `last_heartbeat_at`, `last_activity_at`, `stopped_at` |
| `jobs` | `id`, `user_id`, `worker_id`, `workflow_id`, `variant`, `params_json`, `status`（`queued`/`booting`/`running`/`completed`/`failed`/`cancelled`）, `comfy_prompt_id`, `progress`, `error_msg`, `created_at`, `started_at`, `finished_at` |
| `images` | `id`, `job_id`, `user_id`, `workflow_id`, `variant`, `thumb_path`, `outbox_path`, `upload_state`（`pending`/`uploaded`/`failed`）, `storage_backend`, `storage_key`, `width`, `height`, `seed`, `meta_json`, `is_favorite`, `created_at` |
| `loras` | `id`, `name`, `source_type`, `source_url`, `filename`, `sha256`, `size_bytes`, `default_weight`, `trigger_words`, `created_by`, `created_at`, `preview_path`, `preview_content_type`, `precache`, `cache_status`, `cached_at`, `cache_error` |
| `app_settings` | `key`, `value_json`, `updated_at` |

预览图文件落在数据目录的 `lora_previews/`，API 不回传磁盘路径。

### 4.2 端到端生成时序

```mermaid
sequenceDiagram
    actor U as User
    participant API as FastAPI
    participant WM as WorkerManager
    participant VM as Colab GPU VM
    participant ST as Local Storage

    U->>API: POST /api/jobs (variant, prompt, loras, batch, gpu)
    API-->>U: 202 job_id, client listens on SSE /api/events
    API->>WM: enqueue (FIFO, per-user limit)

    alt no ready managed worker
        WM->>WM: pick account by priority and balance floor
        WM->>VM: client.assign requested GPU
        WM->>VM: colab exec vm_bootstrap.py (ComfyUI + weights + watchdog)
        WM->>VM: open multiplexed SSH, forward 8188 and 8189
        WM-->>U: SSE booting, syncing_models, ready
    end

    loop every 60s while worker wanted
        WM->>VM: POST watchdog /heartbeat
    end

    WM->>VM: ensure LoRAs, POST /prompt
    VM-->>WM: ComfyUI WebSocket progress
    WM-->>U: SSE running (progress)
    WM->>VM: GET /history/prompt_id, fetch PNGs
    WM->>ST: write outbox + thumbnail + original + SQLite
    WM-->>U: SSE completed (image ids)
    ST->>ST: confirm primary write, then delete outbox

    Note over WM,VM: Layer 1 idle timer then unassign. Layer 2 watchdog runtime.unassign. Layer 3 reconcile never touches external sessions.
```

---

## 5. API 与实时事件契约

| 分组 | 端点 | 说明 |
| :--- | :--- | :--- |
| Health | `GET /api/health` | 返回 `status` 与当前应用版本 |
| Auth | `GET /api/auth/status`、`/me`；`POST /api/auth/setup`、`/login`、`/register`、`/logout`、`/change-password` | 登录态、鉴权模式、剩余配额；邀请码注册 |
| Assistant | `GET /api/assistant/status`；`GET/PUT /api/assistant/config`（管理员）；`POST /api/assistant/models`、`/chat` | OpenAI 兼容助手 |
| Workflows & LoRAs | `GET /api/workflows`；`POST /api/workflows/inspect`、`POST /api/workflows/import`、`PUT/DELETE /api/workflows/{id}`（管理员）；`GET /api/loras`；`GET /api/loras/{id}/preview`；`POST/DELETE /api/loras`、`POST /api/loras/{id}/preview`、`POST /api/loras/{id}/precache`（管理员）；`POST /api/uploads` 与 `GET /api/uploads/{id}` | 表单 Schema；管理员导入自定义工作流并绑定参数；LoRA 列表、预览与预缓存；img2img 源图。上传读取遵守成员读隔离。成员不能导入、替换或删除工作流 |
| Jobs | `POST /api/jobs`；`GET /api/jobs`、`/api/jobs/{id}`；`POST /api/jobs/{id}/cancel` | 提交、查询、取消。成员只能列出和读取自己的任务与提示词；管理员可读全站任务。取消仍限本人或管理员 |
| Usage | `GET /api/usage`；`GET /api/usage/users/{user_id}` | 按人 CU 估算。成员只能读自己的用量；管理员可读全部。报表不含提示词 |
| Gallery | `GET /api/images`；`GET /api/images/{id}/thumb`；`GET /api/images/{id}/original`（支持 Range）；`PATCH/DELETE /api/images/{id}` | 画廊、缩略图、原图、收藏/删除。成员只能列出和读取自己的缩略图与原图；管理员可读全部。收藏/删除仍限本人或管理员 |
| Pool & Admin | `GET/POST/PATCH/DELETE /api/pool/accounts`；`POST /api/pool/accounts/refresh`；`GET /api/pool/workers`；`POST /api/pool/workers/{id}/stop`；`GET/POST/DELETE /api/admin/invites`；`GET/PATCH /api/admin/users` | 账号导入与余额、会话（区分 managed/external）、紧急停机、邀请码、配额与 GPU 授权 |
| Events | `GET /api/events` | SSE：任务状态、冷启动阶段、进度、余额、上传状态 |

---

## 6. 仓库结构与部署

```text
colab-canvas/
├── backend/
│   ├── app/
│   │   ├── main.py · config.py · db.py
│   │   ├── colab/          # gateway.py（backend/app 内唯一出现 colab_cli 的地方）、account_pool.py、reconcile.py
│   │   ├── worker/         # manager.py、ssh_tunnel.py（ControlMaster）
│   │   ├── comfy/          # HTTP/WS 客户端
│   │   ├── workflows/      # Registry 与 Schema 校验
│   │   ├── storage/        # LocalStorage、GoogleDriveStorage、outbox uploader
│   │   ├── assistant/      # OpenAI 兼容助手
│   │   ├── auth/           # CF Access JWT、本地会话、邀请码、配额
│   │   ├── security/       # Fernet 凭据加解密
│   │   └── api/            # REST + SSE
│   ├── tests/
│   └── pyproject.toml      # 锁定 google-colab-cli==0.8.0，版本 0.3.0
├── frontend/               # React + Vite + Tailwind v4 + shadcn/ui，package.json 版本 0.3.0
├── workflows/              # anima、z-image-turbo、flux2、qwen-image、hires-fix、img2img
├── scripts/
│   ├── deploy.sh           # 一键本地部署；loopback 绑定；保留已有数据
│   ├── vm_bootstrap.py     # 经 colab exec 在 kernel 内执行
│   └── vm_watchdog.py      # 心跳 + runtime.unassign 保底
├── spike/                  # Phase 0 验证脚本（不进生产镜像）
├── docs/
├── README.md · README.zh.md · LICENSE
├── Dockerfile · docker-compose.yml · .env.example
└── .github/workflows/      # ci.yml、release.yml
```

- **镜像**：多阶段构建（Node 构建前端 → Python 3.12 slim 运行），内含 `openssh-client`；以非 root 用户运行；数据卷 `/data`。发布 `linux/amd64` + `linux/arm64`。
- **持久化**：单卷 `/data`（`canvas.db`、`accounts/<id>/home/`、`ssh/`、`run/`、`thumbs/`、`outbox/`、`originals/`）。备份只需打包 `/data`。**禁止覆盖已有数据库。**
- **编排**：`colab-canvas` + 可选 `cloudflared` sidecar；宿主机端口绑定 `127.0.0.1:8000`。本地一键部署使用 `scripts/deploy.sh`，沿用现有 Dockerfile 与 Compose，并保留已有 `/data`。

---

## 7. 风险与对策

| 风险 | 对策 |
| :--- | :--- |
| 控制面挂掉后 VM 继续计费 | 三层 Cost Guard；Watchdog 必须调用 `runtime.unassign()` |
| 多账号状态串台 | 控制操作走库调用；SSH 子进程强制每账号独立 `HOME` |
| SSH 连接数上限 / 429 | 每个 Worker 只保持一条 ControlMaster 连接；bootstrap 走 `colab exec` |
| 误停使用者手动开的 Colab | 对账只处理 `managed`；`external` 只展示不处理 |
| ADC 凭据泄露 = GCP 全权 | Fernet 加密存储、`0600`、API 不回传、仅管理员可导入 |
| Drive 刷新令牌与授权未完成 | P0-4 继续延期；默认本地盘 + Outbox |
| 上传失败丢原图 | Outbox：确认主存储写入成功后才删除本地文件 |
| Cloudflare 524 / SSE 断连 | 异步任务 + SSE 心跳 + `Last-Event-ID` 补发 |
| `colab_cli` 内部 API 变动 | 锁定 0.8.0；只通过 `gateway.py` 调用；升级前重跑 spike |
| ComfyUI / Anima 上游变动 | 锁定 ComfyUI commit 与权重 SHA256；bootstrap 分阶段日志经 SSE 透传 |
| 服务条款 / 账号风控 | 只做轮换不做并发；README 明示本人付费订阅；列为已知风险 |
| 覆盖线上数据库 | 升级只复用已有 `/data`，不得替换现有 `canvas.db` |

---

## 8. 实现硬约束（Implementation Invariants）

开发中任何时候都不得违反以下规则：

1. 业务代码**只能通过 `backend/app/colab/gateway.py`** 访问 Colab；不得在 `backend/app/` 别处引用 `colab_cli`。
2. 每次启动 `colab` 子进程都必须带上该账号独立的 `HOME`、`GOOGLE_APPLICATION_CREDENTIALS` 与 `--config`。
3. **只有 `origin=managed` 的 Worker 可以被 `unassign`**。`external` 会话只读且不可停止。
4. 每个 Worker 同一时刻最多一条 SSH 连接（ControlMaster）；能走 `colab exec` 的操作不走 SSH。
5. 原图在主存储确认写入之前，不得删除 outbox 中的文件。
6. 解密后的 ADC / Drive / 助手令牌不得写入日志、SSE 或任何 API 响应。
7. 所有超过 1 秒的操作都必须异步执行并通过 SSE 汇报，不得阻塞 HTTP 请求。
8. 成员默认仅可使用 L4。管理员可授权 A100 或 G4。G4 不是自动回退。任何情况下都不得提供或自动回退到 T4。
9. 发布端口保持 loopback 绑定；不得覆盖已有数据库。
10. `COLAB_ASSIGN_RETRIES` 代码默认值保持 `4`。

---

## 9. 发布与验证约束

仓库内已有门禁，后续改动应继续满足：

- CI / release：Python 3.12 上执行 `ruff check app tests ../scripts` 与 `pytest`。
- `backend/app/` 内 `colab_cli` 只允许出现在 `backend/app/colab/gateway.py`。
- `frontend/src/` 禁止出现 `T4`；前端需通过 `tsc --noEmit` 与 `pnpm build`。
- Release 构建并推送 `linux/amd64` 与 `linux/arm64` 镜像。
- 宿主机绑定 `127.0.0.1:8000`。
- 禁止覆盖已有数据库。

<div align="right">
  <a href="./README.md">English</a> | <a href="#readme">简体中文</a>
</div>

<div align="center">

# Colab Canvas

自托管 AI 绘图工作台，按需借用**你自己的付费 Google Colab 账号**中的 GPU。

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/chius-cc/colab-canvas?color=2ea44f)](https://github.com/chius-cc/colab-canvas/releases/latest)
[![CI](https://github.com/chius-cc/colab-canvas/actions/workflows/ci.yml/badge.svg)](https://github.com/chius-cc/colab-canvas/actions)
[![Docker GHCR](https://img.shields.io/badge/Docker-GHCR-2496ED?logo=docker&logoColor=white)](https://github.com/chius-cc/colab-canvas/pkgs/container/colab-canvas)
[![Python](https://img.shields.io/badge/Python-3.12+-3776ab?logo=python&logoColor=white)](https://www.python.org/)

[架构文档](./docs/architecture.md) · [路线图](./docs/roadmap.md) · [Issues](https://github.com/chius-cc/colab-canvas/issues)

</div>

当前文档对应版本：**v0.2.4**。

> [!WARNING]
> **必须使用你本人的付费 Colab 订阅。** 导入本应用的每一个 Colab 账号，都必须属于部署者或使用者本人，并且是付费套餐。不要汇集他人账号，也不要用多个账号规避资源限制。
>
> **服务条款风险。** Google Colab 条款限制把运行时作为对外 Web 服务使用，也限制用多个账号绕过配额。本项目按**轮换**调度（当前账号余额低于底线才切换），**不做跨账号并发**。若触发风控，对应账号可能失去 Colab 访问。部署前请自行评估该风险。

## 特性

- **自带付费 Colab GPU**：导入加密 ADC 凭据，按健康账号轮换；队列为空时目标为 0 台活跃 VM。
- **单 Worker FIFO 工作室**：同一时刻一台受管 GPU，ComfyUI 冷启动，ControlMaster SSH，以及三层 Cost Guard（空闲计时、VM 内 Watchdog、对账）。
- **工作流包**：Anima（`turbo` / `aesthetic`，管理员可见 `base`）、Z-Image-Turbo、FLUX.2 Klein 4B、Qwen-Image、Hires Fix 与 img2img。每个包锁定 Hugging Face 仓库、文件名、SHA256、上游公布的 revision，以及 ComfyUI commit。支持的包仍可 Batch 1–4，并使用管理员登记的 LoRA。
- **LoRA 预览与预缓存**：管理员登记 LoRA 时可附带预览图；列表在有预览时返回该图。管理员可把权重预缓存到已在运行的受管 Worker，而不必等到任务首次使用。若 Worker 缓存未命中，执行时仍按需下载。预缓存不会为此新开 Colab 会话。
- **双语界面**：中文与英文，另有 OpenAI 兼容助手与成员个人中心。
- **按人 CU 估算**：成员只能读取自己的估算用量。管理员可读取全部用户。报表按 GPU 占用时长与档位小时费率估算，不是账单。
- **自定义工作流导入**：管理员可上传 `workflow_api.json`、绑定绘图参数，并发布到工作流选择器。成员可以运行已导入工作流，但不能导入、替换或删除。内置工作流包保持只读。
- **GPU 档位**：成员默认**仅 L4**。管理员可授权 **A100** 或 **G4**。**UI 不提供 T4。**
- **主存储为本地盘**：缩略图、原图、SQLite 与 Outbox 落在数据卷。Google Drive 继续延期。

## 环境要求

- **你本人拥有**的付费 Google Colab 订阅
- Docker 与 Docker Compose，或 Python 3.12+、Node 22 与 pnpm
- 运行环境需要 `openssh-client`（容器镜像已包含）

## 快速开始

```bash
git clone https://github.com/chius-cc/colab-canvas.git
cd colab-canvas
```

先查看 [`.env.example`](./.env.example) 中的默认值。然后运行一键本地部署脚本。脚本使用仓库里已有的 [`Dockerfile`](./Dockerfile) 与 [`docker-compose.yml`](./docker-compose.yml)：

```bash
./scripts/deploy.sh
```

只预览检查、不写文件、不启动容器：

```bash
./scripts/deploy.sh --dry-run
```

脚本会在需要时从 `.env.example` 创建 `.env`；若 `CANVAS_SECRET_KEY` 缺失或仍是示例占位值，则生成新密钥。应用只发布到 **loopback**。

打开 `http://127.0.0.1:8000`。健康检查：`GET /api/health` 返回当前应用版本。

宿主机映射为 `127.0.0.1:8000:8000`。不要把该绑定改到公网接口。如需远程访问，请在 loopback 前放置你自己控制的 Cloudflare Tunnel / Access 或其他反向代理。

**禁止覆盖已有数据库。** 若 `canvas.db`、数据目录或 Compose 数据卷已经存在，部署脚本会保留它们并给出说明。保留 `/data` 卷（或本地 `CANVAS_DATA_DIR`）。升级时不要替换 `canvas.db`，也不要用空数据卷覆盖正在运行的部署。

也可以在导出密钥后直接启动 Compose：

```bash
export CANVAS_SECRET_KEY="$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")"
docker compose up -d --build
```

## 配置

已提交的默认值见 [`.env.example`](./.env.example) 与 [`docker-compose.yml`](./docker-compose.yml)。主要项：

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CANVAS_HOST` | `127.0.0.1` | 本地运行时的 loopback 绑定。Compose 把容器内进程设为 `0.0.0.0`，以便宿主机映射转发；宿主机发布仍是 `127.0.0.1:8000`。 |
| `CANVAS_PORT` | `8000` | 应用端口 |
| `AUTH_MODE` | `hybrid` | `hybrid` / `cloudflare` / `local` |
| `STORAGE_BACKEND` | `local` | 主存储为本地盘。Drive / P0-4 继续延期。 |
| `COLAB_ASSIGN_RETRIES` | `4` | 已决定的默认值。Phase 0 记录曾建议 `>=5`；代码默认保持 `4`。 |
| `ALLOW_A100_FALLBACK` | `false` | 管理员开启后，可选 L4 → A100 回退。G4 没有自动回退。 |

不要把真实密钥、账号凭据或部署主机信息提交进仓库。

## GPU 口径

| 角色 | 默认 GPU | 说明 |
| :--- | :--- | :--- |
| 成员 | 仅 `L4` | 管理员可按用户授权额外档位 |
| 管理员 | `L4`、`A100`、`G4` | G4 是**可授权**档位，不是自动回退 |
| 任何人 | 禁止 T4 | API 拒绝 T4，且 `frontend/src/` 不得出现该字面量 |

## 隔离

**成员只能读取自己的任务、提示词、图库缩略图、原图和 CU 用量。** 列出任务或图片、按 id 打开任务、读取他人缩略图或原图、读取他人 CU 报表都会被拒绝。管理员仍可见全部。

**写隔离保持不变。** 取消任务、改收藏、删图仍然要求本人或管理员。

## 存储

主存储是**本地盘**。Drive / P0-4 继续延期：仓库中仍有 Drive 适配器与 Outbox 代码，但没有产品内 OAuth 配置路径，默认后端为 `local`。

## 发布与验证约束

后续改动应继续满足仓库里已有的门禁：

- 后端：Python 3.12，`ruff check app tests ../scripts`，以及 `pytest`（见 [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) 与 [`release.yml`](./.github/workflows/release.yml)）。
- 在 `backend/app/` 范围内，`colab_cli` 只允许出现在 `backend/app/colab/gateway.py`。
- `frontend/src/` 不得出现字面量 `T4`。
- 前端：`pnpm exec tsc --noEmit` 与 `pnpm build`。
- 发布镜像为多架构：`linux/amd64` 与 `linux/arm64`。
- 发布端口绑定 loopback `127.0.0.1:8000`。
- 禁止覆盖已有数据库。

`google-colab-cli` 锁定 `0.8.0`。升级前应重跑 Phase 0 spike 脚本，并且所有 Colab 调用仍只经过 `gateway.py`。

## 架构

控制面、账号池、Worker、存储与不变量见 [docs/architecture.md](./docs/architecture.md)。Phase 0 实测与尚未完成的 Phase 2 见 [docs/roadmap.md](./docs/roadmap.md)。

## 许可证

[MIT](./LICENSE)

# `colab-canvas` 开发路线图

> 文档状态：对齐 **v0.2.4**。Phase 0 实测已回填；Phase 1 代码侧能力已落地。架构细节见 [architecture.md](./architecture.md)。

---

## 1. 当前版本边界（v0.2.4）

### 已落地

- **Colab Gateway + 账号池（轮换）**：导入加密存储的 ADC 凭据；按优先级 + 余额底线选号；处理 412 / 400 错误；不做跨账号并发。
- **单 Worker + 三层 Cost Guard**：FIFO 队列复用一台 GPU；`colab exec` 冷启动；单条 ControlMaster SSH 同时转发 8188 / 8189；控制面空闲计时 + VM Watchdog `runtime.unassign()` + 对账（不碰 `external` 会话）；Emergency Stop。
- **工作流包**：`anima`、`z-image-turbo`、`flux2`、`qwen-image`、`hires-fix`、`img2img`。每个包装有 manifest、API 图、参数绑定与 GPU 要求；新包锁定权重 revision/SHA256 与 ComfyUI commit。默认 GPU 为 L4，禁止回退 T4。
- **存储**：WebP 缩略图 + Outbox + **本地盘主存储**。Drive 适配器代码仍在，P0-4 继续延期。
- **鉴权与配额**：`AUTH_MODE=hybrid`；单次批量上限、每人排队上限 2、每日配额。
- **GPU**：允许 `L4` / `A100` / `G4`。成员默认仅 L4。G4 为可授权档位。UI 禁止 T4。
- **UI**：双语；Studio / AI 对话 / Gallery / 管理台或个人中心。v0.2.4 含 worker 取消/停止保护、图库关键词搜索、草稿与对话持久化、Lightbox 方向键、失败任务重试。
- **部署与发布**：多架构镜像（`linux/amd64` + `linux/arm64`）；GitHub Actions CI 与 Release；Compose 宿主机绑定 `127.0.0.1:8000`。
- **隔离**：**读隔离 + 写隔离**。成员只能读取自己的任务、提示词、图库缩略图和原图；按他人 id 读取会被拒绝。管理员仍可见全部。取消任务、改收藏、删图限本人或管理员。

### 已拍板口径

- **成员读隔离已落地**：成员只能看到自己的任务、提示词、图库缩略图和原图；管理员仍可见全部。写隔离保持。
- **Drive / P0-4 继续延期**，主存储为本地盘。
- **`COLAB_ASSIGN_RETRIES` 默认保持 `4`**。P0-5 实测记录曾建议 `>=5`，不改代码默认值。
- **G4 为可授权档位**；成员默认仅 L4；UI 禁止 T4。不把 G4 做成自动回退。

### Out-of-Scope

- 多 Worker / 跨账号并发出图（受服务条款约束，默认不做）。
- 前端提供 T4。
- 停止 `external` 会话。
- 覆盖线上数据库，或改掉 loopback 端口绑定。
- 本轮补做 Drive / P0-4。

---

## 2. 环境分工

（私有主机名只作为团队流程约定，不得写进代码或公开配置。）

| 环境 | 形式 | 用途 |
| :--- | :--- | :--- |
| 本机开发机 | 原生 Python / Node + 容器运行时 | 日常开发与热重载；Phase 0 spike；arm64 镜像冒烟 |
| Linux Docker 主机 | Linux Docker / Compose | 验证 HOME 隔离、ADC、ControlMaster 隧道、compose 编排、非 root 权限、amd64 构建 |
| 海外部署主机 | Docker + Cloudflare Tunnel / Access | 海外直连下实测冷启动；生产部署与最终验收 |

---

## 3. Phase 0：技术验证（已完成，P0-4 延期）

产出在 `spike/` 目录（不进生产镜像）。**P0-1 已通过，Phase 1 已实施。** P0-4 继续延期。

| # | 验证项 | 操作 | 通过标准 |
| :--- | :--- | :--- | :--- |
| **P0-1** | **VM 内自毁释放（最高优先级）** | 在 L4 上用 `colab exec` 于 kernel 内启动测试 Watchdog，到期调用 `google.colab.runtime.unassign()` | 到期后分配释放，`assignments_count` 归零 |
| **P0-2** | **SSH 连接上限与复用** | 探测独立 SSH 上限；用 ControlMaster 同时转发两个端口并执行远程命令；断线重连 | 单连接完成双端口转发和远程命令；重连可恢复转发 |
| **P0-3** | **多账号隔离（库 + HOME）** | 两个账号各自 ADC；进程内 `Client` 与隔离 HOME 的 SSH 代理并发运行 | 余额、会话、日志互不串台；不读系统钥匙串 |
| **P0-4** | **Drive 长期授权** | 自建 OAuth 客户端（Desktop），只申请 `drive.file`，发布为 In production | **继续延期**。当前默认 `LocalStorage` |
| **P0-5** | **冷启动耗时** | `vm_bootstrap.py` 经 `colab exec` 执行锁定的 ComfyUI、依赖与 turbo 权重 | 分阶段计时；总耗时目标 < 180 秒 |
| **P0-6** | **出图与 LoRA** | 经隧道提交 turbo / aesthetic，下载 LoRA 后再提交 | 记录耗时与显存；LoRA 免重启生效 |

### 实测记录表

| # | 环境 | 结果 | 关键指标 | 问题与决策 |
| :--- | :--- | :--- | :--- | :--- |
| P0-1 | 本机 (`L4`) | **PASS** | kernel 内可释放；释放耗时 `81.34 s` | Watchdog 必须由 Jupyter kernel `Popen` 拉起；触发 `runtime.unassign()` 后 `assignments_count` 归零 |
| P0-2 | 本机 (`L4`) | **PASS** | SSH 连接上限 `1`；ControlMaster 建立 `4.56 s` / 重连 `4.56 s` | 第 2 条独立 SSH 被拒绝 `HTTP 429 already-active-session`；必须单连接 ControlMaster（`ControlPersist=no`） |
| P0-3 | 本机 | **PASS** | 隔离 ☑；无钥匙串 ☑；stdout 干净 ☑ | 两账号并发 `Client` 与隔离 HOME 互不串台 |
| P0-4 | 本机 | **跳过（推迟）** | 默认 `LocalStorage` | **已决定继续延期**。主存储为本地盘。适配器代码保留，不作为当前产品路径 |
| P0-5 | 本机 (`L4`) | **PASS** | assign `42.14 s` / deps `10.44 s` / weights `50.45 s` / launch `27.05 s` = `134.63 s` | 预装 torch 与锁定的 ComfyUI 兼容。实测记录曾写 assign 偶发 503、建议重试 `>=5`。**已决定 `COLAB_ASSIGN_RETRIES` 默认保持 `4`** |
| P0-6 | 本机 (`L4`) | **PASS** | turbo / aesthetic / LoRA 实测通过 | 权重文件名与 SHA256 已写入 `workflows/anima/manifest.yaml` |

---

## 4. Phase 1：MVP 里程碑

- **M1 · 骨架、安全与存储**：已落地。FastAPI + SQLite；Fernet 凭据加密；`AUTH_MODE=hybrid`；邀请码 + 配额；`StorageAdapter` + Outbox + WebP 缩略图；SSE。
- **M2 · Colab Gateway 与 Worker**：已落地。`gateway.py`（锁定 0.8.0）；账号池轮换；`WorkerManager`；`vm_watchdog.py`；对账；Anima 包 + LoRA 注入。
- **M3 · 前端**：已落地，并超出最初三视图：双语、助手、个人中心、G4 授权档。
- **M4 · 打包与上线**：多架构镜像与 GitHub Actions 发布已在仓库中。海外生产验收无法仅从仓库确认。Drive 断网补传场景随 P0-4 继续延期；当前主路径是本地盘。

---

## 5. Phase 2：后续方向

已定顺序如下。双语 README 与版本对齐属于文档步骤，不占用下列功能顺序。

1. **一键部署脚本**（已落地：`scripts/deploy.sh`）。保持 loopback 绑定 `127.0.0.1:8000`，不得覆盖已有 `/data` 数据库。
2. **更多工作流包**（已落地）：Z-Image-Turbo、FLUX.2 Klein 4B、Qwen-Image、Hires Fix、img2img。权重 revision / SHA256 与 ComfyUI commit 写在各包 `manifest.yaml`。默认 GPU 仍为 L4，不得回退 T4。
3. **LoRA 预缓存与预览图**（已落地）。管理员登记时可上传预览图；列表返回预览。管理员可请求预缓存：有受管 Worker 时提前下载权重，没有 Worker 时记为 pending，等下一台受管 Worker 就绪后再下。预缓存不新开 Colab 会话。任务执行仍按需下载，作为缓存未命中回退。
4. **按人 CU 估算报表**（已落地）。`GET /api/usage` 按任务 GPU 占用时长与档位小时费率估算用量。成员只能读自己的报表；管理员可读全部。个人中心与管理台展示双语报表。
5. **管理员网页导入自定义工作流**（已落地）。管理员可在管理台上传 `workflow_api.json`、绑定参数并导入。导入工作流出现在绘图页选择器，并走现有任务队列。成员不能导入、替换或删除。内置包保持只读。
6. **runtime proxy 替代 SSH 的可行性调研**。仅调研，不替换现有 ControlMaster；任何 Colab 调用仍只能经过 `backend/app/colab/gateway.py`。

成员读隔离已落地。Phase 2 仍按上面的顺序推进。

---

## 6. 发布与验证约束

后续每个实施步骤都应继续满足仓库内已有门禁：

- `.github/workflows/ci.yml`：Python 3.12，`ruff check app tests ../scripts`，`pytest`；`colab_cli` 边界；pnpm + Node 22，`tsc --noEmit` 与 `pnpm build`；`frontend/src/` 禁止 `T4`；amd64 Docker 构建检查（不推送）。
- `.github/workflows/release.yml`：推送 `v*` 或手动触发；先跑与 CI 同类的 verify；再推送多架构镜像；有合法 semver 标签才创建或更新 GitHub Release。
- `colab_cli` 在 `backend/app/` 内只允许出现在 `backend/app/colab/gateway.py`。
- 依赖锁定 `google-colab-cli==0.8.0`。升级前应重跑 spike，且仍只通过 `gateway.py` 调用。
- 镜像以非 root 用户运行，数据卷 `/data`。
- 健康检查：`GET /api/health` 返回当前应用版本。
- 宿主机端口绑定 `127.0.0.1:8000`。
- 禁止覆盖已有数据库。
- `COLAB_ASSIGN_RETRIES` 默认保持 `4`。

<div align="right">
  <a href="#readme">English</a> | <a href="./README.zh.md">简体中文</a>
</div>

<div align="center">

# Colab Canvas

Self-hosted AI art studio that borrows GPU time from **your own paid Google Colab accounts**.

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/chius-cc/colab-canvas?color=2ea44f)](https://github.com/chius-cc/colab-canvas/releases/latest)
[![CI](https://github.com/chius-cc/colab-canvas/actions/workflows/ci.yml/badge.svg)](https://github.com/chius-cc/colab-canvas/actions)
[![Docker GHCR](https://img.shields.io/badge/Docker-GHCR-2496ED?logo=docker&logoColor=white)](https://github.com/chius-cc/colab-canvas/pkgs/container/colab-canvas)
[![Python](https://img.shields.io/badge/Python-3.12+-3776ab?logo=python&logoColor=white)](https://www.python.org/)

[Documentation](./docs/architecture.md) · [Roadmap](./docs/roadmap.md) · [Issues](https://github.com/chius-cc/colab-canvas/issues)

</div>

Current documented release: **v0.3.0**.

> [!WARNING]
> **Use only your own paid Colab subscription.** Every Colab account imported into this app must belong to the person deploying or using it, and must be a paid Colab plan. Do not pool other people's accounts, and do not use multiple accounts to evade resource limits.
>
> **Terms-of-service risk.** Google Colab's terms restrict using a runtime as a public web service and restrict using multiple accounts to work around quotas. This project schedules accounts by **rollover** (switch only when the current account is below the balance floor) and does **not** run cross-account concurrency. If Colab flags an account, that account may lose Colab access. You are responsible for evaluating this risk before you deploy.

## Features

- **Bring your own paid Colab GPUs**: import encrypted ADC credentials, rotate healthy accounts, and keep idle cost at zero VMs when the queue is empty.
- **Single-worker FIFO studio**: one managed GPU at a time, ComfyUI cold start, ControlMaster SSH, and three-layer Cost Guard (idle timer, in-VM watchdog, reconcile).
- **Workflow packs**: Anima (`turbo` / `aesthetic`, admin-only `base`), Z-Image-Turbo, FLUX.2 Klein 4B, Qwen-Image, Hires Fix, and img2img. Each pack pins Hugging Face repo, filename, SHA256, revision when published, and a ComfyUI commit. Batch 1–4 and admin-registered LoRAs stay available where the pack allows them.
- **LoRA previews and pre-cache**: admins can register a LoRA with an optional preview image. Listing returns that preview when one exists. Admins can pre-cache weights onto a running managed worker before a job needs them; job execution still downloads a LoRA on demand if the worker cache misses. Pre-cache never starts a new Colab session.
- **Bilingual UI**: Chinese and English, plus an OpenAI-compatible assistant and a member account page.
- **Per-user CU estimates**: members can read only their own estimated CU usage. Admins can read every user's estimate. The report uses GPU occupancy time and published tier rates; it is not an invoice.
- **Custom workflow import**: administrators can upload a `workflow_api.json`, bind Studio parameters, and publish the workflow to the picker. Members can run imported workflows. Members cannot import, replace, or delete them. Built-in packs stay read-only.
- **GPU tiers**: members default to **L4 only**. Admins may grant **A100** or **G4**. **T4 is never offered in the UI.**
- **Local-disk primary storage**: thumbnails, originals, SQLite, and the outbox live on the data volume. Google Drive remains deferred.

## Requirements

- A paid Google Colab subscription that **you own**
- Docker and Docker Compose, or Python 3.12+ with Node 22 and pnpm
- `openssh-client` in the runtime environment (included in the container image)

## Quick start

```bash
git clone https://github.com/chius-cc/colab-canvas.git
cd colab-canvas
```

Review defaults in [`.env.example`](./.env.example). Then run the one-click local deploy script. It uses the existing [`Dockerfile`](./Dockerfile) and [`docker-compose.yml`](./docker-compose.yml):

```bash
./scripts/deploy.sh
```

Preview the same checks without writing files or starting containers:

```bash
./scripts/deploy.sh --dry-run
```

The script creates `.env` from `.env.example` when needed and generates `CANVAS_SECRET_KEY` if it is missing or still the example placeholder. It publishes the app on **loopback only**.

Open `http://127.0.0.1:8000`. Health: `GET /api/health` returns the application version.

The published host mapping is `127.0.0.1:8000:8000`. Do not change that bind to a public interface. Put Cloudflare Tunnel / Access, or another reverse proxy you control, in front of loopback if you need remote access.

**Never overwrite an existing database.** If `canvas.db`, the data directory, or the Compose data volume already exists, the deploy script keeps it and says so. Keep the `/data` volume (or local `CANVAS_DATA_DIR`). Do not replace `canvas.db` during upgrades, and do not start a fresh volume over a live deployment.

You can still start Compose directly after exporting a secret:

```bash
export CANVAS_SECRET_KEY="$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")"
docker compose up -d --build
```

## Configuration

Committed defaults live in [`.env.example`](./.env.example) and [`docker-compose.yml`](./docker-compose.yml). Notable values:

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `CANVAS_HOST` | `127.0.0.1` | Loopback bind for local runs. Compose sets the container process to `0.0.0.0` so the host mapping can forward; the host publish stays `127.0.0.1:8000`. |
| `CANVAS_PORT` | `8000` | Application port |
| `AUTH_MODE` | `hybrid` | `hybrid` / `cloudflare` / `local` |
| `STORAGE_BACKEND` | `local` | Primary storage is local disk. Drive / P0-4 stays deferred. |
| `COLAB_ASSIGN_RETRIES` | `4` | Decided default. The Phase 0 notes once suggested `>=5`; the code default stays `4`. |
| `ALLOW_A100_FALLBACK` | `false` | Optional L4 → A100 fallback when an admin enables it. G4 has no automatic fallback. |

Do not commit real secrets, account credentials, or deployment host details.

## GPU policy

| Role | Default GPUs | Notes |
| :--- | :--- | :--- |
| Member | `L4` only | Admins may grant extra tiers per user |
| Admin | `L4`, `A100`, `G4` | G4 is a **grantable** tier, not an automatic fallback |
| Anyone | T4 forbidden | T4 is rejected by the API and must not appear in `frontend/src/` |

## Isolation

**Members can read only their own jobs, prompts, gallery thumbnails, originals, and CU usage.** Listing jobs or images, opening a job by id, fetching another member's thumbnail or original, and reading another member's CU report are rejected. Admins still see everything.

**Write isolation stays in place.** Cancel, favorite, and delete still require the owner or an admin.

## Storage

Primary storage is **local disk**. Drive / P0-4 remains deferred: the Drive adapter and outbox code are in the tree, but there is no product OAuth setup path, and the default backend is `local`.

## Release and verification constraints

Every change should keep these existing repository gates:

- Backend: Python 3.12, `ruff check app tests ../scripts`, and `pytest` (see [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) and [`release.yml`](./.github/workflows/release.yml)).
- `colab_cli` may appear only in `backend/app/colab/gateway.py` under `backend/app/`.
- `frontend/src/` must not contain the literal `T4`.
- Frontend: `pnpm exec tsc --noEmit` and `pnpm build`.
- Release images are multi-arch: `linux/amd64` and `linux/arm64`.
- Bind the published port to loopback `127.0.0.1:8000`.
- Never overwrite an existing database.

`google-colab-cli` is pinned to `0.8.0`. Re-run the Phase 0 spike scripts before upgrading, and keep all Colab calls behind `gateway.py`.

## Architecture

See [docs/architecture.md](./docs/architecture.md) for the control plane, account pool, worker, storage, and invariants. See [docs/roadmap.md](./docs/roadmap.md) for Phase 0 results and remaining Phase 2 work.

## License

[MIT](./LICENSE)

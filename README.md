# NeuralCanvas

**Turn a set of photographs of an object into a coloured 3D mesh.**

NeuralCanvas is a full-stack web application around a multi-view 3D reconstruction pipeline. You upload photographs of an object; it removes the backgrounds, estimates camera poses with [COLMAP](https://colmap.github.io/), trains a neural radiance field with NVIDIA [Instant-NGP](https://github.com/NVlabs/instant-ngp), extracts and cleans a mesh, and exports it as GLB, OBJ and PLY. A browser workspace shows every stage, the live logs, hardware telemetry and a 3D preview of the result.

It runs in two modes:

- **Local mode** — the browser talks to a FastAPI backend on your own GPU workstation. This is the established, tested workflow.
- **Cloud mode** — a Vercel-hosted frontend and a Render-hosted API with Neon PostgreSQL and private Backblaze B2 storage; reconstruction still runs on your workstation through a manually started, pull-based GPU worker. **Cloud mode is implemented and tested locally against embedded PostgreSQL and an S3 emulator, but it has not been deployed or verified against the real Vercel, Render, Neon or B2 services.**

![NeuralCanvas dashboard (dark theme)](docs/screenshots/dashboard-dark.png)

> **Status: alpha.** Local mode works end to end on a single Linux workstation. Cloud mode is **not deployed**; see [Deployment status](#deployment-status) and [Limitations](#limitations).
>
> **New to NeuralCanvas?** The in-app **[user guide](#user-guide)** (`/guide`) walks through photographing an object, running the pipeline and exporting the model.
>
> **Contact:** support.nerf@gmail.com

---

## Contents

- [Features](#features)
- [How the pipeline works](#how-the-pipeline-works)
- [Architecture](#architecture)
- [Cloud mode](#cloud-mode)
- [Requirements](#requirements)
- [Local installation](#local-installation)
- [Configuration](#configuration)
- [Running locally](#running-locally)
- [Using the application](#using-the-application)
- [User guide](#user-guide)
- [Export formats](#export-formats)
- [API overview](#api-overview)
- [Project structure](#project-structure)
- [Testing](#testing)
- [CI/CD](#cicd)
- [Deployment status](#deployment-status)
- [Limitations](#limitations)
- [Not yet implemented](#not-yet-implemented)
- [Text-to-3D (future direction)](#text-to-3d-future-direction)
- [Screenshots](#screenshots)
- [Credits and licences](#credits-and-licences)

## Features

Implemented and tested in local mode:

- **Multi-image reconstruction.** Upload JPG/PNG photographs into a job and run a seven-stage pipeline.
- **Dataset selection.** *Browse files* (multiple images), *Browse folder* (the native folder picker; sub-folders at any depth are included) and drag and drop of images or whole folder trees. Selected images are listed with their folder paths before anything is uploaded; unsupported, oversized, duplicate and unreadable items are reported. Files with the same name in different sub-folders get folder-qualified names.
- **Background removal** with [rembg](https://github.com/danielgatis/rembg).
- **Camera estimation.** COLMAP feature extraction, exhaustive matching and sparse mapping, converted to an Instant-NGP `transforms.json`. The stage fails clearly when too few images register.
- **Neural reconstruction.** Instant-NGP training as a subprocess, with live progress, loss and step-rate logging.
- **Mesh extraction** (marching cubes) and **mesh cleanup** (repair, floater removal, Taubin smoothing, adaptive decimation). The Stage 5 mesh is never modified.
- **Verified exports.** Original and cleaned meshes in GLB, OBJ and PLY, each checked on disk before it is offered.
- **3D viewer** (Three.js) with wireframe, statistics, a PNG snapshot of the view, and the original and masked source images.
- **Live monitoring.** Per-stage progress, an incremental log terminal, and GPU/CPU/RAM/VRAM telemetry from `nvidia-smi`.
- **Run control.** Run the whole pipeline, run or retry one stage, reset from a stage, and pause, resume or cancel a running pipeline.
- **Job management.** Jobs table with search, filters, sorting and pagination; CSV export; single and bulk deletion with confirmation (running jobs are refused; deletion removes only the job's own folder, never follows symlinks, and is idempotent). `PROTECTED_JOB_IDS` makes chosen jobs undeletable.
- **Backend availability.** Connected / Checking / Disconnected status with automatic reconnection; backend-dependent actions are disabled with an explanation while offline.
- **Recorded statistics only.** Values that were never captured read **Not recorded**; PSNR, which the pipeline does not measure, reads **Not evaluated**.
- **Settings** saved in the browser: backend URL (with a connection test), default engine, dense tables and terminal-on-launch; pipeline parameters are shown read-only from the backend.
- **Built-in user guide** at `/guide`, dark (Graphite) and light (Sand) themes, and a resizable, collapsible sidebar.

Implemented and tested locally, **not verified in production** (cloud mode):

- Cloud API with owner authentication through a server-side proxy, single-use transfer tokens, and a job queue served to a pull-based GPU worker.
- Storage and bandwidth accounting with crash-safe upload recovery; see [Cloud mode](#cloud-mode).

## How the pipeline works

Each job is a folder under `jobs/<job_id>/`. Stage state (status, progress, start and end times) is stored in `pipeline.json` and job metadata in `metadata.json`. A job's overall status and progress are always derived from the persisted stages, so they stay correct across restarts and for jobs created by older versions.

| # | Stage | What happens | Main output |
|---|---|---|---|
| 1 | **Upload** | Images are validated (JPG/PNG, max 50 MB and 40 MP each; sent in batches, `MAX_UPLOAD_FILES_PER_REQUEST` = 100 per request, no limit per job) and thumbnails are generated. A run needs at least `MIN_RECONSTRUCTION_PHOTOS` (6) photos before camera estimation. | `uploaded_images/` |
| 2 | **Background removal** | rembg produces an RGBA cut-out for each image. | `masked_images/` |
| 3 | **Camera estimation** | COLMAP `feature_extractor` → `exhaustive_matcher` → `mapper`; the best sparse model becomes `transforms.json`. Fails if fewer than `COLMAP_MIN_REGISTRATION_RATIO` of the images register. | `camera/transforms/transforms.json` |
| 4 | **Reconstruction** | Instant-NGP `scripts/run.py --scene … --n_steps … --save_snapshot …`. Final loss, steps/s, checkpoint count and peak VRAM are recorded. | `instant_ngp/snapshot.msgpack`, `training.log` |
| 5 | **Mesh generation** | Instant-NGP marching cubes. | `meshes/<run>/mesh.{ply,obj,glb}` |
| 6 | **Mesh cleanup** | trimesh repair, removal of small disconnected pieces, Taubin smoothing, decimation above a face-count threshold; a `cleanup.json` report. | `meshes/<run>/cleanup/<id>/mesh.{ply,obj,glb}` |
| 7 | **Export** | Verifies the original and cleaned files and writes a manifest. The viewer prefers the cleaned GLB. | `exports/manifest.json` |

### COLMAP and Instant-NGP

Neither engine is shipped with NeuralCanvas. Both are separate local builds, called as subprocesses behind adapter interfaces (`backend/app/engines/<kind>/`):

- **COLMAP** is found through `COLMAP_BINARY` (a name on `PATH` or an absolute path). A CPU build works (`COLMAP_USE_GPU=false`). Camera estimation occasionally fails to register enough images on the first attempt; retrying the stage usually succeeds (the cloud worker retries it once automatically).
- **Instant-NGP** ([Müller et al., SIGGRAPH 2022](https://github.com/NVlabs/instant-ngp)) is driven through its own `scripts/run.py`, using `INSTANT_NGP_PYTHON`, which must be the Python version its `pyngp` bindings were compiled for (3.10 here). On startup the backend checks the checkout, the build and the bindings and blocks reconstruction with a clear error if one is missing.

## Architecture

### Local mode

```mermaid
flowchart LR
    subgraph Browser
        UI["Frontend<br/>React 19 · TanStack Start · Vite"]
    end
    subgraph Backend["FastAPI backend (backend/, app.main)"]
        API["REST API<br/>/api/jobs · /api/dashboard · /api/system · /api/hardware"]
        PM["Pipeline manager<br/>stage registry · per-job lock · logs"]
        Store[("jobs/{job_id}/<br/>metadata.json · pipeline.json<br/>images · snapshots · meshes")]
    end
    subgraph Engines["Local engines (outside this repository)"]
        COLMAP["COLMAP"]
        NGP["Instant-NGP<br/>CUDA build + pyngp"]
    end
    UI -- "HTTP / JSON (polling)" --> API --> PM <--> Store
    PM -- subprocess --> COLMAP
    PM -- subprocess --> NGP
```

- **Frontend** (`frontend/`): React 19 with TanStack Router/Start, Zustand, Tailwind CSS 4, Three.js (react-three-fiber/drei), Framer Motion and sonner. It polls the backend for pipeline state and incremental logs.
- **Backend** (`backend/`): FastAPI, Pydantic and Uvicorn. Job state lives on the filesystem; local mode uses no database.

### Cloud mode

```mermaid
flowchart LR
    B["Browser<br/>(Vercel Authentication)"]
    V["Vercel<br/>frontend + server proxy<br/>(holds the owner token)"]
    R["Render<br/>cloud API (app.cloud.main)<br/>sole B2 writer"]
    N[("Neon PostgreSQL<br/>jobs, ledger, logs")]
    S[("Backblaze B2<br/>private, versioned")]
    W["GPU worker (workstation)<br/>python -m app.cloud.worker<br/>cloud-worker/jobs/"]
    B -- "pages, JSON" --> V -- "JSON + owner token" --> R
    B -- "image uploads (single-use token)" --> R
    R --> N
    R -- "PutObject / delete by version" --> S
    B -. "downloads: version-pinned presigned GET (60 s)" .-> S
    W -- "claim, heartbeat, logs, outputs" --> R
    W -. "inputs: presigned GET (15 min)" .-> S
```

## Cloud mode

Everything below is implemented and covered by automated tests that use embedded PostgreSQL (`pgserver`) and in-memory or emulated S3 storage. A local end-to-end run (cloud API under Uvicorn, PostgreSQL, a moto S3 server and the real worker running the real COLMAP/Instant-NGP pipeline on 52 photos) completed all seven stages, produced all six exports through version-pinned downloads, and cleaned up completely on deletion. **None of it has run against the real providers yet.**

**Components**

| Component | Where | Code |
|---|---|---|
| Frontend + server proxy | Vercel | `frontend/` with `VITE_CLOUD_MODE=1`; `src/lib/cloudProxy.ts` |
| Cloud API | Render (free web service) | `backend/app/cloud/main.py`, `api.py` |
| Database | Neon PostgreSQL (pooled connection) | `backend/app/cloud/migrations/` |
| Object storage | Private Backblaze B2 bucket (S3 API) | `backend/app/cloud/storage.py` |
| GPU worker | Your workstation, started manually | `backend/app/cloud/worker/` |

**Security model**

- The site is meant to be private behind Vercel Authentication. The Vercel server adds the owner token to API calls; the browser never sees it, and `VITE_*` variables contain no secrets.
- The worker has its own token, accepted only by worker routes; every per-job worker call must carry the lease's fencing token.
- Only Render holds B2 credentials and writes to B2. Browsers and the worker receive short-lived, version-pinned download links; there are no presigned uploads.
- The app role in Neon can read tables and call a fixed list of `SECURITY DEFINER` functions; all ledger changes go through those functions, with state-transition triggers.

**Job lifecycle**

1. The owner creates a job and requests upload slots; each image is sent to Render with a single-use token, checked (size, SHA-256, file type) and written to B2.
2. **Start** queues the job (`waiting → queued`).
3. The worker claims it (`queued → running`) with a lease and a fencing token, downloads the originals through version-pinned links, verifies their SHA-256 and runs the unchanged local pipeline in `cloud-worker/jobs/<job_id>` through the local API in-process.
4. Heartbeats extend the lease and carry stage progress; logs are shipped in batches; owner cancellation reaches the running pipeline.
5. Exports are relayed back through Render; the worker reports `completed`, `failed` or `cancelled` and removes the job folder after a successful run (failed or cancelled folders are kept 7 days, 20 GB at most).
6. If the worker disappears, the lease expires and the job is requeued (two attempts by default), and outputs of the abandoned run are deleted.
7. Deleting a job is refused while it runs; otherwise its objects are deleted by version and the rows are removed once storage is confirmed empty.

**Storage and bandwidth accounting**

- Logical storage quota: 6 GiB. Each object is charged `D × max(n, 1)` while pending and `D × n` afterwards (`n` = upload attempts not yet released); unexplained objects found by periodic bucket scans are added on top. Reservations are released only after a listing confirms the objects are gone, and an attempt whose outcome is unclear keeps its reservation until reconciliation proves it safe. This is an application-enforced logical quota under stated assumptions about B2 (a write that finishes very late is detected and deleted by the next scan), **not a provider-guaranteed physical limit**.
- Render bandwidth: an application budget of 3.5 GiB per month (database maximum 4 GiB), reserved before each transfer. The owner records Render's dashboard meter with an admin command; transfers stop when the meter reaches 4.5 GB. The application's count is an estimate; Render's meter is authoritative.
- Limits: 50 MB per image and 500 MB of originals per job (the practical bound on photo count: about 100 typical phone photos), at least 6 photos to start (`limits.min_files_per_job`), a configurable photo count (`limits.max_files_per_job`, default 2000), 200 MB of outputs per job; at most 2 concurrent uploads and 512 MiB of temporary disk on Render.
- Queue: one job runs on the GPU at a time; the others wait in submission order. The dashboard and the header show a job's position, the jobs ahead of it, whether the workstation is online and, once a few jobs have completed, an approximate wait (`GET /api/jobs/{id}/queue`, which reports only the caller's own position and counts).
- Outages: if the GPU worker stops responding, its job goes back to the queue ("waiting for the workstation") instead of failing, up to `limits.max_lease_expiries` (10) times, and resumes from its completed stages when that workstation picks it up again. A worker cut off from the API keeps its running stage and its lease until the API gives the job away; it retries with backoff and never claims new work while the API is unreachable.

**Cloud mode differences from local mode:** pausing, running single stages and hardware telemetry are local-only; masked images are not stored in the cloud; previews show the originals.

## Requirements

| Component | Version / notes |
|---|---|
| OS | Linux. Developed and tested on Arch Linux. |
| Python | **3.10** for the backend virtual environment (must match Instant-NGP's `pyngp`). |
| Node.js | **22.12 or newer** and npm (tested with Node 26). |
| NVIDIA driver + CUDA | As required by your Instant-NGP build. |
| COLMAP | A local build or a packaged binary; CPU-only works. |
| Instant-NGP | A local CUDA build with Python bindings (`build/pyngp*.so`). |

Hardware used for development: an **RTX 2050 with 4 GB VRAM** handled ~100 images at 800×800 (peak ≈1.35 GB during training; 35,000 steps in about 21 minutes), ~15 GB RAM, a multi-core x86-64 CPU (COLMAP on CPU is the slowest stage). Allow a few hundred MB of disk per job; the cloud worker needs 10 GB free before it claims a job.

## Local installation

This repository contains the backend (`backend/`) and frontend (`frontend/`) only — not COLMAP, Instant-NGP, model weights, datasets or job data. Relative paths *inside* `backend/.env` (such as `JOBS_ROOT=jobs`) resolve against the **workspace root**, the directory containing the clone (or a directory further up that contains both `engines/instant-ngp/` and `website/backend/`):

```
<workspace>/
├── website/              ← this repository, cloned as "website"
├── engines/instant-ngp/  ← optional: your Instant-NGP build (default INSTANT_NGP_ROOT)
├── jobs/                 ← local jobs, created by the backend
└── cloud-worker/jobs/    ← cloud worker jobs, created by the worker (never shared with jobs/)
```

```bash
mkdir neuralcanvas && cd neuralcanvas
git clone https://github.com/Parth-Dhunde/neural-canvas.git website

# Engines: build Instant-NGP with Python bindings and install COLMAP, following their docs.

cd website/backend
python3.10 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # add -r requirements-test.txt to run the tests
cp .env.example .env                       # then edit (see Configuration)

cd ../frontend
npm install
```

`rembg` downloads its U²-Net model on first use (into `~/.u2net/`).

## Configuration

### Local backend (`backend/.env`, ignored by Git; see `.env.example`)

| Variable | Default | Purpose |
|---|---|---|
| `JOBS_ROOT` | `jobs` | Job workspaces (relative to the workspace root, or absolute) |
| `PROTECTED_JOB_IDS` | empty | Comma-separated job ids the API refuses to delete |
| `COLMAP_BINARY` / `COLMAP_USE_GPU` / `COLMAP_CAMERA_MODEL` | `colmap` / `false` / `OPENCV` | COLMAP executable and options |
| `COLMAP_MIN_REGISTRATION_RATIO` | `0.5` | Minimum fraction of images Stage 3 must register |
| `INSTANT_NGP_ROOT` | `engines/instant-ngp` | Your Instant-NGP checkout |
| `INSTANT_NGP_PYTHON` | `python3` | Interpreter that can import `pyngp`; prefer an absolute path to the backend venv's Python |
| `INSTANT_NGP_N_STEPS` | `35000` | Training steps |
| `MESH_RESOLUTION` / `MESH_DENSITY_THRESHOLD` | `256` / `2.5` | Marching cubes |
| `MESH_CLEANUP_*` | see `.env.example` | Smoothing, floater removal and decimation |

### Local frontend (`frontend/.env`, optional)

| Variable | Default | Purpose |
|---|---|---|
| `VITE_BACKEND_URL` | `http://localhost:8000` | Backend URL (also editable in Settings) |

### Cloud mode

Names only; values are created during deployment and never committed (see [docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md)).

| Where | Variables |
|---|---|
| Render (cloud API) | `CLOUD_MODE=1`, `DATABASE_URL` (Neon pooled, app role), `B2_ENDPOINT`, `B2_REGION`, `B2_BUCKET`, `B2_KEY_ID`, `B2_APPLICATION_KEY`, `OWNER_TOKEN_SHA256`, `WORKER_TOKEN_SHA256` (one or two, comma-separated), `TRANSFER_ALLOWED_ORIGIN`; optional `LOG_LEVEL`, `TRANSFER_TMP_DIR`, `MAX_CONCURRENT_TRANSFERS`, `TEMP_DISK_BUDGET_BYTES`, `DB_POOL_MAX`, `RECONCILE_INTERVAL_SECONDS` |
| Vercel, public (build time) | `VITE_CLOUD_MODE=1`, `VITE_TRANSFER_URL` (the Render URL) |
| Vercel, server only | `CLOUD_MODE=1`, `CLOUD_API_URL`, `OWNER_TOKEN` (Sensitive) |
| Workstation worker | `CLOUD_API_URL`, `WORKER_TOKEN`, `WORKER_ID` |
| GitHub environments | `production`: `RENDER_DEPLOY_HOOK_URL`, `VERCEL_TOKEN`, `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID`; `neon-migrations`: `NEON_OWNER_DIRECT_URL` |

Quotas, limits and the bandwidth budget live in the database (`neuralcanvas.limits`), controlled by the owner role, not in environment variables.

## Running locally

```bash
# Terminal 1 — backend
cd website/backend && source .venv/bin/activate
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 — frontend
cd website/frontend && npm run dev
```

Open the URL Vite prints (default **http://localhost:5173**); API docs are at **http://localhost:8000/docs**.

> `--reload` restarts the server whenever a backend file changes, and a pipeline run executes inside its HTTP request, so a reload interrupts it. Leave out `--reload` for long runs.

## Using the application

1. **Create a job** on the Dashboard (**Create New Job**, or *Continue existing job*). Choosing images without a job creates one when you upload.
2. **Choose photographs**: **Browse files**, **Browse folder** or drag and drop images or folders. Review the list (folder paths, renamed duplicates, skipped files), then **Upload**.
   - Take 24–500 sharp photos circling the object with plenty of overlap; consistent lighting, uncluttered background. Transparent and very shiny objects are hard.
3. **Start Reconstruction.** Every remaining stage runs in order; a failed stage can be retried. Pause, resume and cancel are on the dashboard.
4. **Monitor** stage progress, the searchable log terminal and the hardware panel.
5. **Inspect** the Pipeline Snapshot and open **Viewer** to orbit the mesh, compare cleaned and original meshes, view source images and save a PNG snapshot.
6. **Export** GLB, OBJ or PLY from the Viewer. **Jobs** lists, filters, exports (CSV) and deletes jobs; **History** shows finished runs.

To re-run cleanup and export without retraining:

```bash
curl -X POST http://localhost:8000/api/jobs/<job_id>/pipeline/stages/6/reset
curl -X POST http://localhost:8000/api/jobs/<job_id>/pipeline/stages/6/run
curl -X POST http://localhost:8000/api/jobs/<job_id>/pipeline/stages/7/run
```

## User guide

Open **Guide** in the sidebar (or **How to use** on the dashboard) for a beginner-friendly walkthrough: how NeRF reconstruction works, how to photograph an object, the seven stages, reading the statistics, exporting, and troubleshooting (disconnected backend, COLMAP missing, too few registered images, Python mismatch, CUDA out of memory, missing parts, fragments). Its screenshots are real captures (`frontend/public/guide/`).

## Export formats

| Format | Original (Stage 5) | Cleaned (Stage 6) | Notes |
|---|---|---|---|
| **GLB** | ✓ | ✓ | Binary glTF with vertex colours (`COLOR_0`); used by the viewer |
| **OBJ** | ✓ | ✓ | Vertex colours as extra values on `v` lines (non-standard but widely read) |
| **PLY** | ✓ | ✓ | Vertex colours |

Meshes carry vertex colours, not UV textures.

## API overview

**Local API** (`app.main`; full schemas at `/docs`):

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health`, `/version` | Liveness and version |
| GET | `/api/system/engines`, `/api/system/config` | Engine status; read-only pipeline parameters |
| GET | `/api/hardware` | GPU, RAM/VRAM and temperature telemetry |
| GET | `/api/dashboard/summary` | Job counts, medians with sample sizes, storage |
| POST / GET | `/api/jobs` | Create / list jobs |
| GET / DELETE | `/api/jobs/{id}` | Job record / delete a job (409 while running) |
| POST | `/api/jobs/bulk-delete` | Delete several jobs, with a result per job |
| POST | `/api/jobs/{id}/upload` | Upload images (multipart `files`) |
| GET | `/api/jobs/{id}/preview/{file}`, `/images/{original\|masked}/{file}` | Thumbnails and source images |
| GET | `/api/jobs/{id}/pipeline`, `/logs?after=&limit=&tail=` | Stage state; incremental logs |
| POST | `/api/jobs/{id}/pipeline/start` | Run all remaining stages (blocks until the run stops) |
| POST | `/api/jobs/{id}/pipeline/stages/{n}/run`, `/reset` | Run or retry one stage; reset from a stage |
| POST | `/api/jobs/{id}/pipeline/{pause\|resume\|cancel\|recover}` | Execution control |
| GET | `/api/jobs/{id}/mesh`, `/exports`, `/exports/{variant}/{fmt}` | Mesh, verified manifest, downloads |

**Cloud API** (`app.cloud.main`): the same owner routes with the same response shapes (downloads redirect to version-pinned B2 links; pause and single-stage runs return 409), plus `/api/cloud/jobs/{id}/uploads`, `/api/cloud/usage`, `/api/cloud/budget[/meter|/limit]`, `/api/cloud/capabilities`, `/api/transfer/upload` (single-use transfer tokens) and the worker routes under `/api/worker/v1/`.

## Project structure

```
website/                       # this repository
├── backend/
│   ├── app/
│   │   ├── api/               # local FastAPI routers
│   │   ├── cloud/             # cloud mode (never imported by local mode)
│   │   │   ├── main.py, api.py, views.py        # cloud API
│   │   │   ├── db.py, storage.py, writer.py, transfer.py, reconciler.py, tokens.py
│   │   │   ├── migrations/    # 0001_initial, 0002_app_role_grants, bootstrap_roles.sql
│   │   │   ├── migrate.py, bootstrap.py, admin.py, probe_b2.py   # operator tools
│   │   │   └── worker/        # GPU worker: isolation, in-process bridge, runner
│   │   ├── core/ engines/ jobs/ models/ pipeline/ schemas/ services/   # local pipeline
│   ├── tests/                 # pytest (tests/cloud uses pgserver and fakes)
│   ├── requirements.txt, requirements-cloud.txt, requirements-test.txt, .python-version
├── frontend/
│   ├── src/ (components/, hooks/, lib/, routes/, services/, store/, server.ts)
│   ├── tests/                 # node:test unit tests
│   └── vercel.json
├── .github/workflows/         # ci.yml, deploy.yml, migrate.yml
├── docs/CLOUD_DEPLOYMENT.md   # step-by-step cloud setup
├── render.yaml                # Render Blueprint
├── LICENSE
└── README.md
```

## Testing

```bash
# Backend: local pipeline, cloud API, ledger, migrations and privileges, worker
cd website/backend && .venv/bin/python -m pytest -q

# Frontend
cd website/frontend
npm test              # unit tests (node --test)
npx tsc --noEmit      # type check
npm run lint          # ESLint + Prettier
npm run build         # local-mode production build
NITRO_PRESET=vercel VITE_CLOUD_MODE=1 VITE_TRANSFER_URL=https://example.invalid npx vite build   # Vercel output
```

Tests use temporary folders and databases; they never touch `jobs/`, Neon, B2, Render or Vercel. Cloud database tests start a PostgreSQL server bundled in the virtualenv (`pgserver`, from `requirements-test.txt`), so no system PostgreSQL is needed.

## CI/CD

- **`ci.yml`** — on every push and pull request: backend tests (Python 3.10), and frontend lint, typecheck, tests and both production builds.
- **`deploy.yml`** — after CI succeeds on `main` (or manually): triggers the Render deploy hook, then builds and deploys the frontend to Vercel with the Vercel CLI. Both jobs use the `production` environment so each deployment can require approval. Vercel's own Git deployments are disabled (`frontend/vercel.json`).
- **`migrate.yml`** — manual only (`plan` / `apply`) in the `neon-migrations` environment. Migrations follow expand-and-contract: expand migrations are applied before the code that needs them; contract migrations are refused until no older API instance is running and the new code has run for 7 days. The cloud API refuses to start against an incompatible schema.

These workflows have not yet run on GitHub.

## Deployment status

**Not deployed.** No Vercel, Render, Neon or B2 resource is serving this application, and live behaviour of those services has not been verified (B2 caps and versioning details, Render's bandwidth meter and limits, Neon pooling, Vercel Authentication). The ordered setup — Neon, B2, Render, Vercel, GitHub, worker, first job — is in **[docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md)**. `python -m app.cloud.probe_b2` checks the B2 behaviour the design relies on before the first job.

## Limitations

- **Local mode is single-user** with no authentication and permissive CORS; keep the backend bound to `127.0.0.1`.
- **No cross-job GPU lock in local mode.** Runs execute inside the HTTP request that starts them; two simultaneous reconstructions can exhaust a small GPU. The cloud worker waits while the local backend reports a running job (best effort).
- **Browser folder access** uses native pickers only (a page cannot browse arbitrary paths). The `webkitdirectory` fallback cannot report empty sub-folders; drag and drop and the File System Access picker can.
- **Quality metrics.** PSNR is not evaluated; throughput is in steps/s. Older jobs show *Not recorded* for values that were not captured.
- **Mesh quality depends on the capture**: unseen regions are inferred, background removal can clip thin parts, and Stage 6 removes small fragments but does not fill cavities. Vertex colours only, no UV textures.
- **Cloud mode specifics**: the cloud worker must be started manually and jobs wait until it runs; Render's free instance sleeps after 15 idle minutes (about a minute to wake); the 6 GiB quota is logical, not provider-enforced; download bandwidth through a leaked link cannot be capped by the app; the Render bandwidth meter is entered manually.
- **Linux only so far**; hardware telemetry needs `nvidia-smi`.

## Not yet implemented

- Production deployment and live verification of the cloud services (see above).
- Text-to-3D (shown in the engine picker as *Work in progress* and cannot be selected).
- The Compare page (labelled work in progress).
- Viewer-side caching of downloaded models, resuming an interrupted cloud run after a worker restart (the job is requeued instead), and masked images in cloud mode.
- Optional quality evaluation (held-out-view PSNR).
- Multi-user accounts or anonymous per-device workspaces; cloud mode is a single private owner deployment.

## Text-to-3D (future direction)

Instant-NGP needs many photographs of a real object. A planned second workflow would generate a 3D model from a text description, running locally without paid APIs. **Nothing of this is implemented or installed**; the engine picker only shows it as work in progress. Candidates under consideration (unmeasured on the target GPU): Shap-E (text→3D, MIT, small; leading candidate), TripoSR (image→3D, needs a text-to-image step), and larger models (TRELLIS, Hunyuan3D, Cube 3D) that likely need 16 GB+ of VRAM. The backend can host a second engine without touching the photo pipeline: engines sit behind adapters, jobs carry a `job_type`, and statistics are grouped per engine.

## Screenshots

All screenshots are real captures of a running instance (no mockups).

> **Sample data:** the scene shown is 100 RGBA 800×800 views named `r_0.png`–`r_99.png` of a hot dog on a plate. It closely resembles the *hotdog* scene of the NeRF synthetic (Blender) dataset (Mildenhall et al., 2020), but its source has **not been confirmed**. If you redistribute it, check its origin and terms first.

| User guide (dark) | User guide (light) |
|---|---|
| ![User guide, dark theme](docs/screenshots/guide-dark.png) | ![User guide, light theme](docs/screenshots/guide-light.png) |

| Dashboard (light) | Pipeline stages |
|---|---|
| ![Dashboard, light theme](docs/screenshots/dashboard-light.png) | ![Seven completed pipeline stages](docs/screenshots/pipeline-light.png) |

| Job statistics and Pipeline Snapshot | 3D viewer |
|---|---|
| ![Recent jobs, engine statistics and training metrics](docs/screenshots/dashboard-stats-dark.png) | ![Viewer showing the production mesh, inspector and exports](docs/screenshots/viewer-dark.png) |

| Collapsed sidebar (icon rail) | Dashboard (dark) |
|---|---|
| ![Collapsed sidebar rail](docs/screenshots/sidebar-collapsed-dark.png) | ![Dashboard, dark theme](docs/screenshots/dashboard-dark.png) |

| History | Mobile |
|---|---|
| ![History of completed jobs](docs/screenshots/history-light.png) | ![Mobile layout](docs/screenshots/mobile-dark.png) ![Guide on mobile](docs/screenshots/guide-mobile-light.png) |

Screenshots predate the latest dataset-selection and cloud-mode changes; the layout is otherwise current.

## Credits and licences

NeuralCanvas is designed and built by **Parth Dhunde**. Contact: support.nerf@gmail.com.

The NeuralCanvas source code in this repository is released under the [MIT License](LICENSE). **The MIT licence covers only this repository's code.** NeuralCanvas runs third-party software and models that keep their own licences:

| Project | Role | Licence |
|---|---|---|
| [Instant-NGP](https://github.com/NVlabs/instant-ngp), NVIDIA | Reconstruction and meshing | **NVIDIA Source Code License (non-commercial / research use)** |
| [COLMAP](https://github.com/colmap/colmap), J. L. Schönberger et al. | Camera estimation | BSD-3-Clause (its dependencies have their own licences) |
| [rembg](https://github.com/danielgatis/rembg), D. Gatis | Background removal | MIT |
| [U²-Net](https://github.com/xuebinqin/U-2-Net), X. Qin et al. | Model downloaded by rembg | Apache-2.0 |
| [trimesh](https://github.com/mikedh/trimesh), [fast-simplification](https://github.com/pyvista/fast-simplification), [pygltflib](https://gitlab.com/dodgyville/pygltflib) | Mesh processing and export | MIT |
| [FastAPI](https://fastapi.tiangolo.com/), [Pydantic](https://docs.pydantic.dev/), [Uvicorn](https://www.uvicorn.org/) | Backend | MIT / MIT / BSD-3-Clause |
| [psycopg](https://www.psycopg.org/), [boto3](https://github.com/boto/boto3) | Cloud API (database, object storage) | LGPL-3.0 / Apache-2.0 |
| [React](https://react.dev/), [TanStack](https://tanstack.com/), [Three.js](https://threejs.org/), [react-three-fiber / drei](https://github.com/pmndrs), [Tailwind CSS](https://tailwindcss.com/), [Zustand](https://github.com/pmndrs/zustand), [Lucide](https://lucide.dev/) | Frontend | MIT (Lucide: ISC) |

Because Instant-NGP is licensed for non-commercial use, **any use of the full NeuralCanvas pipeline is subject to NVIDIA's licence terms.** Check each dependency's licence before any commercial use.

References:
- T. Müller, A. Evans, C. Schied, A. Keller. *Instant Neural Graphics Primitives with a Multiresolution Hash Encoding.* ACM TOG (SIGGRAPH), 2022.
- J. L. Schönberger, J.-M. Frahm. *Structure-from-Motion Revisited.* CVPR, 2016.
- B. Mildenhall et al. *NeRF: Representing Scenes as Neural Radiance Fields for View Synthesis.* ECCV, 2020.

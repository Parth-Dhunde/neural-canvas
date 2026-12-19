# NeuralCanvas

**Turn a set of photographs of an object into a coloured 3D mesh.**

NeuralCanvas is a full-stack web application around a multi-view 3D reconstruction pipeline. You upload photographs of an object; it removes the backgrounds, estimates camera poses with [COLMAP](https://colmap.github.io/), trains a neural radiance field with NVIDIA [Instant-NGP](https://github.com/NVlabs/instant-ngp), extracts a mesh, checks it for clipping, cleans it up only where a topology safety check allows, and exports it as GLB, OBJ and PLY. A browser workspace shows every stage, the live logs, hardware telemetry and a 3D preview of the result.

It runs in two modes:

- **Local mode** — the browser talks to a FastAPI backend on your own GPU workstation. This is the established, tested workflow.
- **Cloud mode** — the deployed setup: a Vercel-hosted frontend, a Render-hosted API, Neon PostgreSQL and a private Backblaze B2 bucket. Nothing GPU-heavy runs in the cloud: reconstruction still runs on the owner's workstation, through a manually started, pull-based [GPU worker](#gpu-worker). The website and API can be up while the workstation is off; jobs then wait in the queue.

![NeuralCanvas dashboard (dark theme)](docs/screenshots/dashboard-dark.png)

> **Status: alpha.** Local mode works end to end on a single Linux workstation. Cloud mode is deployed (Vercel, Render, Neon, B2) for a single private owner, with the GPU worker on that same workstation; see [Deployment status](#deployment-status) and [Limitations](#limitations).
>
> **New to NeuralCanvas?** The in-app **[user guide](#user-guide)** (`/guide`) walks through photographing an object, running the pipeline and exporting the model.
>
> **Contact:** support.nerf@gmail.com

---

## Contents

- [Features](#features)
- [Tech stack](#tech-stack)
- [How the pipeline works](#how-the-pipeline-works)
- [Mesh diagnostics and cleanup safety](#mesh-diagnostics-and-cleanup-safety)
- [Reconstruction metrics](#reconstruction-metrics)
- [Architecture](#architecture)
- [Cloud mode](#cloud-mode)
- [Requirements](#requirements)
- [Local installation](#local-installation)
- [Configuration](#configuration)
- [Running locally](#running-locally)
- [GPU worker](#gpu-worker)
- [Status indicators](#status-indicators)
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
- **Mesh diagnostics and cleanup safety.** A read-only clipping check reports whether the extraction box cut the object, and a topology safety gate rejects any cleanup that adds holes or non-manifold edges, falling back to the original mesh. The viewer states which mesh is exported and why. See [Mesh diagnostics and cleanup safety](#mesh-diagnostics-and-cleanup-safety).
- **Verified exports.** Original and cleaned meshes in GLB, OBJ and PLY, each checked on disk before it is offered.
- **3D viewer** (Three.js) with wireframe, statistics, a PNG snapshot of the view, and the original and masked source images.
- **Live monitoring.** Per-stage progress, an incremental log terminal, and GPU/CPU/RAM/VRAM telemetry from `nvidia-smi` (polled every 1.5 s in local mode; reported by the GPU worker in cloud mode).
- **Phone capture.** On touch devices, *Take photos* opens the camera and *Choose from gallery* the photo library; a capture checklist suggests six directions (front, sides, back, top, low angle) and counts towards the minimum. Captured photos are kept in the browser (IndexedDB) until they are uploaded, so a reload does not lose them. HEIC/HEIF, WebP and RAW files are refused with advice to switch the camera to JPEG.
- **Run control.** Run the whole pipeline, run or retry one stage, reset from a stage, and pause, resume or cancel a running pipeline.
- **Job management.** Jobs table with search, filters, sorting and pagination; CSV export; single and bulk deletion with confirmation (running jobs are refused; deletion removes only the job's own folder, never follows symlinks, and is idempotent). `PROTECTED_JOB_IDS` makes chosen jobs undeletable.
- **Availability.** The header shows the backend (local mode) or the API and the GPU workstation separately (cloud mode), with automatic reconnection; actions that need the backend are disabled with an explanation while it is offline. See [Status indicators](#status-indicators).
- **Reconstruction metrics.** A metrics page per job (`/jobs/<id>`) covering quality, dataset and COLMAP registration, training (with a loss-by-step chart), per-stage performance, mesh topology and the cleanup and export decision; a technical summary on the dashboard and in the viewer; and a side-by-side **Compare** of two to four jobs. See [Reconstruction metrics](#reconstruction-metrics).
- **Recorded statistics only.** Values that were never captured read **Not recorded**; PSNR, SSIM and LPIPS, which the pipeline does not measure, read **Not evaluated**.
- **Settings** saved in the browser: backend URL (with a connection test), default engine, theme, dense tables and terminal-on-launch; pipeline parameters are shown read-only from the backend.
- **Built-in user guide** at `/guide`; dark and light themes (plus *System*, which follows the device), switchable from the top bar; and a resizable, collapsible sidebar. The 3D viewport stays neutral in both themes.

Cloud mode (deployed):

- Cloud API with owner authentication through a server-side proxy, single-use transfer tokens, and a job queue served to a pull-based GPU worker.
- A live queue position and approximate wait for each job, and recovery from workstation outages (jobs are requeued and resume from their completed stages).
- Storage and bandwidth accounting with crash-safe upload recovery; see [Cloud mode](#cloud-mode).

| Upload | Pipeline progress |
|---|---|
| ![Ingest panel with the drop zone, engine picker, photo checklist and uploaded thumbnails](frontend/public/guide/upload-dark.png) | ![Pipeline panel with all seven stages completed](frontend/public/guide/pipeline-dark.png) |

## Tech stack

| Layer | Technologies |
|---|---|
| Frontend | React 19, TanStack Start / Router, Vite, TypeScript, Tailwind CSS 4, Zustand, Three.js (react-three-fiber, drei), Framer Motion, sonner, Lucide icons |
| Backend API | Python 3.10, FastAPI, Pydantic, Uvicorn; job state on the filesystem in local mode |
| Reconstruction | rembg (U²-Net), COLMAP, NVIDIA Instant-NGP (CUDA), trimesh, fast-simplification, pygltflib |
| Cloud mode | Vercel (frontend and server proxy), Render (cloud API), Neon PostgreSQL (psycopg), Backblaze B2 via its S3 API (boto3) |
| Testing and CI | pytest with `pgserver`, `node --test`, ESLint, Prettier, TypeScript; GitHub Actions |

## How the pipeline works

```mermaid
flowchart LR
    U["1 · Upload<br/>validate JPG / PNG"] --> M["2 · Background removal<br/>rembg"]
    M --> C["3 · Camera estimation<br/>COLMAP"]
    C --> T["4 · Reconstruction<br/>Instant-NGP training"]
    T --> G["5 · Mesh generation<br/>marching cubes + clipping check"]
    G --> CL["6 · Mesh cleanup<br/>repair · floaters · smoothing · decimation"]
    CL --> Gate{"Safety gate:<br/>new holes or<br/>non-manifold edges?"}
    Gate -- "no: accepted" --> EC["7 · Export<br/>cleaned mesh preferred"]
    Gate -- "yes: rejected" --> EO["7 · Export<br/>original Stage 5 mesh"]
```

Each job is a folder under `jobs/<job_id>/`. Stage state (status, progress, start and end times) is stored in `pipeline.json` and job metadata in `metadata.json`. A job's overall status and progress are always derived from the persisted stages, so they stay correct across restarts and for jobs created by older versions.

| # | Stage | What happens | Main output |
|---|---|---|---|
| 1 | **Upload** | Images are validated (JPG/PNG, max 50 MB and 40 MP each; sent in batches, `MAX_UPLOAD_FILES_PER_REQUEST` = 100 per request, no limit per job) and thumbnails are generated. A run needs at least `MIN_RECONSTRUCTION_PHOTOS` (6) photos before camera estimation. | `uploaded_images/` |
| 2 | **Background removal** | rembg produces an RGBA cut-out for each image. | `masked_images/` |
| 3 | **Camera estimation** | COLMAP `feature_extractor` → `exhaustive_matcher` → `mapper`; the best sparse model becomes `transforms.json`. Fails if fewer than `COLMAP_MIN_REGISTRATION_RATIO` of the images register. | `camera/transforms/transforms.json` |
| 4 | **Reconstruction** | Instant-NGP `scripts/run.py --scene … --n_steps … --save_snapshot …`. Final loss, steps/s, checkpoint count and peak VRAM are recorded. | `instant_ngp/snapshot.msgpack`, `training.log` |
| 5 | **Mesh generation** | Instant-NGP marching cubes inside the training box, then a read-only clipping check against that box. | `meshes/<run>/mesh.{ply,obj,glb}`, `diagnostics.json` |
| 6 | **Mesh cleanup** | trimesh repair, removal of small disconnected pieces, Taubin smoothing, decimation above a face-count threshold, then the topology safety gate; a `cleanup.json` report. | `meshes/<run>/cleanup/<id>/mesh.{ply,obj,glb}` (or `rejected_mesh.ply`) |
| 7 | **Export** | Verifies the original and cleaned files and writes a manifest. The viewer prefers the cleaned GLB when cleanup was accepted, and the original otherwise. | `exports/manifest.json` |

### COLMAP and Instant-NGP

Neither engine is shipped with NeuralCanvas. Both are separate local builds, called as subprocesses behind adapter interfaces (`backend/app/engines/<kind>/`):

- **COLMAP** is found through `COLMAP_BINARY` (a name on `PATH` or an absolute path; the development workstation uses a CPU build under `<workspace>/engines/colmap/`). A CPU build works (`COLMAP_USE_GPU=false`). Camera estimation occasionally fails to register enough images on the first attempt; retrying the stage usually succeeds (the cloud worker retries it once automatically).
- **Instant-NGP** ([Müller et al., SIGGRAPH 2022](https://github.com/NVlabs/instant-ngp)) is driven through its own `scripts/run.py`, using `INSTANT_NGP_PYTHON`, which must be the Python version its `pyngp` bindings were compiled for (3.10 here). On startup the backend checks the checkout, the build and the bindings and blocks reconstruction with a clear error if one is missing.

## Mesh diagnostics and cleanup safety

A Stage 5 mesh can be clipped (cut open where the object reached the extraction box), carry floaters (small disconnected pieces), and contain holes or non-manifold edges. NeuralCanvas reports these problems and never lets cleanup make the surface worse. It does **not** guarantee a clean or complete model: cleanup cannot fill areas no photo covered or restore clipped parts.

**Clipping check (Stage 5, read-only).** After marching cubes, `diagnostics.json` is written beside the mesh and a `Clipping check: <verdict> - <reason>` line is logged. Stage 6 repeats the check for its input and output. Verdicts:

| Verdict | Meaning |
|---|---|
| `clear` | No geometry within one grid cell of the extraction box |
| `floaters_at_box` | Only small disconnected pieces are cut by or touch the box |
| `near_box` | The main piece comes within one grid cell of the box (or slightly past it) without being cut |
| `clipped` | A significant piece is cut open by the box; that part of the object is missing |
| `box_mismatch` | Much of the significant geometry lies outside the derived box, so clipping cannot be judged |
| `box_unknown` | No box could be derived; topology only |
| `empty` | No usable faces |
| `error` | The check itself failed (logged as *Clipping diagnostics unavailable*); it never fails the stage |

The results are shown in the *Mesh* section of the job's metrics page and in the viewer's *Technical* panel, and are also in the job log (search the terminal for `Clipping check`) and in `diagnostics.json`.

**Topology safety gate (Stage 6).** Cleanup removes pieces under `MESH_CLEANUP_MIN_COMPONENT_FACES` (12) faces, smooths with Taubin smoothing and decimates meshes above `MESH_CLEANUP_DECIMATE_MIN_FACES` (50,000). The gate then counts open (boundary) edges, holes (boundary loops) and non-manifold edges on the original input, on the mesh after floater removal and on the cleaned output; the output is compared against the lower of the first two counts, because floater removal can legitimately delete pieces (and their holes). If any count goes up, the cleaned result is rejected (`mesh_cleanup.status = "rejected"`, reasons in `cleanup.json` and the log), only `rejected_mesh.ply` is kept for inspection, and Stage 7 exports the original Stage 5 mesh. Defects the input already had are allowed.

**What the viewer shows.** The Inspector's *Cleanup* row and *Export* section use these labels (`frontend/src/lib/meshSelection.ts`); *Details* lists the reasons:

| Label | Short | When |
|---|---|---|
| Cleaned mesh exported | Accepted | Cleanup passed the safety gate |
| Cleanup rejected — original mesh exported | Rejected | The gate found new holes or non-manifold edges |
| Cleanup failed — original mesh exported | Failed | Cleanup raised an error |
| Cleanup not run — original mesh exported | Not run | Stage 6 has not run on the current Stage 5 mesh |
| Cleaned mesh unavailable — original mesh exported | Unavailable | Cleanup succeeded but its files failed export verification |

| Clipping check in the log | Safety gate rejecting a cleanup | Export section after a rejection |
|---|---|---|
| ![Terminal filtered on "Clipping check": the cleanup input and output are both reported as clipped on +y](frontend/public/guide/clipping-log-dark.png) | ![Terminal filtered on "safety gate": cleanup opened 135 new holes and 172 non-manifold edges, so the original Stage 5 mesh is used](frontend/public/guide/cleanup-log-dark.png) | ![Viewer Export section: "Cleanup rejected — original mesh exported" with the reasons expanded](frontend/public/guide/cleanup-dark.png) |

## Reconstruction metrics

`GET /api/jobs/{id}` returns a `metrics` object (version 1) built from what the job recorded; the job list and dashboard responses leave it out (`metrics: null`) to keep polling light. It is assembled read-only from the job record, `pipeline.json`, the COLMAP text model, `diagnostics.json`, `cleanup.json` and the export manifest. The metrics object contains no file-system paths. In cloud mode the worker uploads the same view, so metrics persist in the existing `job_view` column with no migration.

| Section | Contents | Recorded from |
|---|---|---|
| Quality | PSNR, SSIM and LPIPS (*Not evaluated*, with the reason), final training loss | — / Stage 4 |
| Dataset | Photos uploaded, background-removal counts, eligible and registered images, registration %, camera model, sparse points, mean track length, observations per image, mean reprojection error | Stages 2–3 |
| Training | Steps completed vs configured, final loss, a loss history of up to 200 points, duration, steps/s, peak VRAM, checkpoints, GPU, driver and CUDA | Stage 4 |
| Performance | Start, finish and duration per stage, processing time (stages 2–7, only when all were timed) and the slowest stage | Pipeline state |
| Mesh | Extraction method, grid resolution and density threshold, extraction bounds, raw vertex and face counts, clipping verdict, connected pieces, largest piece share, open, non-manifold and degenerate edges/faces | Stages 5–6 |
| Cleanup & export | Decision, reasons, topology before and after, what was removed, smoothed and decimated, which mesh is exported and why, file sizes per format | Stages 6–7 |

**Not evaluated, by design.** Every uploaded photo is used for training and no evaluation renders are made, so there are no held-out views to score; PSNR, SSIM and LPIPS are never derived from the training loss. The training loss is the moving average Instant-NGP reports for its own training rays, so it is not comparable across different photo sets. A possible opt-in evaluation mode (not implemented) would hold back every *n*-th registered photo, train on the rest, render the held-out poses after Stage 4 and store PSNR and SSIM (and LPIPS, which needs an extra network) with the number of evaluation images.

**Older jobs.** Jobs that ran before this version are read back where their files allow it (the training log for the loss history and steps, the COLMAP model for registration, the masked images for background-removal counts), labelled *older run*. Stage timings, GPU, driver, VRAM and extraction parameters that were never saved read *Not recorded*. Nothing is written back to old jobs.

## Architecture

### At a glance

```mermaid
flowchart LR
    User["Browser"]
    subgraph Hosted["Hosted services (no GPU)"]
        V["Vercel<br/>frontend + server proxy"]
        R["Render<br/>cloud API: jobs, queue,<br/>state, storage access"]
        N[("Neon PostgreSQL")]
        S[("Backblaze B2<br/>private bucket")]
    end
    subgraph WS["GPU workstation (owner's machine)"]
        W["GPU worker<br/>COLMAP · Instant-NGP<br/>mesh · cleanup · export"]
    end
    User --> V --> R
    R --> N
    R --> S
    W -- "outbound only: claims jobs,<br/>sends logs and results" --> R
```

The backend API coordinates jobs, storage, state and the worker; it runs no reconstruction. COLMAP and Instant-NGP run only on the GPU workstation, in a separate worker process that is started manually, so reconstruction is available only while that worker runs. In local mode the same pipeline runs inside a FastAPI backend on the workstation itself.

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

Cloud mode is deployed: the frontend on Vercel, the API on Render, the database on Neon and the files in a private B2 bucket. Its behaviour is covered by automated tests that use embedded PostgreSQL (`pgserver`) and in-memory or emulated S3 storage, so CI never touches the real providers.

**What runs where**

| Runs in the cloud (always on, no GPU) | Runs on the GPU workstation (only while the worker is started) |
|---|---|
| The website (Vercel), the API, job records, the queue, logs, photo and model storage (Render, Neon, B2) | COLMAP, Instant-NGP, mesh extraction, cleanup and export (`python -m app.cloud.worker`) |

While the workstation is offline you can still open the site, create jobs, upload photos, start jobs (they join the queue), view and download finished models, and delete jobs. Nothing is reconstructed until the worker is running again.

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
2. **Start** queues the job (`waiting → queued`); the API refuses it with fewer than `limits.min_files_per_job` (6) committed photos.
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

**Cloud mode differences from local mode:** pausing, resuming, running or resetting single stages and live `/api/hardware` telemetry are local-only (`GET /api/cloud/capabilities` lists them as unsupported); hardware values come from the worker's reports instead; masked images are not stored in the cloud, so previews show the originals.

**Engine and hardware status in cloud mode.** The API does not run the engines; it relays what the worker last reported (`system_view` in `worker_status`, sent when the worker starts, when its state changes and at least every 5 minutes). `GET /api/system/engines` returns that report if the worker has been in contact within 15 minutes, otherwise a placeholder that the UI shows as *Waiting for workstation*. The page re-reads engine status when the workstation comes back online.

## Requirements

| Component | Version / notes |
|---|---|
| OS | Linux. Developed and tested on Arch Linux. |
| Python | **3.10** for the backend virtual environment (must match Instant-NGP's `pyngp`). |
| Node.js | **22.12 or newer** and npm (tested with Node 26). |
| NVIDIA driver + CUDA | As required by your Instant-NGP build. |
| COLMAP | A local build or a packaged binary; CPU-only works. |
| Instant-NGP | A local CUDA build with Python bindings (`build/pyngp*.so`). |

Hardware used for development: an **RTX 2050 laptop GPU with 4 GB VRAM**, ~15 GB RAM and a multi-core x86-64 CPU. On it, test objects of 50–200 photos trained (35,000 steps) in roughly 20–30 minutes with under 2 GB of peak training VRAM; COLMAP on the CPU adds several minutes. These are observations from one machine, not guarantees. Allow a few hundred MB of disk per job; the cloud worker needs 10 GB free before it claims a job.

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
| Workstation worker (`cloud-setup/worker.env`) | `CLOUD_API_URL`, `WORKER_TOKEN`, `WORKER_ID`; engine settings come from `backend/.env` as in local mode |
| Operator scripts (`cloud-setup/cloud.env`, outside Git) | `NEON_DATABASE_URL`, `NEON_DATABASE_URL_POOLED` for `verify_neon.sh`; `B2_KEY_ID`, `B2_APPLICATION_KEY`, `B2_BUCKET_NAME` only for `verify_b2.sh` / `configure_b2_bucket.sh` (the setup key was deleted after setup, so the key fields are normally empty; supply a key for one session with `read -rs` when needed) |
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

## GPU worker

In cloud mode the reconstruction runs in the GPU worker, a process you start on the workstation. It pulls jobs from the Render API, runs the unchanged local pipeline (COLMAP → Instant-NGP → mesh → cleanup → export) in-process on the local GPU, and sends logs, progress and the exported meshes back. It never accepts incoming connections and holds no B2 or database credentials.

### Start

```bash
cd <workspace>/website/backend
set -a
. ../../cloud-setup/worker.env
set +a
.venv/bin/python -m app.cloud.worker --forever
```

- **Run it from `website/backend`.** The pipeline reads its engine settings (`COLMAP_BINARY`, `INSTANT_NGP_ROOT`, `INSTANT_NGP_PYTHON`, …) from `backend/.env` relative to the current directory, exactly like the local backend. The worker puts the venv's `bin/` first on `PATH`, so `INSTANT_NGP_PYTHON=python3` resolves to the venv's Python.
- **`set -a … set +a`** exports every variable in `worker.env`; the worker reads only its environment, never a file.
- **`--forever`** keeps it polling. Without it the worker exits after 30 minutes without a queued job, and jobs submitted later wait until it is started again. `--once` processes at most one job and exits (useful for a test).

### `worker.env`

`<workspace>/cloud-setup/worker.env` is outside the Git repository and must stay mode `600` (`chmod 600 cloud-setup/worker.env`): it holds the worker token, which lets anyone holding it claim jobs and download their photos. It contains three variables:

| Variable | Purpose |
|---|---|
| `CLOUD_API_URL` | The Render API URL (`https://…`; `http://127.0.0.1…` is accepted for local tests only) |
| `WORKER_TOKEN` | The worker's secret (at least 32 characters). Render stores only its SHA-256 (`WORKER_TOKEN_SHA256`) |
| `WORKER_ID` | A name for this workstation: 1–64 characters of `a-z`, `0-9`, `_`, `-` |

Never commit this file, paste its values into documentation, issues or chat, or copy it into the repository. To rotate the token, put the new hash next to the old one in `WORKER_TOKEN_SHA256` (comma-separated), update `worker.env`, restart the worker, then remove the old hash.

### Stop

Press **Ctrl+C** in the worker's terminal. It prints `Worker stopped. A job in progress is requeued when its lease expires.` and releases its lock. A job that was running keeps its folder and completed stages; it goes back to the queue when its lease expires and resumes from its completed stages when this workstation claims it again (the interrupted stage starts over; COLMAP and Instant-NGP cannot resume mid-stage).

### Confirm it is online

- In the worker's terminal, regular `HTTP Request: … 200 OK` lines (its polls and heartbeats) mean it is talking to the API; it logs `Claimed job_… (attempt …)` when it takes a job and `Cloud API unreachable …` if it cannot reach the API.
- In the website header the GPU indicator turns green (**Worker online**) within about 30 s (the page checks `/api/cloud/worker` every 30 s; the API counts the workstation online if it was heard from in the last 120 s). The status popover shows the last contact, and the Components list shows Instant-NGP **Ready** once the worker has reported its engines.

### How it behaves

- **One job at a time.** The API hands out one running job at a time (single active claim), in submission order. Only one worker can use `cloud-worker/jobs/` (it takes an exclusive lock; a second one refuses to start).
- **Shares the GPU politely.** Before claiming, it checks the local backend on `127.0.0.1:8000`; while that reports a running local job, it waits and the website shows *Workstation busy*.
- **Disk.** It needs **10 GB free** on the workstation disk or it stops claiming and reports *Worker error: Less than 10 GB free…*. Successful job folders are removed; failed or cancelled ones are kept for 7 days (20 GB at most) for diagnosis.
- **Isolated folder.** It works only in `<workspace>/cloud-worker/jobs/` (created with a marker file on first start) and refuses to start if that path is a symlink or overlaps the local `jobs/` folder.
- **API unavailable.** An outage is not a failure. The worker claims nothing new, keeps a running stage going locally, and retries with exponential backoff (up to 60 s between attempts during a job, 5 minutes while idle). If the API gives the job away meanwhile (lease expired), the job is requeued, up to `limits.max_lease_expiries` (10) times.
- **Camera estimation** is retried once automatically if COLMAP fails to register enough images on the first try.

### Troubleshooting

| Message or symptom | Cause and fix |
|---|---|
| `Worker refused to start: CLOUD_API_URL must be …` / `WORKER_TOKEN is missing or too short` / `WORKER_ID must be …` | `worker.env` was not loaded into the environment (use `set -a; . …; set +a` in the same shell) or a value is malformed. |
| `Worker refused to start: Another cloud worker is already using this root` | A worker is already running; stop it first (`pgrep -af app.cloud.worker`). |
| `Worker refused to start: … symlink … / overlaps the local jobs directory` | `cloud-worker/jobs` must be a real folder, separate from `JOBS_ROOT`. |
| `Cloud API unreachable …; retrying with backoff` | Render is waking up (about a minute after 15 idle minutes) or down; the worker retries on its own. |
| HTTP 401 from worker routes | The token does not match `WORKER_TOKEN_SHA256` on Render. |
| *Workstation busy* in the header | A local-mode job is running on the GPU; the worker starts when it finishes. |
| Jobs stay *queued*, header shows *Waiting for workstation* | The worker is not running, or exited after 30 idle minutes because `--forever` was left out. |
| Instant-NGP *not ready* in the Components list | The worker reported a real engine problem; check `backend/.env` (`INSTANT_NGP_PYTHON` must be the Python 3.10 the bindings were built for). |

## Status indicators

| Mode | Header | Meaning |
|---|---|---|
| Local | **Backend connected** / *Connecting…* / *Reconnecting…* / **Backend disconnected** / *You're offline* | The browser's link to the local FastAPI backend. |
| Cloud | **API connected** / *Connecting…* / *Reconnecting…* / **API disconnected** / *You're offline* | The browser's link to the Render API (through the Vercel proxy). |
| Cloud | **Worker online** / *Waiting for workstation* / *Workstation busy* / **Worker error** / *Checking workstation…* / *Workstation unknown* | The GPU workstation, as last reported to the API. *Workstation unknown* is shown while the API itself is unreachable. |

API and workstation are independent: a healthy API with the workstation off is **API connected + Waiting for workstation**, never "disconnected". The status popover's Components list shows Instant-NGP as *Waiting for workstation* until the worker reports, and *Disconnected* while the API is unreachable, so it never shows a stale "Ready" or "Missing".

## Using the application

1. **Create a job** on the Dashboard (**Create New Job**, or *Continue existing job*). Choosing images without a job creates one when you upload.
2. **Choose photographs**: **Browse files**, **Browse folder** or drag and drop images or folders. Review the list (folder paths, renamed duplicates, skipped files), then **Upload**.
   - Roughly 60–150 sharp photos circling the object with plenty of overlap work well; at least 6 are required, but six does not guarantee a usable model. Use consistent lighting and an uncluttered background. Transparent and very shiny objects are hard.
   - If the dashboard reports unfinished uploads, add the same files again; the job cannot start until they arrive intact.
3. **Start Reconstruction.** Every remaining stage runs in order; a failed stage can be retried. Pause, resume and cancel are on the dashboard.
4. **Monitor** stage progress, the searchable log terminal and the hardware panel.
5. **Inspect** the Pipeline Snapshot and open **Viewer**: drag to rotate, scroll to zoom, right-drag to pan and *Reset* to return to the starting view; compare cleaned and original meshes, read the cleanup result in the Inspector, view source images and save a PNG snapshot.
6. **Export** GLB, OBJ or PLY from the Viewer. **Jobs** lists, filters, exports (CSV) and deletes jobs; **History** shows finished runs; the **Metrics** action on either opens the job's metrics page, and **Compare** shows two to four jobs side by side.

To re-run cleanup and export without retraining:

```bash
curl -X POST http://localhost:8000/api/jobs/<job_id>/pipeline/stages/6/reset
curl -X POST http://localhost:8000/api/jobs/<job_id>/pipeline/stages/6/run
curl -X POST http://localhost:8000/api/jobs/<job_id>/pipeline/stages/7/run
```

## User guide

Open **Guide** in the sidebar (or **How to use** on the dashboard) for a beginner-friendly walkthrough, grouped as:

- **Introduction:** what NeuralCanvas does, how photos become a 3D model, photo requirements, formats and limits.
- **Getting started:** backend or API/workstation status, creating a job, uploading files or folders, choosing the engine, continuing a job.
- **The pipeline:** the seven stages in plain language.
- **Monitoring:** job statuses, progress, the log terminal, the queue, and hardware and training statistics.
- **Mesh quality:** the clipping check, floaters, the cleanup safety gate and every cleanup result label.
- **Viewing and exporting:** viewer controls, original vs cleaned meshes, GLB/OBJ/PLY downloads.
- **Reference:** History, Compare and Settings (including the theme), troubleshooting, tips and current limitations.

The Guide adapts its wording to local or cloud mode. Its screenshots (`frontend/public/guide/`, a dark and a light variant of each, swapped with the theme) are real captures of the app in local mode.

![The in-app Guide, dark theme](docs/screenshots/guide-dark.png)

## Export formats

| Format | Original (Stage 5) | Cleaned (Stage 6) | Notes |
|---|---|---|---|
| **GLB** | ✓ | ✓ | Binary glTF with vertex colours (`COLOR_0`); used by the viewer |
| **OBJ** | ✓ | ✓ | Vertex colours as extra values on `v` lines (non-standard but widely read) |
| **PLY** | ✓ | ✓ | Vertex colours |

Meshes carry vertex colours, not UV textures. The cleaned variant exists only when cleanup was accepted; otherwise the original is the exported mesh (see [Mesh diagnostics and cleanup safety](#mesh-diagnostics-and-cleanup-safety)). In the Viewer, the Inspector's *Export* section links all three formats of the mesh being shown (with an *Original:* line for the Stage 5 files while the cleaned mesh is shown), and *Export mesh* downloads its GLB. Every file is verified before it is offered; a missing or damaged file is reported instead of served.

## API overview

**Local API** (`app.main`; full schemas at `/docs`):

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health`, `/version` | Liveness and version |
| GET | `/api/system/engines`, `/api/system/config` | Engine status; read-only pipeline parameters |
| GET | `/api/hardware` | GPU, RAM/VRAM and temperature telemetry |
| GET | `/api/dashboard/summary` | Job counts, medians with sample sizes, storage |
| POST / GET | `/api/jobs` | Create / list jobs |
| GET / DELETE | `/api/jobs/{id}` | Job record with its [metrics](#reconstruction-metrics) / delete a job (409 while running) |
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
│   │   │   ├── queue.py       # queue position, wait estimate, workstation status
│   │   │   ├── migrations/    # 0001_initial, 0002_app_role_grants, 0003_capture_limits_and_recovery (+ .down.sql), bootstrap_roles.sql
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

| Workflow | Trigger | What it does |
|---|---|---|
| **`ci.yml`** (CI) | Every push to `main` and every pull request | Backend tests on Python 3.10 (`pytest`, with `pgserver` and storage fakes, never the real providers); frontend `npm ci`, lint, typecheck, unit tests, the local-mode build and the Vercel build (`NITRO_PRESET=vercel`, `VITE_CLOUD_MODE=1`). |
| **`deploy.yml`** (Deploy) | After CI succeeds on a push to `main`, or manually | 1. **Render:** calls the deploy hook (`RENDER_DEPLOY_HOOK_URL`); the new instance refuses to start on an incompatible schema. 2. **Vercel** (after Render): `vercel pull`, `vercel build --prod` with `NITRO_PRESET=vercel`, `vercel deploy --prebuilt --prod`, using the commit CI tested. |
| **`migrate.yml`** (Database migration) | Manual only, input `plan` or `apply` | Runs `python -m app.cloud.migrate plan\|apply` against Neon with `NEON_OWNER_DIRECT_URL`. |

**Approvals.** Both Deploy jobs run in the GitHub environment `production`, and migrations in `neon-migrations`; [docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md) §5 sets you as the required reviewer for both, so nothing reaches production or the database without approval. Those reviewer rules live in the GitHub repository settings, not in this repository. Vercel's own Git deployments are disabled (`frontend/vercel.json`), so production deploys only come from this workflow.

**Order of operations.** Migrations are never run by Deploy. They follow expand-and-contract: apply an expand migration (`plan`, then `apply`) **before** deploying code that needs it; contract migrations are refused until no older API instance is running and the new code has run for 7 days.

## Deployment status

**Deployed** for a single private owner: the frontend on Vercel, the cloud API on Render (free web service, see `render.yaml`), Neon PostgreSQL and a private, versioned B2 bucket. Deployments go through the GitHub workflows above. The GPU worker runs on the owner's workstation when started manually; reconstruction is only available while it runs. There is no cloud GPU. The free Render instance sleeps when idle and is not guaranteed to be reachable at any given time.

The ordered setup (Neon, B2, Render, Vercel, GitHub, worker, first job) is in **[docs/CLOUD_DEPLOYMENT.md](docs/CLOUD_DEPLOYMENT.md)**. `python -m app.cloud.probe_b2` checks the B2 behaviour the design relies on (run it with the B2 variables in your shell only).

## Limitations

- **Local mode is single-user** with no authentication and permissive CORS; keep the backend bound to `127.0.0.1`.
- **No cross-job GPU lock in local mode.** Runs execute inside the HTTP request that starts them; two simultaneous reconstructions can exhaust a small GPU. The cloud worker waits while the local backend reports a running job (best effort).
- **Browser folder access** uses native pickers only (a page cannot browse arbitrary paths). The `webkitdirectory` fallback cannot report empty sub-folders; drag and drop and the File System Access picker can.
- **Quality metrics.** PSNR, SSIM and LPIPS are not evaluated (no held-out views); throughput is in steps/s. Older jobs show *Not recorded* for values that were not captured, and mesh surface area is not calculated.
- **Mesh quality depends on the capture**: unseen regions are inferred, background removal can clip thin parts, and Stage 6 removes small fragments but does not fill cavities. Vertex colours only, no UV textures.
- **Cloud mode specifics**: reconstruction needs the workstation and its worker, started manually, and jobs wait in the queue until it runs; one job runs at a time; Render's free instance sleeps after 15 idle minutes (about a minute to wake); the 6 GiB quota is logical, not provider-enforced; download bandwidth through a leaked link cannot be capped by the app; the Render bandwidth meter is entered manually; wait estimates are approximate.
- **Small GPU.** The development GPU has 4 GB of VRAM; very large photo sets or high resolutions can run out of memory.
- **Linux only so far**; hardware telemetry needs `nvidia-smi`.

## Not yet implemented

- Text-to-3D (shown in the engine picker as *Work in progress* and cannot be selected).
- Engine comparison on the same photos (the Compare page compares jobs; a second engine does not exist yet).
- Viewer-side caching of downloaded models, resuming a stage from the middle (an interrupted stage starts again), and masked images in cloud mode.
- Optional quality evaluation (held-out-view PSNR, SSIM and LPIPS; see [Reconstruction metrics](#reconstruction-metrics)).
- Multi-user accounts or anonymous per-device workspaces; cloud mode is a single private owner deployment.

## Text-to-3D (future direction)

Instant-NGP needs many photographs of a real object. A planned second workflow would generate a 3D model from a text description, running on the GPU workstation without paid APIs. **Nothing of this is implemented or installed**; the engine picker only shows it as work in progress. The design under investigation keeps the existing architecture (it would be a new job type handled by the same worker and queue), and model candidates have not been measured on the 4 GB target GPU. The backend can host a second engine without touching the photo pipeline: engines sit behind adapters, jobs carry a `job_type`, and statistics are grouped per engine.

## Screenshots

All screenshots are real captures of the current app running in local mode (no mockups), taken at 1440×900 unless they are panel crops. The Guide images live in `frontend/public/guide/` (dark and light variants); the full-page captures live in `docs/screenshots/`.

> **Sample data:** the model shown is a completed reconstruction of 200 RGBA 800×800 renders named `r_0.png`–`r_199.png` of an upholstered chair. They closely resemble the *chair* scene of the NeRF synthetic (Blender) dataset (Mildenhall et al., 2020), but their source has **not been confirmed**; check the origin and terms before redistributing them. The cleanup-rejection images come from a second test job whose photos are deliberately not shown; its cleanup was re-run with the current code to produce them. The mesh is shown as reconstructed, without retouching.

| Dashboard (dark) | Dashboard (light) |
|---|---|
| ![Dashboard in the dark theme: Ingest panel, hardware telemetry and status bar](docs/screenshots/dashboard-dark.png) | ![Dashboard in the light theme](docs/screenshots/dashboard-light.png) |

| Completed job with logs | Jobs |
|---|---|
| ![Pipeline panel with seven completed stages and the terminal showing the export log](docs/screenshots/job-completed-dark.png) | ![Jobs table with status, progress, training time and actions](docs/screenshots/jobs-dark.png) |

| 3D viewer | Viewer export options |
|---|---|
| ![Viewer with the reconstructed chair mesh, toolbar and inspector](docs/screenshots/viewer-dark.png) | ![Viewer inspector showing "Cleaned mesh exported" with GLB, OBJ and PLY downloads](docs/screenshots/viewer-export-dark.png) |

| History | Settings |
|---|---|
| ![History of finished jobs with training time, final loss and exports](docs/screenshots/history-dark.png) | ![Settings, Interface section with the theme switch](docs/screenshots/settings-dark.png) |

| Job metrics | Compare |
|---|---|
| ![Job metrics page: headline values, the quality section explaining why PSNR is not evaluated, and the training-loss chart](docs/screenshots/metrics-dark.png) | ![Compare page with two jobs side by side as bars and a table of all compared values](docs/screenshots/compare-dark.png) |

| Cleanup decision on the metrics page | User guide (light) |
|---|---|
| ![Cleanup and export section of a rejected cleanup: the original mesh is exported, with the safety-gate reasons and topology table](docs/screenshots/metrics-cleanup-dark.png) | ![In-app user guide in the light theme](docs/screenshots/guide-light.png) |

| Viewer (light) | Mobile |
|---|---|
| ![Viewer in the light theme with a neutral viewport](docs/screenshots/viewer-light.png) | ![Dashboard at phone width](docs/screenshots/mobile-dark.png) |

The upload, pipeline and diagnostics images appear in [Features](#features) and [Mesh diagnostics and cleanup safety](#mesh-diagnostics-and-cleanup-safety).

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

# NeuralCanvas cloud deployment

Architecture: Vercel (frontend and server proxy) → Render (cloud API) → Neon (PostgreSQL) and a
private Backblaze B2 bucket; a manually started GPU worker on the workstation pulls jobs.
Local mode is unchanged and needs none of this.

Never commit or paste into chat: connection strings, application keys, tokens, deploy-hook URLs.
Keep them in a password manager, or in files under `cloud-setup/` (outside the repository) with
mode `600`.

## 0. Before you start

- Push the reviewed commits: `git -C website push origin main`. Render reads `render.yaml` from
  GitHub.
- Generate two tokens **on your machine**, once each, and store them in a password manager:

  ```bash
  python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # owner token
  python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # worker token
  ```

  Their SHA-256 values (needed by Render) — paste each token at the hidden prompt:

  ```bash
  python3 -c "import getpass, hashlib; print(hashlib.sha256(getpass.getpass('token: ').encode()).hexdigest())"
  ```

- Decide the Vercel project name now (for example the repository name). The site will be
  `https://<project-name>.vercel.app`; if Vercel gives a different domain, update the two places
  that use it (Render `TRANSFER_ALLOWED_ORIGIN`, B2 CORS).

## 1. Neon

1. Neon Console → your project → **Branches**: note the PostgreSQL version (must be 16 or newer).
2. **Settings → Compute**: autoscaling minimum and maximum 0.25 CU; scale to zero stays on.
3. **Connect** (dashboard): role `neondb_owner`, database `neondb`, **Connection pooling off** →
   copy the *direct* connection string. This is the owner URL.
4. Optional restore point: **Branches → Create branch** `pre-migrations` from `main`.
5. On your machine (the owner URL stays in your shell only):

   ```bash
   cd website/backend
   read -rs DATABASE_OWNER_URL && export DATABASE_OWNER_URL     # paste the owner URL
   .venv/bin/python -m app.cloud.bootstrap --app-url-file ../../cloud-setup/neon_app_url.txt
   .venv/bin/python -m app.cloud.migrate plan                    # expect: pending 0001, 0002, 0003
   .venv/bin/python -m app.cloud.migrate apply
   .venv/bin/python -m app.cloud.migrate status                  # applied 0001, 0002, 0003
   unset DATABASE_OWNER_URL
   ```

   A database that already has 0001 and 0002 needs 0003 (photo limits and worker-outage recovery)
   **before** code that requires it is deployed: the API refuses to start on an older schema. Run
   **Actions → Database migration** with `plan`, then `apply` (or the same two commands locally).

   `bootstrap` creates `neuralcanvas_migrator` and `neuralcanvas_app`, generates the app role's
   password without printing it, and writes the app's **pooled** connection string to
   `cloud-setup/neon_app_url.txt` (mode 600). That file's content is Render's `DATABASE_URL`.

## 2. Backblaze B2

1. **Buckets** → your private bucket → **Bucket Settings**: Files in Bucket are *Private*;
   Lifecycle Settings: *Keep all versions of the file* (the API deletes versions itself — do not
   add hide/delete rules for `jobs/`).
2. Note the bucket's **Endpoint** (shown on the Buckets page, `s3.<region>.backblazeb2.com`):
   `B2_ENDPOINT = https://s3.<region>.backblazeb2.com`, `B2_REGION = <region>`,
   `B2_BUCKET = <bucket name>`.
3. **CORS Rules** for the bucket: *Share everything in this bucket with this one origin* →
   `https://<project-name>.vercel.app`; apply to the S3-compatible API. (Needed for the viewer
   to load models from version-pinned download links.)
4. **Application Keys → Add a New Application Key**: name `neuralcanvas-render`; access to *this
   bucket only*; *Read and Write*; no file-name prefix; no expiry. Copy `keyID` and
   `applicationKey` now (shown once): these are `B2_KEY_ID` and `B2_APPLICATION_KEY`, used only
   by Render.
5. **Caps & Alerts**: no payment method on this account (approved decision); enable the email
   alerts.
6. Optional live checks before the first job (writes only under `probe/`, cleans up):

   ```bash
   cd website/backend
   read -rs B2_KEY_ID && read -rs B2_APPLICATION_KEY && export B2_KEY_ID B2_APPLICATION_KEY
   B2_ENDPOINT=https://s3.<region>.backblazeb2.com B2_REGION=<region> B2_BUCKET=<bucket> \
     .venv/bin/python -m app.cloud.probe_b2            # add --cap-test to probe cap behaviour
   ```

## 3. Render

1. **New → Blueprint** → connect GitHub → repository `Parth-Dhunde/neural-canvas`, branch `main`.
   Render reads `render.yaml` (free web service `neuralcanvas-api`, auto-deploy off) in
   region `singapore`, next to the Neon project (AWS ap-southeast-1). A Render service cannot
   change region after it is created, so edit `region` in `render.yaml` before this step if your
   Neon project is elsewhere.
2. Enter the prompted values:

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | content of `cloud-setup/neon_app_url.txt` |
   | `B2_ENDPOINT`, `B2_REGION`, `B2_BUCKET` | from B2 step 2 |
   | `B2_KEY_ID`, `B2_APPLICATION_KEY` | from B2 step 4 |
   | `OWNER_TOKEN_SHA256` | SHA-256 of the owner token |
   | `WORKER_TOKEN_SHA256` | SHA-256 of the worker token |
   | `TRANSFER_ALLOWED_ORIGIN` | `https://<project-name>.vercel.app` |

3. No payment method on the Render workspace (it suspends instead of billing bandwidth).
4. After the first deploy: open `https://<service>.onrender.com/health` → `{"status":"ok"}`;
   `https://<service>.onrender.com/api/jobs` → 401. The build log must show Python 3.10
   (`backend/.python-version`).
5. Service → **Settings → Deploy Hook** → copy the URL (a secret) for GitHub.

## 4. Vercel

1. **Add New → Project** → import `Parth-Dhunde/neural-canvas` → **Root Directory** `frontend`,
   project name as decided. Leave the build command as `npm run build`.
2. **Settings → Environment Variables**, environment **Production only** (not Preview):

   | Variable | Value | Notes |
   |---|---|---|
   | `VITE_CLOUD_MODE` | `1` | public |
   | `VITE_TRANSFER_URL` | `https://<service>.onrender.com` | public |
   | `CLOUD_MODE` | `1` | server |
   | `CLOUD_API_URL` | `https://<service>.onrender.com` | server |
   | `OWNER_TOKEN` | the owner token | mark **Sensitive**; never prefix with `VITE_` |

3. **Settings → Deployment Protection → Vercel Authentication**: enable it for production as well
   as previews, so only your Vercel account can open the site.
4. `frontend/vercel.json` disables Git-triggered deployments; production deploys come from the
   GitHub workflow after CI.
5. For GitHub: **Settings → General → Project ID**; your account/team **Settings → General →
   ID**; **Account Settings → Tokens → Create** (scope: this account; set an expiry).

## 5. GitHub

1. Repository **Settings → Environments → New environment** `production`: required reviewer =
   you; deployment branches = `main`. Secrets: `RENDER_DEPLOY_HOOK_URL`, `VERCEL_TOKEN`,
   `VERCEL_ORG_ID`, `VERCEL_PROJECT_ID`.
2. **New environment** `neon-migrations`: required reviewer = you. Secret:
   `NEON_OWNER_DIRECT_URL` (the direct owner URL). Future migrations: **Actions → Database
   migration → Run workflow** → `plan`, then `apply` — always before deploying code that needs
   them.
3. After the first CI run: **Settings → Branches → main** → require the checks *Backend tests* and
   *Frontend lint, typecheck, tests, build*.
4. Push to `main` → **CI** runs → **Deploy** waits for your approval → Render, then Vercel.

## 6. First worker start (workstation)

1. Create `cloud-setup/worker.env` (mode 600, outside Git):

   ```
   CLOUD_API_URL=https://<service>.onrender.com
   WORKER_TOKEN=<the worker token>
   WORKER_ID=workstation-1
   ```

2. Start it (it creates and locks `cloud-worker/jobs/`, refuses any overlap with `jobs/`):

   ```bash
   cd website/backend
   set -a; . ../../cloud-setup/worker.env; set +a
   .venv/bin/python -m app.cloud.worker            # exits after 30 idle minutes; --forever to keep polling
   ```

   It waits while the local backend is running a job, needs 10 GB free disk, and stops with
   Ctrl+C (a job in progress is requeued when its lease expires). For day-to-day use, start it
   with `--forever`; see [GPU worker](../README.md#gpu-worker) in the README for confirming it is
   online and for troubleshooting.

## 7. First end-to-end cloud job

1. Open `https://<project-name>.vercel.app` (sign in to Vercel when asked). The notice explains
   that jobs wait for the workstation.
2. **New job** → upload photos (at least 6, from different directions; 50 MB each and 500 MB per
   job; no fixed photo count — `limits.max_files_per_job` defaults to 2000) → **Start**: the
   job shows *queued*; the worker log shows `Claimed job_…`.
3. Watch stages and logs; when *completed*, open the viewer and download GLB/OBJ/PLY.
4. Record Render's bandwidth meter (Render dashboard → workspace **Billing / Usage**):

   ```bash
   read -rs OWNER_TOKEN && export OWNER_TOKEN CLOUD_API_URL=https://<service>.onrender.com
   cd website/backend && .venv/bin/python -m app.cloud.admin budget record-meter <value, e.g. 0.05GB>
   .venv/bin/python -m app.cloud.admin budget show
   ```

5. Delete the test job; within a few minutes **Settings → Connection** shows cloud storage back
   at its previous level.

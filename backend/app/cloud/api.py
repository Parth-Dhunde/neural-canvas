"""Cloud API routes.

- Owner routes (``/api/...``) mirror the local API so the frontend works unchanged; they need
  the owner token, which only the Vercel server proxy holds.
- ``/api/transfer/upload`` accepts one file per request with a single-use transfer token.
- Worker routes (``/api/worker/v1/...``) need the worker token and, per job, the lease's
  fencing token. The worker token cannot reach any owner route and vice versa.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.cloud import CODE_VERSION, views
from app.cloud.db import CloudError, Database
from app.cloud.storage import ObjectStore
from app.cloud.queue import WORKER_ONLINE_WINDOW_SECONDS, QueueCache, job_queue_view
from app.cloud.tokens import TRANSFER_PREFIX, matches_any, new_transfer_token, token_digest
from app.cloud.transfer import CapacityError, ReceiveFailed, ReceiveRejected, TransferGate, receive_body
from app.cloud.writer import execute_write

BROWSER_URL_TTL = 60
WORKER_URL_TTL = 900
JOB_ID = re.compile(r"^job_\d{6}$")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
UNSUPPORTED = "Not available in cloud mode: cloud jobs run the whole pipeline on the GPU worker."


# ----------------------------------------------------------------------------- dependencies
def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return None


def require_owner(request: Request) -> None:
    token = _bearer(request)
    if not token or token.startswith(TRANSFER_PREFIX) or not matches_any(token, request.app.state.settings.owner_hashes):
        raise HTTPException(401, "Owner authentication required.")


def require_worker(request: Request) -> None:
    token = _bearer(request)
    if not token or token.startswith(TRANSFER_PREFIX) or not matches_any(token, request.app.state.settings.worker_hashes):
        raise HTTPException(401, "Worker authentication required.")
    version = request.headers.get("x-nc-worker-version", "")
    if version.split(".")[0] != CODE_VERSION.split(".")[0]:
        raise HTTPException(426, f"Worker version {version or 'unknown'} is incompatible with API {CODE_VERSION}.")


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_store(request: Request) -> ObjectStore:
    return request.app.state.store


def get_queue(request: Request) -> QueueCache:
    return request.app.state.queue


def _queue_changed(request: Request) -> None:
    """A job entered or left the queue or the GPU: the next queue read is fresh."""
    request.app.state.queue.invalidate()


async def call(db: Database, function: str, *args: Any) -> list[dict]:
    try:
        return await run_in_threadpool(db.call, function, *args)
    except CloudError as exc:
        raise HTTPException(exc.status, exc.message) from exc


async def scalar(db: Database, function: str, *args: Any) -> Any:
    try:
        return await run_in_threadpool(db.scalar, function, *args)
    except CloudError as exc:
        raise HTTPException(exc.status, exc.message) from exc


async def query(db: Database, sql: str, params: tuple | None = None) -> list[dict]:
    return await run_in_threadpool(db.all, sql, params)


def _check_job_id(job_id: str) -> None:
    if not JOB_ID.match(job_id):
        raise HTTPException(404, f"Job not found: {job_id}")


async def _job_row(db: Database, job_id: str) -> dict:
    _check_job_id(job_id)
    rows = await query(db, "SELECT * FROM neuralcanvas.jobs WHERE id = %s AND delete_requested_at IS NULL", (job_id,))
    if not rows:
        raise HTTPException(404, f"Job not found: {job_id}")
    return rows[0]


async def _originals(db: Database, job_ids: list[str]) -> dict[str, list[str]]:
    if not job_ids:
        return {}
    rows = await query(
        db,
        """SELECT job_id, display_name FROM neuralcanvas.objects
            WHERE job_id = ANY(%s) AND kind = 'original' AND state = 'committed'
            ORDER BY display_name""",
        (job_ids,),
    )
    result: dict[str, list[str]] = {job_id: [] for job_id in job_ids}
    for row in rows:
        result[row["job_id"]].append(row["display_name"])
    return result


async def _unfinished(db: Database, job_ids: list[str]) -> dict[str, list[str]]:
    """Original uploads still ``pending``: in flight, or waiting for a retry or for expiry.
    ``submit_job`` refuses to queue a job while any exist (NC034)."""
    if not job_ids:
        return {}
    rows = await query(
        db,
        """SELECT job_id, display_name FROM neuralcanvas.objects
            WHERE job_id = ANY(%s) AND kind = 'original' AND state = 'pending'
            ORDER BY display_name""",
        (job_ids,),
    )
    result: dict[str, list[str]] = {job_id: [] for job_id in job_ids}
    for row in rows:
        result[row["job_id"]].append(row["display_name"])
    return result


async def _redirect_to(db: Database, store: ObjectStore, job_id: str, kind: str, selector: str,
                       filename: str | None = None) -> RedirectResponse:
    rows = await call(db, "download_target", job_id, kind, selector)
    if not rows or not rows[0]["object_key"]:
        raise HTTPException(404, "Not found.")
    target = rows[0]
    url = store.presign_get(target["object_key"], target["version_id"], BROWSER_URL_TTL,
                            filename or target["display_name"], target["content_type"])
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- owner routes
owner = APIRouter(dependencies=[Depends(require_owner)])


class JobCreate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    engine: str


class BulkDelete(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=100)


class UploadFileSpec(BaseModel):
    name: str
    size: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_type: Literal["image/jpeg", "image/png"]


# Files described in one upload request (request-size protection, not a per-job image cap:
# a job's image count is limits.max_files_per_job, and clients send files in small batches).
MAX_FILES_PER_UPLOAD_REQUEST = 100


class UploadRequest(BaseModel):
    files: list[UploadFileSpec] = Field(min_length=1, max_length=MAX_FILES_PER_UPLOAD_REQUEST)


class BytesBody(BaseModel):
    bytes: int = Field(ge=0)


@owner.get("/api/system/engines")
async def engines(db: Database = Depends(get_db)) -> dict:
    rows = await query(db, """SELECT system_view FROM neuralcanvas.worker_status
                               WHERE last_seen > now() - interval '15 minutes' AND system_view IS NOT NULL
                               ORDER BY last_seen DESC LIMIT 1""")
    if rows and isinstance(rows[0]["system_view"], dict) and rows[0]["system_view"].get("engines"):
        return rows[0]["system_view"]["engines"]
    return views.offline_engines()


@owner.get("/api/system/config")
async def pipeline_config(db: Database = Depends(get_db)) -> dict:
    rows = await query(db, """SELECT system_view FROM neuralcanvas.worker_status
                               WHERE system_view IS NOT NULL ORDER BY last_seen DESC LIMIT 1""")
    if rows and isinstance(rows[0]["system_view"], dict) and rows[0]["system_view"].get("config"):
        config = dict(rows[0]["system_view"]["config"])
        config["source"] = "GPU worker configuration (reported when the worker last started)"
        return config
    raise HTTPException(404, "No GPU worker has connected yet, so its pipeline parameters are unknown.")


@owner.get("/api/hardware")
async def hardware() -> None:
    raise HTTPException(404, "Live hardware telemetry is only available in local mode.")


@owner.get("/api/dashboard/summary")
async def dashboard(db: Database = Depends(get_db)) -> dict:
    jobs = await query(db, "SELECT * FROM neuralcanvas.jobs WHERE delete_requested_at IS NULL")
    usage = await query(db, "SELECT accounted_bytes + unexplained_bytes AS bytes FROM neuralcanvas.storage_usage")
    return views.dashboard_summary(jobs, int(usage[0]["bytes"]))


@owner.post("/api/jobs", status_code=201)
async def create_job(body: JobCreate, db: Database = Depends(get_db),
                     idempotency_key: str | None = Header(default=None)) -> dict:
    if body.engine != "Instant-NGP":
        raise HTTPException(422, f"Unsupported engine '{body.engine}'. Supported: Instant-NGP")
    if idempotency_key is not None and not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", idempotency_key):
        raise HTTPException(400, "Invalid Idempotency-Key.")
    row = (await call(db, "create_job", body.name, body.engine, idempotency_key))[0]
    return views.job_response(row, [])


@owner.get("/api/jobs")
async def list_jobs(db: Database = Depends(get_db)) -> dict:
    rows = await query(db, "SELECT * FROM neuralcanvas.jobs WHERE delete_requested_at IS NULL ORDER BY created_at DESC")
    ids = [r["id"] for r in rows]
    originals = await _originals(db, ids)
    unfinished = await _unfinished(db, ids)
    jobs = [views.job_response(r, originals.get(r["id"], []), unfinished.get(r["id"], []), include_metrics=False)
            for r in rows]
    return {"jobs": jobs, "total": len(jobs)}


@owner.get("/api/jobs/{job_id}")
async def get_job(job_id: str, db: Database = Depends(get_db)) -> dict:
    row = await _job_row(db, job_id)
    return views.job_response(row, (await _originals(db, [job_id]))[job_id],
                              (await _unfinished(db, [job_id]))[job_id])


async def _delete(db: Database, job_id: str) -> dict:
    if not JOB_ID.match(job_id):
        return {"job_id": job_id, "status": "refused", "detail": f"Invalid job id: {job_id}"}
    try:
        await run_in_threadpool(db.scalar, "request_delete", job_id)
    except CloudError as exc:
        status = "not_found" if exc.code == "NC020" else "refused"
        return {"job_id": job_id, "status": status, "detail": exc.message}
    return {"job_id": job_id, "status": "deleted", "detail": None}


@owner.delete("/api/jobs/{job_id}", status_code=204)
async def delete_job(job_id: str, request: Request, db: Database = Depends(get_db)) -> Response:
    outcome = await _delete(db, job_id)
    _queue_changed(request)
    if outcome["status"] == "not_found":
        raise HTTPException(404, outcome["detail"])
    if outcome["status"] != "deleted":
        raise HTTPException(409, outcome["detail"])
    return Response(status_code=204)


@owner.post("/api/jobs/bulk-delete")
async def bulk_delete(body: BulkDelete, request: Request, db: Database = Depends(get_db)) -> dict:
    _queue_changed(request)
    seen: list[str] = []
    for job_id in body.job_ids:
        if job_id not in seen:
            seen.append(job_id)
    results = [await _delete(db, job_id) for job_id in seen]
    return {"results": results, "deleted": sum(1 for r in results if r["status"] == "deleted")}


@owner.post("/api/jobs/{job_id}/upload")
async def legacy_upload(job_id: str) -> None:
    raise HTTPException(409, "In cloud mode, files are uploaded through /api/cloud/jobs/{id}/uploads.")


@owner.get("/api/jobs/{job_id}/pipeline")
async def get_pipeline(job_id: str, db: Database = Depends(get_db)) -> dict:
    row = await _job_row(db, job_id)
    committed = (await _originals(db, [job_id]))[job_id]
    return views.pipeline_response(row, bool(committed), committed=len(committed),
                                   unfinished=(await _unfinished(db, [job_id]))[job_id])


@owner.get("/api/jobs/{job_id}/logs")
async def get_logs(job_id: str, db: Database = Depends(get_db), after: int = Query(0, ge=0),
                   limit: int = Query(500, ge=1, le=1000), tail: int | None = Query(None, ge=1, le=1000)) -> dict:
    await _job_row(db, job_id)
    last = (await query(db, "SELECT COALESCE(max(seq), 0) AS last, COALESCE(min(seq), 1) AS first FROM neuralcanvas.job_logs WHERE job_id = %s", (job_id,)))[0]
    reset = after > last["last"]
    start = 0 if reset else after
    if tail is not None:
        start = max(0, last["last"] - tail)
    rows = await query(
        db,
        """SELECT seq, time, level, message, stage_id FROM neuralcanvas.job_logs
            WHERE job_id = %s AND seq > %s ORDER BY seq LIMIT %s""",
        (job_id, start, limit + 1),
    )
    has_more = len(rows) > limit
    rows = rows[:limit]
    entries = [{"seq": r["seq"], "time": r["time"].isoformat(), "level": r["level"], "message": r["message"],
                "stage_id": r["stage_id"]} for r in rows]
    return {
        "job_id": job_id, "entries": entries,
        "next_after": entries[-1]["seq"] if entries else start,
        "last_seq": last["last"], "has_more": has_more,
        "truncated": start + 1 < last["first"], "reset": reset,
    }


@owner.get("/api/jobs/{job_id}/queue")
async def job_queue(job_id: str, db: Database = Depends(get_db), queue: QueueCache = Depends(get_queue)) -> dict:
    """This job's place in the GPU queue (own position and counts only)."""
    row = await _job_row(db, job_id)
    snapshot = await run_in_threadpool(queue.get, db)
    return job_queue_view(snapshot, row)


@owner.post("/api/jobs/{job_id}/pipeline/start")
async def start(job_id: str, request: Request, db: Database = Depends(get_db)) -> dict:
    """Queue a waiting job, or queue a failed or cancelled job again (it resumes on the worker
    from the stages it already completed). The database enforces the minimum photo count."""
    row = await _job_row(db, job_id)
    retry = row["status"] in ("failed", "cancelled")
    if row["status"] in ("waiting", "failed", "cancelled"):
        # Advisory, with the file names; submit_job/retry_job enforce the same rule (NC034).
        unfinished = (await _unfinished(db, [job_id]))[job_id]
        if unfinished:
            raise HTTPException(409, views.unfinished_message(unfinished))
        minimum = (await query(db, "SELECT min_files_per_job FROM neuralcanvas.limits"))[0]["min_files_per_job"]
        committed = len((await _originals(db, [job_id]))[job_id])
        if committed < minimum:
            raise HTTPException(409, views.too_few_photos_message(committed, minimum))
    await call(db, "retry_job" if retry else "submit_job", job_id)
    _queue_changed(request)
    message = "Queued again for the GPU worker." if retry else "Queued for the GPU worker."
    return {"job_id": job_id, "stages_run": [], "logs": [f"[{job_id}] {message}"],
            "stopped_reason": "queued"}


@owner.post("/api/jobs/{job_id}/pipeline/cancel")
async def cancel(job_id: str, request: Request, db: Database = Depends(get_db)) -> dict:
    await _job_row(db, job_id)
    await call(db, "cancel_job", job_id)
    _queue_changed(request)
    row = await _job_row(db, job_id)
    return views.pipeline_response(row, True)


@owner.post("/api/jobs/{job_id}/pipeline/stages/{stage_id}/run")
@owner.post("/api/jobs/{job_id}/pipeline/stages/{stage_id}/reset")
async def stage_unsupported(job_id: str, stage_id: int) -> None:
    raise HTTPException(409, UNSUPPORTED)


@owner.post("/api/jobs/{job_id}/pipeline/pause")
@owner.post("/api/jobs/{job_id}/pipeline/resume")
@owner.post("/api/jobs/{job_id}/pipeline/recover")
@owner.post("/api/jobs/{job_id}/background-removal")
async def control_unsupported(job_id: str) -> None:
    raise HTTPException(409, UNSUPPORTED)


@owner.get("/api/jobs/{job_id}/images/{source}/{filename}")
async def image(job_id: str, source: str, filename: str, db: Database = Depends(get_db),
                store: ObjectStore = Depends(get_store)) -> RedirectResponse:
    await _job_row(db, job_id)
    if source != "original":
        raise HTTPException(404, "Masked images are not stored in cloud mode.")
    return await _redirect_to(db, store, job_id, "original", filename)


@owner.get("/api/jobs/{job_id}/preview/{filename}")
async def preview(job_id: str, filename: str, db: Database = Depends(get_db),
                  store: ObjectStore = Depends(get_store)) -> RedirectResponse:
    await _job_row(db, job_id)
    stem = filename.removesuffix("_preview.jpg")
    names = (await _originals(db, [job_id]))[job_id]
    match = next((n for n in names if n.rsplit(".", 1)[0] == stem), None)
    if match is None:
        raise HTTPException(404, "Preview not found.")
    return await _redirect_to(db, store, job_id, "original", match)


@owner.get("/api/jobs/{job_id}/mesh")
async def mesh(job_id: str, db: Database = Depends(get_db), store: ObjectStore = Depends(get_store)) -> RedirectResponse:
    row = await _job_row(db, job_id)
    role = views.preferred_glb(row)
    if role is None:
        raise HTTPException(404, "No mesh exists for this job.")
    return await _redirect_to(db, store, job_id, "output", role, "mesh.glb")


@owner.get("/api/jobs/{job_id}/exports")
async def exports(job_id: str, db: Database = Depends(get_db)) -> dict:
    row = await _job_row(db, job_id)
    rows = await query(db, """SELECT role FROM neuralcanvas.objects
                                WHERE job_id = %s AND kind = 'output' AND state = 'committed'""", (job_id,))
    return views.exports_response(row, {r["role"] for r in rows})


@owner.get("/api/jobs/{job_id}/exports/{variant}/{fmt}")
async def export_file(job_id: str, variant: Literal["cleaned", "original"], fmt: Literal["glb", "obj", "ply"],
                      db: Database = Depends(get_db), store: ObjectStore = Depends(get_store)) -> RedirectResponse:
    await _job_row(db, job_id)
    return await _redirect_to(db, store, job_id, "output", f"export:{variant}:{fmt}", f"{job_id}_{variant}.{fmt}")


# --- cloud-only owner routes
@owner.get("/api/cloud/capabilities")
async def capabilities(db: Database = Depends(get_db)) -> dict:
    limits = (await query(db, "SELECT * FROM neuralcanvas.limits"))[0]
    return {
        "cloud": True, "version": CODE_VERSION,
        "limits": {
            "min_files_per_job": limits["min_files_per_job"],
            "max_files_per_job": limits["max_files_per_job"],
            "max_files_per_request": MAX_FILES_PER_UPLOAD_REQUEST,
            "max_file_bytes": limits["max_original_bytes"],
            "max_job_bytes": limits["job_original_cap_bytes"],
            "max_concurrent_uploads": 2,
        },
        "unsupported": ["pause", "resume", "stage_run", "stage_reset", "hardware", "masked_images"],
    }


@owner.post("/api/cloud/jobs/{job_id}/uploads")
async def request_uploads(job_id: str, body: UploadRequest, db: Database = Depends(get_db)) -> dict:
    await _job_row(db, job_id)
    results = []
    for spec in body.files:
        if not NAME.match(spec.name) or not spec.name.lower().endswith((".jpg", ".jpeg", ".png")):
            results.append({"name": spec.name, "status": "error", "detail": "Unsupported file name or type."})
            continue
        raw, digest = new_transfer_token()
        try:
            row = (await run_in_threadpool(db.call, "request_upload", job_id, spec.name, spec.content_type,
                                           spec.size, spec.sha256, digest))[0]
        except CloudError as exc:
            status = "done" if exc.code == "NC021" else "error"
            results.append({"name": spec.name, "status": status, "code": exc.code, "detail": exc.message})
            if exc.code in ("NC004", "NC011", "NC012", "NC025"):
                break  # the rest would fail the same way
            continue
        results.append({"name": spec.name, "status": "ready", "object_id": row["object_id"], "token": raw,
                        "expires_at": row["expires_at"].isoformat()})
    return {"job_id": job_id, "uploads": results}


@owner.get("/api/cloud/jobs/{job_id}/uploads")
async def upload_states(job_id: str, db: Database = Depends(get_db)) -> dict:
    await _job_row(db, job_id)
    rows = await query(db, """SELECT display_name, state, declared_size FROM neuralcanvas.objects
                               WHERE job_id = %s AND kind = 'original' AND state <> 'released'
                               ORDER BY display_name""", (job_id,))
    return {"job_id": job_id, "files": [{"name": r["display_name"], "state": r["state"], "size": r["declared_size"]} for r in rows]}


@owner.get("/api/cloud/usage")
async def usage(db: Database = Depends(get_db)) -> dict:
    storage = (await query(db, """SELECT u.accounted_bytes, u.unexplained_bytes, u.observed_bytes, u.scanned_at,
                                         l.storage_budget_bytes FROM neuralcanvas.storage_usage u, neuralcanvas.limits l"""))[0]
    budget = (await call(db, "budget_status"))[0]
    egress = await query(db, "SELECT COALESCE(sum(bytes), 0) AS bytes FROM neuralcanvas.egress_issued WHERE day > (now() AT TIME ZONE 'UTC')::date - 30")
    return {
        "storage": {
            "logical_bytes": storage["accounted_bytes"] + storage["unexplained_bytes"],
            "unexplained_bytes": storage["unexplained_bytes"],
            "observed_bytes": storage["observed_bytes"],
            "budget_bytes": storage["storage_budget_bytes"],
            "scanned_at": storage["scanned_at"].isoformat() if storage["scanned_at"] else None,
        },
        "bandwidth": _budget_json(budget),
        "download_estimate_30d_bytes": int(egress[0]["bytes"]),
    }


def _budget_json(row: dict) -> dict:
    from datetime import datetime, timedelta, timezone

    out = {k: (v.isoformat() if hasattr(v, "isoformat") else (float(v) if k == "overhead" else v)) for k, v in row.items()}
    read_at = row["meter_read_at"]
    out["meter_stale"] = read_at is None or datetime.now(timezone.utc) - read_at > timedelta(days=7)
    return out


HARDWARE_FIELDS = ("status", "gpu", "driver", "cuda", "memory", "temperature")
WORKER_STATES = ("ok", "waiting", "error")


def _hardware(view: object) -> dict | None:
    """The worker's reported hardware: known fields only, short strings, "N/A" as missing."""
    if not isinstance(view, dict):
        return None
    out = {}
    for key in HARDWARE_FIELDS:
        value = view.get(key)
        out[key] = value[:120] if isinstance(value, str) and value.strip() and value.strip() != "N/A" else None
    return out if any(out.values()) else None


@owner.get("/api/cloud/worker")
async def worker_state(db: Database = Depends(get_db)) -> dict:
    """The GPU workstation as seen by the API: online (recent contact), offline (stale), or error
    (online and reporting a problem that stops it taking work). Hardware is reported only while
    the worker is online; no worker identifiers are returned."""
    rows = await query(db, f"""SELECT last_seen,
                                      last_seen > now() - interval '{WORKER_ONLINE_WINDOW_SECONDS} seconds' AS online,
                                      system_view->'hardware' AS hardware, system_view->'worker_state' AS reported
                                 FROM neuralcanvas.worker_status ORDER BY last_seen DESC LIMIT 1""")
    running = await query(db, "SELECT count(*) AS n FROM neuralcanvas.jobs WHERE status = 'running'")
    queued = await query(db, "SELECT count(*) AS n FROM neuralcanvas.jobs WHERE status = 'queued' AND delete_requested_at IS NULL")
    latest = rows[0] if rows else {}
    online = bool(latest.get("online"))
    reported = latest.get("reported") if isinstance(latest.get("reported"), dict) else {}
    status = reported.get("status") if reported.get("status") in WORKER_STATES else "ok"
    message = reported.get("message") if isinstance(reported.get("message"), str) else None
    last_seen = latest.get("last_seen")
    return {
        "online": online,
        "state": ("error" if status == "error" else "waiting" if status == "waiting" else "online") if online else "offline",
        "message": message[:200] if online and message else None,
        "last_seen": last_seen.isoformat() if last_seen else None,
        "stale_after_seconds": WORKER_ONLINE_WINDOW_SECONDS,
        "hardware": _hardware(latest.get("hardware")) if online else None,
        "running_jobs": int(running[0]["n"]),
        "queued_jobs": int(queued[0]["n"]),
    }


@owner.get("/api/cloud/budget")
async def budget(db: Database = Depends(get_db)) -> dict:
    return _budget_json((await call(db, "budget_status"))[0])


@owner.post("/api/cloud/budget/meter")
async def record_meter(body: BytesBody, db: Database = Depends(get_db)) -> dict:
    await call(db, "record_meter", body.bytes)
    return _budget_json((await call(db, "budget_status"))[0])


@owner.post("/api/cloud/budget/limit")
async def set_limit(body: BytesBody, db: Database = Depends(get_db)) -> dict:
    await call(db, "set_bandwidth_limit", body.bytes)
    return _budget_json((await call(db, "budget_status"))[0])


# ----------------------------------------------------------------------------- transfer route
transfer = APIRouter()


@transfer.post("/api/transfer/upload")
async def transfer_upload(request: Request, x_nc_lease: str | None = Header(default=None)) -> JSONResponse:
    token = _bearer(request)
    if not token or not token.startswith(TRANSFER_PREFIX):
        return JSONResponse({"detail": "A transfer token is required."}, status_code=401)
    length_header = request.headers.get("content-length")
    if not length_header or not length_header.isdigit() or "chunked" in request.headers.get("transfer-encoding", ""):
        return JSONResponse({"detail": "Content-Length is required (no chunked uploads)."}, status_code=411)
    length = int(length_header)
    lease: uuid.UUID | None = None
    if x_nc_lease is not None:
        try:
            lease = uuid.UUID(x_nc_lease)
        except ValueError:
            return JSONResponse({"detail": "Invalid lease token."}, status_code=401)
    gate: TransferGate = request.app.state.gate
    db: Database = request.app.state.db
    store: ObjectStore = request.app.state.store
    try:
        receive_id = gate.acquire(length)  # before the token is used
    except CapacityError as exc:
        return JSONResponse({"detail": exc.message}, status_code=exc.status,
                            headers={"Retry-After": str(exc.retry_after)})
    digest = token_digest(token)
    try:
        try:
            info = (await run_in_threadpool(db.call, "consume_token", digest, "worker" if lease else "owner", lease))[0]
        except CloudError as exc:
            return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=exc.status)
        if length != info["declared_size"]:
            await run_in_threadpool(db.call, "reject_upload", digest, "Content-Length differs from the declared size")
            return JSONResponse({"detail": "Content-Length differs from the declared size."}, status_code=422)
        path = gate.path_for(receive_id)
        try:
            await receive_body(request.stream(), path, info["declared_size"], info["declared_sha256"], info["content_type"])
        except ReceiveFailed as exc:
            await run_in_threadpool(db.call, "receive_failed", digest)
            return JSONResponse({"detail": exc.message, "retry": True}, status_code=exc.status)
        except ReceiveRejected as exc:
            await run_in_threadpool(db.call, "reject_upload", digest, str(exc))
            return JSONResponse({"detail": str(exc)}, status_code=422)
        try:
            result = await run_in_threadpool(
                execute_write, db, store, digest, path, size=info["declared_size"],
                content_type=info["content_type"], sha256=info["declared_sha256"], object_id=info["object_id"])
        except CloudError as exc:
            return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=exc.status)
        if result.outcome in ("committed", "superseded"):
            return JSONResponse({"status": "committed", "object_id": result.object_id}, status_code=201)
        if result.outcome == "pending":
            return JSONResponse({"status": "pending", "object_id": result.object_id,
                                 "detail": "Saved status is being confirmed. Check again shortly."}, status_code=202)
        if result.detail == "storage_cap":
            return JSONResponse({"detail": "Cloud storage provider limit reached."}, status_code=507)
        return JSONResponse({"detail": "The storage provider refused the file."}, status_code=502)
    finally:
        gate.release(receive_id)


# ----------------------------------------------------------------------------- worker routes
worker = APIRouter(prefix="/api/worker/v1", dependencies=[Depends(require_worker)])


class Hello(BaseModel):
    worker_id: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    version: str = Field(max_length=32)
    system_view: dict | None = None


class Claim(BaseModel):
    worker_id: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")


class LeaseBody(BaseModel):
    lease_token: uuid.UUID


class Heartbeat(LeaseBody):
    job_view: dict | None = None
    pipeline_view: dict | None = None


class Logs(LeaseBody):
    entries: list[dict] = Field(max_length=1000)


class OutputRequest(LeaseBody):
    role: str = Field(pattern=r"^[a-z0-9:_.-]{1,64}$")
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    content_type: Literal["model/gltf-binary", "model/obj", "application/octet-stream", "application/json", "text/plain", "image/jpeg", "image/png"]
    size: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Finish(LeaseBody):
    outcome: Literal["completed", "failed", "cancelled"]
    error: str | None = Field(default=None, max_length=2000)
    job_view: dict | None = None
    pipeline_view: dict | None = None
    exports_view: dict | None = None


def _jsonb(value: dict | list | None) -> str | None:
    return None if value is None else json.dumps(value)


async def _inputs(db: Database, store: ObjectStore, job_id: str, lease: uuid.UUID) -> list[dict]:
    rows = await call(db, "job_inputs", job_id, lease)
    return [{"object_id": r["object_id"], "name": r["display_name"], "size": r["declared_size"],
             "sha256": r["declared_sha256"],
             "url": store.presign_get(r["object_key"], r["version_id"], WORKER_URL_TTL, r["display_name"],
                                      "application/octet-stream")} for r in rows]


@worker.post("/hello")
async def hello(body: Hello, db: Database = Depends(get_db)) -> dict:
    await call(db, "worker_seen", body.worker_id, body.version, _jsonb(body.system_view))
    return {"api_version": CODE_VERSION}


@worker.post("/claim")
async def claim(body: Claim, request: Request, db: Database = Depends(get_db),
                store: ObjectStore = Depends(get_store)) -> Response:
    await call(db, "worker_seen", body.worker_id, CODE_VERSION, None)
    lease = uuid.uuid4()
    rows = await call(db, "claim_job", body.worker_id, lease)
    if not rows:
        return Response(status_code=204)
    _queue_changed(request)
    job = rows[0]
    return JSONResponse({
        "job_id": job["job_id"], "name": job["name"], "attempt": job["attempt"], "lease_token": str(lease),
        "lease_expires_at": job["lease_expires_at"].isoformat(),
        "inputs": await _inputs(db, store, job["job_id"], lease),
    })


@worker.post("/jobs/{job_id}/heartbeat")
async def heartbeat(job_id: str, body: Heartbeat, db: Database = Depends(get_db)) -> dict:
    _check_job_id(job_id)
    row = (await call(db, "heartbeat", job_id, body.lease_token, _jsonb(body.job_view), _jsonb(body.pipeline_view)))[0]
    return {"cancel_requested": row["cancel_requested"], "lease_expires_at": row["lease_expires_at"].isoformat()}


@worker.post("/jobs/{job_id}/inputs")
async def inputs(job_id: str, body: LeaseBody, db: Database = Depends(get_db), store: ObjectStore = Depends(get_store)) -> dict:
    _check_job_id(job_id)
    return {"inputs": await _inputs(db, store, job_id, body.lease_token)}


@worker.post("/jobs/{job_id}/logs")
async def logs(job_id: str, body: Logs, db: Database = Depends(get_db)) -> dict:
    _check_job_id(job_id)
    count = await scalar(db, "append_logs", job_id, body.lease_token, json.dumps(body.entries))
    return {"appended": count}


@worker.post("/jobs/{job_id}/outputs")
async def outputs(job_id: str, body: OutputRequest, db: Database = Depends(get_db)) -> dict:
    _check_job_id(job_id)
    raw, digest = new_transfer_token()
    try:
        row = (await run_in_threadpool(db.call, "request_output_upload", job_id, body.lease_token, body.role,
                                       body.name, body.content_type, body.size, body.sha256, digest))[0]
    except CloudError as exc:
        if exc.code == "NC021":
            return {"status": "done"}
        raise HTTPException(exc.status, exc.message) from exc
    return {"status": "ready", "object_id": row["object_id"], "token": raw, "expires_at": row["expires_at"].isoformat()}


@worker.post("/jobs/{job_id}/finish")
async def finish(job_id: str, body: Finish, request: Request, db: Database = Depends(get_db)) -> dict:
    _check_job_id(job_id)
    outcome = await scalar(db, "finish_job", job_id, body.lease_token, body.outcome, body.error,
                           _jsonb(body.job_view), _jsonb(body.pipeline_view), _jsonb(body.exports_view))
    _queue_changed(request)
    return {"status": outcome}


async def sleep_forever() -> None:  # pragma: no cover - used by tests to keep loops idle
    while True:
        await asyncio.sleep(3600)

"""The pull-based GPU worker loop.

    python -m app.cloud.worker            # run until 30 idle minutes pass
    python -m app.cloud.worker --forever  # keep polling

Environment (workstation only, never committed): CLOUD_API_URL, WORKER_TOKEN, WORKER_ID.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

import httpx

from app.cloud import CODE_VERSION
from app.cloud.worker.isolation import job_marker_matches, write_job_marker

logger = logging.getLogger("neuralcanvas.worker")

HEARTBEAT_SECONDS = 30
LOG_SHIP_SECONDS = 5
POLL_SECONDS = 30
IDLE_EXIT_SECONDS = 30 * 60
BUDGET_BACKOFF_SECONDS = 300
MIN_FREE_DISK_BYTES = 10 * 1024**3
FAILED_RETENTION = timedelta(days=7)
FAILED_RETENTION_BYTES = 20 * 1024**3
LEASE_FILE = ".cloud-lease.json"
EXPORT_TYPES = {"glb": "model/gltf-binary", "obj": "model/obj", "ply": "application/octet-stream"}


class Bridge(Protocol):
    root: Path

    def create_job_folder(self, job_id: str, name: str) -> Path: ...
    async def ingest(self, job_id: str, files: list[Path]) -> dict: ...
    async def run_pipeline(self, job_id: str) -> dict: ...
    async def cancel(self, job_id: str) -> None: ...
    async def job_view(self, job_id: str) -> dict: ...
    async def pipeline_view(self, job_id: str) -> dict: ...
    async def exports_view(self, job_id: str) -> dict: ...
    async def logs(self, job_id: str, after: int) -> dict: ...
    async def system_view(self) -> dict: ...
    async def download_export(self, job_id: str, variant: str, fmt: str, destination: Path) -> None: ...
    async def delete_job_folder(self, job_id: str) -> None: ...


MAX_LOG_BATCH_BYTES = 200_000  # well under the API's 1 MiB request limit


def log_batches(entries: list[dict]) -> list[list[dict]]:
    """Split log entries into requests of at most ~200 KB of JSON each."""
    batches: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    for entry in entries:
        entry_size = len(json.dumps(entry)) + 1
        if current and size + entry_size > MAX_LOG_BATCH_BYTES:
            batches.append(current)
            current, size = [], 0
        current.append(entry)
        size += entry_size
    if current:
        batches.append(current)
    return batches


class LeaseLost(Exception):
    pass


class BudgetBlocked(Exception):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class CloudAPI:
    """HTTP client for the worker routes. The worker token never leaves this process."""

    base_url: str
    token: str
    worker_id: str
    client: httpx.AsyncClient | None = None
    download_client: httpx.AsyncClient | None = None

    def __post_init__(self) -> None:
        headers = {"Authorization": f"Bearer {self.token}", "X-NC-Worker-Version": CODE_VERSION}
        self.client = self.client or httpx.AsyncClient(base_url=self.base_url, headers=headers,
                                                       timeout=httpx.Timeout(30.0, read=120.0))
        self.download_client = self.download_client or httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0))

    async def _post(self, path: str, payload: dict) -> httpx.Response:
        response = await self.client.post(path, json=payload)
        if response.status_code == 409 and "lease" in response.text:
            raise LeaseLost(response.json().get("detail"))
        if response.status_code in (429, 503, 507):
            raise BudgetBlocked(response.json().get("detail", response.text))
        if response.status_code >= 400:
            raise RuntimeError(f"{path}: {response.status_code} {response.text[:300]}")
        return response

    async def hello(self, system_view: dict | None) -> None:
        await self._post("/api/worker/v1/hello", {"worker_id": self.worker_id, "version": CODE_VERSION,
                                                  "system_view": system_view})

    async def claim(self) -> dict | None:
        response = await self._post("/api/worker/v1/claim", {"worker_id": self.worker_id})
        return None if response.status_code == 204 else response.json()

    async def heartbeat(self, job_id: str, lease: str, job_view=None, pipeline_view=None) -> dict:
        return (await self._post(f"/api/worker/v1/jobs/{job_id}/heartbeat", {
            "lease_token": lease, "job_view": job_view, "pipeline_view": pipeline_view})).json()

    async def inputs(self, job_id: str, lease: str) -> list[dict]:
        return (await self._post(f"/api/worker/v1/jobs/{job_id}/inputs", {"lease_token": lease})).json()["inputs"]

    async def logs(self, job_id: str, lease: str, entries: list[dict]) -> None:
        if entries:
            await self._post(f"/api/worker/v1/jobs/{job_id}/logs", {"lease_token": lease, "entries": entries})

    async def output_token(self, job_id: str, lease: str, role: str, path: Path, content_type: str) -> dict:
        return (await self._post(f"/api/worker/v1/jobs/{job_id}/outputs", {
            "lease_token": lease, "role": role, "name": path.name, "content_type": content_type,
            "size": path.stat().st_size, "sha256": sha256_file(path)})).json()

    async def transfer(self, token: str, lease: str, path: Path) -> httpx.Response:
        size = path.stat().st_size

        async def body():
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    yield chunk

        return await self.client.post(
            "/api/transfer/upload", content=body(),
            headers={"Authorization": f"Bearer {token}", "X-NC-Lease": lease, "Content-Length": str(size)},
            timeout=httpx.Timeout(30.0, read=900.0),
        )

    async def finish(self, job_id: str, lease: str, outcome: str, error: str | None, job_view, pipeline_view,
                     exports_view) -> None:
        await self._post(f"/api/worker/v1/jobs/{job_id}/finish", {
            "lease_token": lease, "outcome": outcome, "error": error, "job_view": job_view,
            "pipeline_view": pipeline_view, "exports_view": exports_view})

    async def download(self, url: str, destination: Path, size: int, sha256: str) -> None:
        digest = hashlib.sha256()
        received = 0
        async with self.download_client.stream("GET", url) as response:
            if response.status_code != 200:
                raise RuntimeError(f"input download failed: {response.status_code}")
            with destination.open("wb") as handle:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    received += len(chunk)
                    if received > size:
                        raise RuntimeError(f"{destination.name}: larger than declared")
                    digest.update(chunk)
                    handle.write(chunk)
        if received != size or digest.hexdigest() != sha256:
            destination.unlink(missing_ok=True)
            raise RuntimeError(f"{destination.name}: integrity check failed (size or SHA-256)")

    async def close(self) -> None:
        await self.client.aclose()
        await self.download_client.aclose()


@dataclass
class Job:
    job_id: str
    name: str
    attempt: int
    lease: str
    inputs: list[dict]
    cancel_requested: bool = False
    lease_lost: bool = False
    log_cursor: int = 0
    stopped: asyncio.Event = field(default_factory=asyncio.Event)


class CloudWorker:
    def __init__(self, api: CloudAPI, bridge: Bridge, *, local_backend_url: str | None = "http://127.0.0.1:8000",
                 heartbeat_seconds: float = HEARTBEAT_SECONDS, log_ship_seconds: float = LOG_SHIP_SECONDS,
                 min_free_bytes: int = MIN_FREE_DISK_BYTES) -> None:
        self.api = api
        self.bridge = bridge
        self.root = bridge.root
        self.local_backend_url = local_backend_url
        self.heartbeat_seconds = heartbeat_seconds
        self.log_ship_seconds = log_ship_seconds
        self.min_free_bytes = min_free_bytes

    # ------------------------------------------------------------------ main loop
    async def run(self, *, forever: bool = False, once: bool = False) -> None:
        await self.api.hello(await self.bridge.system_view())
        self.apply_retention()
        idle_since = time.monotonic()
        while True:
            try:
                handled = await self.poll_once()
            except BudgetBlocked as exc:
                logger.warning("Cloud budget blocks new work: %s (retrying in 5 minutes)", exc)
                await asyncio.sleep(BUDGET_BACKOFF_SECONDS)
                continue
            if handled:
                idle_since = time.monotonic()
                if once:
                    return
            elif once:
                return
            elif not forever and time.monotonic() - idle_since > IDLE_EXIT_SECONDS:
                logger.info("No queued jobs for 30 minutes; exiting.")
                return
            else:
                await asyncio.sleep(POLL_SECONDS)

    async def poll_once(self) -> bool:
        if shutil.disk_usage(self.root).free < self.min_free_bytes:
            logger.warning("Less than 10 GB free on the worker disk; not claiming jobs.")
            return False
        await self.wait_for_local_gpu()
        claim = await self.api.claim()
        if claim is None:
            return False
        job = Job(claim["job_id"], claim["name"], claim["attempt"], claim["lease_token"], claim["inputs"])
        logger.info("Claimed %s (attempt %s)", job.job_id, job.attempt)
        await self.process(job)
        self.apply_retention()
        return True

    async def wait_for_local_gpu(self) -> None:
        """Best effort: do not start while the local backend reports a running job."""
        if not self.local_backend_url:
            return
        for _ in range(120):
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    response = await client.get(f"{self.local_backend_url}/api/jobs")
                busy = response.status_code == 200 and any(
                    j.get("status") == "running" for j in response.json().get("jobs", []))
            except (httpx.HTTPError, ValueError):
                return  # local backend not running: the GPU is free as far as we can tell
            if not busy:
                return
            logger.info("A local job is using the GPU; waiting before claiming cloud work.")
            await asyncio.sleep(30)

    # ------------------------------------------------------------------ one job
    async def process(self, job: Job) -> None:
        job_dir = self.root / job.job_id
        if job_dir.exists():
            if not job_marker_matches(job_dir, job.job_id):
                raise RuntimeError(f"{job_dir} exists without its cloud marker; refusing to touch it")
            await self.bridge.delete_job_folder(job.job_id)  # a fresh folder for every attempt
        self.bridge.create_job_folder(job.job_id, job.name)
        write_job_marker(job_dir, job.job_id)
        (job_dir / LEASE_FILE).write_text(json.dumps({"lease_token": job.lease, "attempt": job.attempt}))
        tasks = [asyncio.create_task(self._heartbeat_loop(job)), asyncio.create_task(self._log_loop(job))]
        outcome, error = "failed", None
        try:
            await self._download_inputs(job, job_dir)
            await self.bridge.ingest(job.job_id, sorted((job_dir / ".cloud-inputs").iterdir()))
            result = await self.bridge.run_pipeline(job.job_id)
            pipeline = await self.bridge.pipeline_view(job.job_id)
            failed = [s for s in pipeline["stages"] if s["status"] == "failed"]
            if result.get("stopped_reason") == "stage_failed" and failed and failed[0]["id"] == 3 \
                    and not job.cancel_requested and not job.lease_lost:
                logger.info("Camera estimation failed on the first try; retrying it once.")
                result = await self.bridge.run_pipeline(job.job_id)
            if job.lease_lost:
                return
            if job.cancel_requested:
                outcome, error = "cancelled", "Cancelled by the owner."
            elif result.get("stopped_reason") == "completed":
                await self._upload_outputs(job, job_dir)
                outcome = "completed"
            else:
                pipeline = await self.bridge.pipeline_view(job.job_id)
                error = (pipeline.get("execution") or {}).get("last_error") or f"Pipeline stopped: {result.get('stopped_reason')}"
        except LeaseLost:
            job.lease_lost = True
            logger.warning("Lease for %s was lost; stopping without reporting.", job.job_id)
            return
        except Exception as exc:  # report the failure; the folder is kept for diagnostics
            logger.exception("Job %s failed", job.job_id)
            error = f"Worker error: {exc}"[:2000]
        finally:
            job.stopped.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await self._ship_logs(job)
        except Exception:  # never let the last log lines block reporting the outcome
            logger.exception("final log shipping failed")
        await self.api.finish(job.job_id, job.lease, outcome, error, await self.bridge.job_view(job.job_id),
                              await self.bridge.pipeline_view(job.job_id),
                              await self.bridge.exports_view(job.job_id) if outcome == "completed" else None)
        (job_dir / LEASE_FILE).unlink(missing_ok=True)
        if outcome == "completed":
            await self.bridge.delete_job_folder(job.job_id)
        else:
            (job_dir / ".cloud-finished").write_text(datetime.now(timezone.utc).isoformat())
        logger.info("Finished %s: %s", job.job_id, outcome)

    async def _download_inputs(self, job: Job, job_dir: Path) -> None:
        target = job_dir / ".cloud-inputs"
        target.mkdir()
        inputs = job.inputs
        for index, item in enumerate(inputs):
            try:
                await self.api.download(item["url"], target / item["name"], item["size"], item["sha256"])
            except RuntimeError:
                # The presigned URL may have expired on a slow link: refresh once and retry.
                inputs = await self.api.inputs(job.job_id, job.lease)
                fresh = next(i for i in inputs if i["object_id"] == item["object_id"])
                await self.api.download(fresh["url"], target / fresh["name"], fresh["size"], fresh["sha256"])

    async def _upload_outputs(self, job: Job, job_dir: Path) -> None:
        manifest = await self.bridge.exports_view(job.job_id)
        out_dir = job_dir / ".cloud-outputs"
        out_dir.mkdir(exist_ok=True)
        for variant, info in (manifest.get("variants") or {}).items():
            for fmt, entry in (info.get("formats") or {}).items():
                if not entry.get("available") or fmt not in EXPORT_TYPES:
                    continue
                path = out_dir / f"{variant}_mesh.{fmt}"
                await self.bridge.download_export(job.job_id, variant, fmt, path)
                await self._upload_one(job, f"export:{variant}:{fmt}", path, EXPORT_TYPES[fmt])

    async def _upload_one(self, job: Job, role: str, path: Path, content_type: str) -> None:
        for attempt in range(30):
            grant = await self.api.output_token(job.job_id, job.lease, role, path, content_type)
            if grant["status"] == "done":
                return
            response = await self.api.transfer(grant["token"], job.lease, path)
            if response.status_code == 201:
                return
            if response.status_code == 503:
                await asyncio.sleep(int(response.headers.get("retry-after", "5")))
                continue
            if response.status_code == 202:
                await asyncio.sleep(60)  # outcome being confirmed by the server
                continue
            if response.status_code == 409 and "previous attempt" in response.text:
                await asyncio.sleep(60)
                continue
            raise RuntimeError(f"output upload {role} failed: {response.status_code} {response.text[:200]}")
        raise RuntimeError(f"output upload {role} did not finish")

    async def _heartbeat_loop(self, job: Job) -> None:
        while not job.stopped.is_set():
            try:
                reply = await self.api.heartbeat(job.job_id, job.lease, await self.bridge.job_view(job.job_id),
                                                 await self.bridge.pipeline_view(job.job_id))
                if reply["cancel_requested"] and not job.cancel_requested:
                    job.cancel_requested = True
                    logger.info("Cancel requested for %s", job.job_id)
                    await self.bridge.cancel(job.job_id)
            except LeaseLost:
                job.lease_lost = True
                await self.bridge.cancel(job.job_id)  # fencing: stop work we no longer own
                return
            except Exception:
                logger.exception("heartbeat failed (will retry)")
            try:
                await asyncio.wait_for(job.stopped.wait(), self.heartbeat_seconds)
            except asyncio.TimeoutError:
                pass

    async def _log_loop(self, job: Job) -> None:
        while not job.stopped.is_set():
            try:
                await self._ship_logs(job)
            except LeaseLost:
                return
            except Exception:
                logger.exception("log shipping failed (will retry)")
            try:
                await asyncio.wait_for(job.stopped.wait(), self.log_ship_seconds)
            except asyncio.TimeoutError:
                pass

    async def _ship_logs(self, job: Job) -> None:
        if job.lease_lost:
            return
        while True:
            page = await self.bridge.logs(job.job_id, job.log_cursor)
            entries = [{"time": e["time"], "level": e["level"], "message": e["message"][:2000],
                        "stage_id": e["stage_id"]} for e in page["entries"]]
            for batch in log_batches(entries):
                try:
                    await self.api.logs(job.job_id, job.lease, batch)
                except LeaseLost:
                    job.lease_lost = True
                    raise
            job.log_cursor = page["next_after"]
            if not page.get("has_more"):
                return

    # ------------------------------------------------------------------ retention
    def apply_retention(self) -> list[str]:
        """Failed or cancelled job folders: kept 7 days, at most 20 GB in total, oldest first."""
        removed: list[str] = []
        kept: list[tuple[datetime, Path, int]] = []
        now = datetime.now(timezone.utc)
        for job_dir in sorted(self.root.iterdir()):
            finished = job_dir / ".cloud-finished"
            if job_dir.is_symlink() or not job_dir.is_dir() or not finished.is_file():
                continue
            if not job_marker_matches(job_dir, job_dir.name) or (job_dir / LEASE_FILE).exists():
                continue
            try:
                when = datetime.fromisoformat(finished.read_text().strip())
            except ValueError:
                continue
            size = sum(p.stat().st_size for p in job_dir.rglob("*") if p.is_file() and not p.is_symlink())
            kept.append((when, job_dir, size))
        kept.sort()
        total = sum(size for _, _, size in kept)
        for when, job_dir, size in kept:
            if now - when > FAILED_RETENTION or total > FAILED_RETENTION_BYTES:
                self._remove_folder(job_dir)
                total -= size
                removed.append(job_dir.name)
        return removed

    def _remove_folder(self, job_dir: Path) -> None:
        # Synchronous, guarded removal for retention (no pipeline lock is held for finished jobs).
        from app.jobs.deletion import move_to_trash, purge_deletion_leftovers, remove_trash, resolve_job_directory

        resolved = resolve_job_directory(self.root, job_dir.name)
        if resolved is None or resolved.parent != self.root.resolve() or not job_marker_matches(resolved, job_dir.name):
            raise RuntimeError(f"refusing to remove {job_dir}")
        trash = move_to_trash(self.root, resolved, job_dir.name)
        remove_trash(self.root, trash)
        purge_deletion_leftovers(self.root)

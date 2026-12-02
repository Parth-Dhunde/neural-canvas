"""The pull-based GPU worker loop.

    python -m app.cloud.worker            # run until 30 idle minutes pass
    python -m app.cloud.worker --forever  # keep polling

Environment (workstation only, never committed): CLOUD_API_URL, WORKER_TOKEN, WORKER_ID.

Outages are not failures. While the cloud API cannot be reached the worker claims nothing new,
keeps any running stage going locally, and retries with bounded exponential backoff and jitter.
Work is recoverable at stage level: a job's folder, its verified inputs and its completed stages
are kept when a run is interrupted (lost lease, worker stopped, workstation shut down), and the
next run of that job on this workstation resumes from them. An interrupted stage starts again
from its beginning; COLMAP and Instant-NGP cannot resume in the middle of a stage.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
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
INPUTS_MANIFEST = ".cloud-inputs.json"  # the verified inputs this folder was built from
INGESTED_MARKER = ".cloud-ingested"  # the inputs were handed to the local pipeline
FINISHED_MARKER = ".cloud-finished"  # outcome reported (failed or cancelled), kept for diagnostics
INTERRUPTED_MARKER = ".cloud-interrupted"  # the lease was lost mid-run; resumable
RETRY_BASE_SECONDS = 2.0
RETRY_CAP_SECONDS = 60.0  # longest wait between retries while a job is running
IDLE_RETRY_CAP_SECONDS = 300.0  # longest wait between reconnection attempts while idle
# While waiting without claiming (local GPU busy, budget blocked, disk full) the worker says so
# with a hello at least this often, so the API keeps it online (its window is 4 × 30 s).
HELLO_REFRESH_SECONDS = 30
# Hardware telemetry and the worker's state are re-sent at least this often, or on a change.
TELEMETRY_REFRESH_SECONDS = 300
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


class ApiUnavailable(Exception):
    """The cloud API could not be reached, or answered with a server error: retry later."""


class Backoff:
    """Bounded exponential backoff with jitter: each wait is in [d/2, d], d doubling to ``cap``."""

    def __init__(self, base: float = RETRY_BASE_SECONDS, cap: float = RETRY_CAP_SECONDS,
                 rng=random.random) -> None:
        self.base = base
        self.cap = cap
        self.rng = rng
        self.failures = 0

    def next(self) -> float:
        ceiling = min(self.cap, self.base * 2 ** min(self.failures, 30))
        self.failures += 1
        return ceiling / 2 + self.rng() * ceiling / 2

    def reset(self) -> None:
        self.failures = 0


def _json_detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("detail") if isinstance(body, dict) else None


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
        try:
            response = await self.client.post(path, json=payload)
        except httpx.TransportError as exc:
            raise ApiUnavailable(f"{path}: {type(exc).__name__}") from exc
        status = response.status_code
        if status == 409 and "lease" in response.text:
            raise LeaseLost(_json_detail(response))
        detail = _json_detail(response)
        # The API's own budget refusals carry a JSON detail; a 503 page from the hosting
        # platform (instance starting, deploying, down) does not.
        if status in (429, 507) or (status == 503 and detail):
            raise BudgetBlocked(detail or response.text[:300])
        if status >= 500:
            raise ApiUnavailable(f"{path}: HTTP {status}")
        if status >= 400:
            raise RuntimeError(f"{path}: {status} {response.text[:300]}")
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

        try:
            return await self.client.post(
                "/api/transfer/upload", content=body(),
                headers={"Authorization": f"Bearer {token}", "X-NC-Lease": lease, "Content-Length": str(size)},
                timeout=httpx.Timeout(30.0, read=900.0),
            )
        except httpx.TransportError as exc:
            raise ApiUnavailable(f"output transfer: {type(exc).__name__}") from exc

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
    resumed: bool = False


class CloudWorker:
    def __init__(self, api: CloudAPI, bridge: Bridge, *, local_backend_url: str | None = "http://127.0.0.1:8000",
                 heartbeat_seconds: float = HEARTBEAT_SECONDS, log_ship_seconds: float = LOG_SHIP_SECONDS,
                 min_free_bytes: int = MIN_FREE_DISK_BYTES, retry_base_seconds: float = RETRY_BASE_SECONDS,
                 retry_cap_seconds: float = RETRY_CAP_SECONDS,
                 idle_retry_cap_seconds: float = IDLE_RETRY_CAP_SECONDS) -> None:
        self.api = api
        self.bridge = bridge
        self.root = bridge.root
        self.local_backend_url = local_backend_url
        self.heartbeat_seconds = heartbeat_seconds
        self.log_ship_seconds = log_ship_seconds
        self.min_free_bytes = min_free_bytes
        self.retry_base_seconds = retry_base_seconds
        self.retry_cap_seconds = retry_cap_seconds
        self.idle_retry_cap_seconds = idle_retry_cap_seconds
        self.api_down_since: float | None = None
        self._reported: tuple[str, str | None] | None = None
        self._reported_at = float("-inf")

    # ------------------------------------------------------------------ status reports
    async def _system_view(self) -> dict:
        try:
            return dict(await self.bridge.system_view())
        except Exception:  # a broken local probe must not stop the worker
            logger.exception("could not read the local system view")
            return {}

    async def report(self, state: str = "ok", message: str | None = None, *, touch: bool = False) -> None:
        """Tell the API how this workstation is (existing hello route; system_view is free-form).

        The full view (engines, config, hardware and ``worker_state``) is sent when the state
        changes or every TELEMETRY_REFRESH_SECONDS. With ``touch`` an unchanged state still sends
        a light hello, which only refreshes last_seen. ``state`` is ok, waiting or error; error
        means the worker cannot take jobs for a reason it states.
        """
        key = (state, message)
        full = key != self._reported or time.monotonic() - self._reported_at >= TELEMETRY_REFRESH_SECONDS
        if not full and not touch:
            return
        view = None
        if full:
            view = await self._system_view()
            view["worker_state"] = {"status": state, "message": message}
        await self.api.hello(view)
        if full:
            self._reported, self._reported_at = key, time.monotonic()

    # ------------------------------------------------------------------ connectivity
    def _backoff(self, *, idle: bool = False) -> Backoff:
        return Backoff(self.retry_base_seconds, self.idle_retry_cap_seconds if idle else self.retry_cap_seconds)

    def _api_down(self, what: str, exc: Exception) -> None:
        """Log the start of an outage once (not every retry)."""
        if self.api_down_since is None:
            self.api_down_since = time.monotonic()
            logger.warning("Cloud API unreachable (%s: %s); retrying with backoff. "
                           "A running stage continues locally.", what, exc)

    def _api_up(self) -> None:
        if self.api_down_since is not None:
            logger.info("Cloud API reachable again after %.0f s.", time.monotonic() - self.api_down_since)
            self.api_down_since = None

    async def _retrying(self, what: str, call, job: Job | None = None):
        """Run ``call`` until the API answers. Lost leases and real errors are raised at once."""
        backoff = self._backoff()
        while True:
            if job is not None and job.lease_lost:
                raise LeaseLost(f"lease for {job.job_id} lost while waiting for the API")
            try:
                result = await call()
            except ApiUnavailable as exc:
                self._api_down(what, exc)
                await asyncio.sleep(backoff.next())
                continue
            self._api_up()
            return result

    # ------------------------------------------------------------------ main loop
    async def run(self, *, forever: bool = False, once: bool = False) -> None:
        await self._retrying("hello", lambda: self.report("ok"))
        self.apply_retention()
        if await self.resume_leased_jobs() and once:
            return
        idle_since = time.monotonic()
        idle_backoff = self._backoff(idle=True)
        while True:
            try:
                handled = await self.poll_once()
            except BudgetBlocked as exc:
                logger.warning("Cloud budget blocks new work: %s (retrying in 5 minutes)", exc)
                waited = 0.0
                while waited < BUDGET_BACKOFF_SECONDS:  # stay visibly online while waiting
                    try:
                        await self.report("waiting", "The cloud transfer budget blocks new jobs for now.", touch=True)
                    except (ApiUnavailable, BudgetBlocked, RuntimeError):
                        pass
                    await asyncio.sleep(HELLO_REFRESH_SECONDS)
                    waited += HELLO_REFRESH_SECONDS
                continue
            except ApiUnavailable as exc:
                # Claim nothing while the API is away; the idle timer restarts on reconnection.
                self._api_down("claim", exc)
                await asyncio.sleep(idle_backoff.next())
                idle_since = time.monotonic()
                continue
            self._api_up()
            idle_backoff.reset()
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
            await self.report("error", "Less than 10 GB free on the workstation disk, so it is not taking jobs.",
                              touch=True)
            return False
        await self.wait_for_local_gpu()
        await self.report("ok")  # only when the state changed or telemetry is due
        claim = await self.api.claim()
        if claim is None:
            return False
        job = Job(claim["job_id"], claim["name"], claim["attempt"], claim["lease_token"], claim["inputs"])
        logger.info("Claimed %s (attempt %s)", job.job_id, job.attempt)
        await self.process(job)
        self.apply_retention()
        return True

    async def resume_leased_jobs(self) -> bool:
        """After a restart: carry on with jobs whose lease this workstation still holds.

        The worker may have stopped (Ctrl+C, crash, shutdown) while a job ran. If its lease has
        not been taken over yet, a heartbeat renews it and the job resumes from its completed
        stages; otherwise the folder is left for the next claim of that job.
        """
        resumed = False
        for job_dir in sorted(self.root.iterdir()):
            lease_file = job_dir / LEASE_FILE
            if job_dir.is_symlink() or not lease_file.is_file() or not job_marker_matches(job_dir, job_dir.name):
                continue
            try:
                lease = json.loads(lease_file.read_text())
                token, attempt = str(lease["lease_token"]), int(lease["attempt"])
            except (ValueError, KeyError, TypeError):
                continue
            job_id = job_dir.name
            try:
                await self._retrying("heartbeat", lambda: self.api.heartbeat(job_id, token))
                inputs = await self._retrying("inputs", lambda: self.api.inputs(job_id, token))
            except LeaseLost:
                logger.info("The lease for %s ended while the worker was stopped; it resumes when "
                            "the job is claimed again.", job_id)
                self._mark_interrupted(job_dir)
                continue
            logger.info("Resuming %s, which was running when the worker stopped.", job_id)
            job = Job(job_id, str(lease.get("name") or job_id), attempt, token, inputs)
            await self.process(job)
            self.apply_retention()
            resumed = True
        return resumed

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
            await self.report("waiting", "A local NeuralCanvas job is using the GPU; cloud jobs wait.", touch=True)
            await asyncio.sleep(HELLO_REFRESH_SECONDS)

    # ------------------------------------------------------------------ one job
    @staticmethod
    def _input_manifest(inputs: list[dict]) -> list[dict]:
        return sorted(({"object_id": i["object_id"], "name": i["name"], "size": i["size"], "sha256": i["sha256"]}
                       for i in inputs), key=lambda i: (i["name"], i["object_id"]))

    def _can_resume(self, job_dir: Path, job: Job) -> bool:
        """The folder was built from exactly these inputs and handed to the local pipeline."""
        manifest = job_dir / INPUTS_MANIFEST
        if not manifest.is_file() or not (job_dir / INGESTED_MARKER).is_file():
            return False
        try:
            return json.loads(manifest.read_text()) == self._input_manifest(job.inputs)
        except ValueError:
            return False

    @staticmethod
    def _mark_interrupted(job_dir: Path) -> None:
        (job_dir / LEASE_FILE).unlink(missing_ok=True)
        (job_dir / INTERRUPTED_MARKER).write_text(datetime.now(timezone.utc).isoformat())

    async def process(self, job: Job) -> None:
        job_dir = self.root / job.job_id
        if job_dir.exists():
            if not job_marker_matches(job_dir, job.job_id):
                raise RuntimeError(f"{job_dir} exists without its cloud marker; refusing to touch it")
            if self._can_resume(job_dir, job):
                job.resumed = True
                for marker in (FINISHED_MARKER, INTERRUPTED_MARKER):
                    (job_dir / marker).unlink(missing_ok=True)
                logger.info("Resuming %s from its completed stages (an interrupted stage starts again).",
                            job.job_id)
            else:
                await self.bridge.delete_job_folder(job.job_id)  # different inputs: start clean
        if not job.resumed:
            self.bridge.create_job_folder(job.job_id, job.name)
            write_job_marker(job_dir, job.job_id)
        (job_dir / LEASE_FILE).write_text(json.dumps({"lease_token": job.lease, "attempt": job.attempt,
                                                      "name": job.name}))
        tasks = [asyncio.create_task(self._heartbeat_loop(job)), asyncio.create_task(self._log_loop(job))]
        outcome, error = "failed", None
        try:
            if not job.resumed:
                await self._download_inputs(job, job_dir)
                (job_dir / INPUTS_MANIFEST).write_text(json.dumps(self._input_manifest(job.inputs)))
                await self.bridge.ingest(job.job_id, sorted((job_dir / ".cloud-inputs").iterdir()))
                (job_dir / INGESTED_MARKER).write_text(datetime.now(timezone.utc).isoformat())
            result = await self.bridge.run_pipeline(job.job_id)
            pipeline = await self.bridge.pipeline_view(job.job_id)
            failed = [s for s in pipeline["stages"] if s["status"] == "failed"]
            if result.get("stopped_reason") == "stage_failed" and failed and failed[0]["id"] == 3 \
                    and not job.cancel_requested and not job.lease_lost:
                logger.info("Camera estimation failed on the first try; retrying it once.")
                result = await self.bridge.run_pipeline(job.job_id)
            if job.lease_lost:
                raise LeaseLost(job.job_id)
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
        except Exception as exc:  # report the failure; the folder is kept for diagnostics
            logger.exception("Job %s failed", job.job_id)
            error = f"Worker error: {exc}"[:2000]
        finally:
            job.stopped.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if not job.lease_lost:
            try:
                await self._ship_logs(job)
            except Exception:  # never let the last log lines block reporting the outcome
                logger.exception("final log shipping failed")
            views = (await self.bridge.job_view(job.job_id), await self.bridge.pipeline_view(job.job_id),
                     await self.bridge.exports_view(job.job_id) if outcome == "completed" else None)
            try:
                await self._retrying("finish", lambda: self.api.finish(job.job_id, job.lease, outcome, error, *views),
                                     job=job)
            except LeaseLost:
                job.lease_lost = True
        if job.lease_lost:
            # Someone else may own the job now: report nothing, keep the completed stages.
            logger.warning("The lease for %s was lost; its completed stages are kept so the job can "
                           "resume when it is claimed again.", job.job_id)
            self._mark_interrupted(job_dir)
            return
        (job_dir / LEASE_FILE).unlink(missing_ok=True)
        if outcome == "completed":
            await self.bridge.delete_job_folder(job.job_id)
        else:
            (job_dir / FINISHED_MARKER).write_text(datetime.now(timezone.utc).isoformat())
        logger.info("Finished %s: %s", job.job_id, outcome)

    async def _download_inputs(self, job: Job, job_dir: Path) -> None:
        target = job_dir / ".cloud-inputs"
        target.mkdir(exist_ok=True)
        inputs = job.inputs
        for item in list(inputs):
            backoff = self._backoff()
            refreshes = 0
            current = item
            while True:
                if job.lease_lost:
                    raise LeaseLost(job.job_id)
                try:
                    await self.api.download(current["url"], target / current["name"], current["size"], current["sha256"])
                    break
                except httpx.TransportError as exc:
                    self._api_down("input download", exc)  # the workstation's connection dropped
                    await asyncio.sleep(backoff.next())
                except RuntimeError:
                    # The presigned URL may have expired on a slow link: refresh and retry.
                    refreshes += 1
                    if refreshes > 3:
                        raise
                    inputs = await self._retrying("inputs", lambda: self.api.inputs(job.job_id, job.lease), job=job)
                    current = next(i for i in inputs if i["object_id"] == item["object_id"])
                    continue
                # A dropped connection usually also needs a fresh URL once it comes back.
                inputs = await self._retrying("inputs", lambda: self.api.inputs(job.job_id, job.lease), job=job)
                current = next(i for i in inputs if i["object_id"] == item["object_id"])
            self._api_up()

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
        answers = 0  # server answers that need waiting; network errors are retried separately
        backoff = self._backoff()
        while answers < 30:
            grant = await self._retrying("output token",
                                         lambda: self.api.output_token(job.job_id, job.lease, role, path, content_type),
                                         job=job)
            if grant["status"] == "done":
                return
            try:
                response = await self.api.transfer(grant["token"], job.lease, path)
            except ApiUnavailable as exc:
                self._api_down("output upload", exc)
                await asyncio.sleep(backoff.next())
                continue
            self._api_up()
            if response.status_code == 201:
                return
            answers += 1
            if response.status_code == 503:
                await asyncio.sleep(int(response.headers.get("retry-after", "5")))
                continue
            if response.status_code == 202:
                await asyncio.sleep(60)  # outcome being confirmed by the server
                continue
            if response.status_code == 409 and "previous attempt" in response.text:
                await asyncio.sleep(60)
                continue
            if response.status_code >= 500:
                await asyncio.sleep(backoff.next())
                continue
            raise RuntimeError(f"output upload {role} failed: {response.status_code} {response.text[:200]}")
        raise RuntimeError(f"output upload {role} did not finish")

    async def _heartbeat_loop(self, job: Job) -> None:
        while not job.stopped.is_set():
            try:
                reply = await self.api.heartbeat(job.job_id, job.lease, await self.bridge.job_view(job.job_id),
                                                 await self.bridge.pipeline_view(job.job_id))
                self._api_up()
                if reply["cancel_requested"] and not job.cancel_requested:
                    job.cancel_requested = True
                    logger.info("Cancel requested for %s", job.job_id)
                    await self.bridge.cancel(job.job_id)
            except LeaseLost:
                job.lease_lost = True
                await self.bridge.cancel(job.job_id)  # fencing: stop work we no longer own
                return
            except ApiUnavailable as exc:
                # The stage keeps running; the lease stays ours until someone requeues it.
                self._api_down("heartbeat", exc)
            except Exception:
                logger.exception("heartbeat failed (will retry)")
            try:  # refresh hardware telemetry now and then while the job runs
                await self.report("ok")
            except (ApiUnavailable, BudgetBlocked, RuntimeError):
                pass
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
            except ApiUnavailable:
                pass  # logs stay in the local job log and are shipped from the cursor later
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
        """Failed, cancelled or interrupted job folders: kept 7 days, at most 20 GB in total,
        oldest first. A folder holding a lease is never removed."""
        removed: list[str] = []
        kept: list[tuple[datetime, Path, int]] = []
        now = datetime.now(timezone.utc)
        for job_dir in sorted(self.root.iterdir()):
            finished = job_dir / FINISHED_MARKER
            if not finished.is_file():
                finished = job_dir / INTERRUPTED_MARKER  # never resumed: the job moved on or was deleted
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

"""GPU worker: isolation, retention, and full runs against the real cloud API (fake pipeline)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.cloud import CODE_VERSION
from app.cloud.db import Database
from app.cloud.main import create_cloud_app
from app.cloud.reconciler import Reconciler
from app.cloud.worker.bridge import strip_paths
from app.cloud.worker.isolation import (
    JOB_MARKER,
    ROOT_MARKER,
    IsolationError,
    prepare_root,
    write_job_marker,
)
from app.cloud.worker.runner import MAX_LOG_BATCH_BYTES, CloudAPI, CloudWorker, log_batches

from fakes import FakeObjectStore
from helpers import jpeg, sha
from test_cloud_api import OWNER, WORKER, _settings, owner_headers

GLB = b"glTF" + b"\x03" * 3000


# ----------------------------------------------------------------------------- isolation
def make_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "engines" / "instant-ngp").mkdir(parents=True)
    (ws / "website" / "backend").mkdir(parents=True)
    (ws / "jobs").mkdir()
    return ws


def test_root_is_created_marked_and_locked(tmp_path):
    ws = make_workspace(tmp_path)
    root = prepare_root(workspace=ws)
    assert root.path == ws / "cloud-worker" / "jobs" and (root.path / ROOT_MARKER).is_file()
    with pytest.raises(IsolationError, match="Another cloud worker"):
        prepare_root(workspace=ws)
    root.release()
    prepare_root(workspace=ws).release()


def test_root_must_be_the_expected_folder(tmp_path):
    ws = make_workspace(tmp_path)
    with pytest.raises(IsolationError, match="must be"):
        prepare_root(ws / "jobs", workspace=ws)
    with pytest.raises(IsolationError, match="must be"):
        prepare_root(ws / "cloud-worker" / "jobs" / "..", workspace=ws)


def test_root_overlapping_local_jobs_is_refused(tmp_path):
    ws = make_workspace(tmp_path)
    (ws / "website" / "backend" / ".env").write_text("JOBS_ROOT=cloud-worker\n")
    with pytest.raises(IsolationError, match="overlaps"):
        prepare_root(workspace=ws)


def test_symlinked_root_is_refused(tmp_path):
    ws = make_workspace(tmp_path)
    (ws / "cloud-worker").mkdir()
    (ws / "cloud-worker" / "jobs").symlink_to(ws / "jobs")
    with pytest.raises(IsolationError, match="symlink"):
        prepare_root(workspace=ws)


def test_missing_marker_is_refused(tmp_path):
    ws = make_workspace(tmp_path)
    (ws / "cloud-worker" / "jobs").mkdir(parents=True)
    with pytest.raises(IsolationError, match="marker"):
        prepare_root(workspace=ws)


def test_strip_paths_drops_absolute_paths():
    assert strip_paths({"a": "/home/x/y", "b": "meshes/m.glb", "c": [{"d": "/etc"}]}) == {
        "a": None, "b": "meshes/m.glb", "c": [{"d": None}]}


# ----------------------------------------------------------------------------- fake bridge
class FakeBridge:
    """Stands in for the local pipeline: same interface as LocalBridge."""

    def __init__(self, root: Path, *, fail_stage3_once=False, block_until_cancel=False) -> None:
        self.root = root
        self.fail_stage3_once = fail_stage3_once
        self.block_until_cancel = block_until_cancel
        self.cancelled = asyncio.Event()
        self.runs = 0
        self.ingested: list[str] = []
        self.status = "waiting"
        self.logs_list = [{"seq": 1, "time": "2026-11-22T10:00:00+00:00", "level": "info",
                           "message": "COLMAP feature extraction", "stage_id": 3}]

    def create_job_folder(self, job_id, name):
        (self.root / job_id).mkdir(parents=True)
        (self.root / job_id / "metadata.json").write_text(json.dumps({"id": job_id}))
        return self.root / job_id

    async def ingest(self, job_id, files):
        self.ingested = [p.name for p in files]
        return {}

    async def run_pipeline(self, job_id):
        self.runs += 1
        if self.block_until_cancel:
            await self.cancelled.wait()
            self.status = "cancelled"
            return {"stopped_reason": "cancelled"}
        if self.fail_stage3_once and self.runs == 1:
            self.status = "failed"
            return {"stopped_reason": "stage_failed"}
        self.status = "completed"
        return {"stopped_reason": "completed"}

    async def cancel(self, job_id):
        self.cancelled.set()

    async def job_view(self, job_id):
        return {"id": job_id, "status": self.status, "stages": []}

    async def pipeline_view(self, job_id):
        stage3 = "failed" if self.status == "failed" else "completed" if self.status == "completed" else "waiting"
        return {"stages": [{"id": 3, "name": "Camera Estimation", "status": stage3, "progress": 0, "completed_at": None}],
                "execution": {"status": "idle", "current_stage_id": None, "last_error": "too few images" if stage3 == "failed" else None}}

    async def exports_view(self, job_id):
        return {"job_id": job_id, "preferred": "cleaned", "viewer_url": f"/api/jobs/{job_id}/exports/cleaned/glb",
                "variants": {"cleaned": {"source": "s6", "complete": False, "formats": {"glb": {"available": True, "bytes": len(GLB), "path": None}}},
                             "original": {"source": "s5", "complete": False, "formats": {}}}}

    async def logs(self, job_id, after):
        entries = [e for e in self.logs_list if e["seq"] > after]
        return {"entries": entries, "next_after": entries[-1]["seq"] if entries else after, "has_more": False}

    async def system_view(self):
        return {"engines": {"workspace": {"found": True}, "instant_ngp": {"installed": True, "ready": True}, "backend": {"ready": True}},
                "config": {"training": {"n_steps": 35000}}}

    async def download_export(self, job_id, variant, fmt, destination):
        destination.write_bytes(GLB)

    async def delete_job_folder(self, job_id):
        shutil.rmtree(self.root / job_id)


@pytest.fixture
def stack(migrated_db, tmp_path):
    store = FakeObjectStore()
    db = Database(migrated_db.app_url, max_size=3)
    app = create_cloud_app(_settings(tmp_path, migrated_db.app_url), db=db, store=store, background=False)
    db.open()
    app.state.gate.reset()
    asgi = app.state.byte_counter

    def serve_b2(request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        key = url.path.lstrip("/")
        version = parse_qs(url.query)["versionId"][0]
        return httpx.Response(200, content=store.read(key, version))

    root = tmp_path / "worker-root"
    root.mkdir()
    yield {"db": db, "store": store, "asgi": asgi, "root": root, "serve_b2": serve_b2,
           "owner": migrated_db.owner(), "app": app}
    db.close()


def make_api(stack) -> CloudAPI:
    headers = {"Authorization": f"Bearer {WORKER}", "X-NC-Worker-Version": CODE_VERSION}
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=stack["asgi"]), base_url="http://cloud", headers=headers)
    downloads = httpx.AsyncClient(transport=httpx.MockTransport(stack["serve_b2"]))
    return CloudAPI("http://cloud", WORKER, "gpu1", client=client, download_client=downloads)


async def owner_prepare_job(stack) -> str:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=stack["asgi"]), base_url="http://cloud",
                                 headers=owner_headers()) as client:
        job_id = (await client.post("/api/jobs", json={"name": "Cup", "engine": "Instant-NGP"})).json()["id"]
        files = {f"{c}.jpg": jpeg(3000 + 100 * i, i + 1) for i, c in enumerate("abcdef")}
        grants = (await client.post(f"/api/cloud/jobs/{job_id}/uploads", json={"files": [
            {"name": n, "size": len(d), "sha256": sha(d), "content_type": "image/jpeg"} for n, d in files.items()]})).json()
        for item in grants["uploads"]:
            r = await client.post("/api/transfer/upload", content=files[item["name"]],
                                  headers={"Authorization": f"Bearer {item['token']}"})
            assert r.status_code == 201, r.text
        assert (await client.post(f"/api/jobs/{job_id}/pipeline/start")).status_code == 200
        return job_id


async def owner_get(stack, path: str) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=stack["asgi"]), base_url="http://cloud",
                                 headers=owner_headers()) as client:
        return await client.get(path, follow_redirects=False)


def run(coro):
    return asyncio.run(coro)


def test_worker_completes_a_job_end_to_end(stack):
    async def scenario():
        job_id = await owner_prepare_job(stack)
        bridge = FakeBridge(stack["root"])
        api = make_api(stack)
        worker = CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0, heartbeat_seconds=0.05, log_ship_seconds=0.05)
        await worker.run(once=True)
        assert bridge.ingested == [f"{c}.jpg" for c in "abcdef"]
        job = (await owner_get(stack, f"/api/jobs/{job_id}")).json()
        assert job["status"] == "completed"
        redirect = await owner_get(stack, f"/api/jobs/{job_id}/exports/cleaned/glb")
        assert redirect.status_code == 302 and "versionId=" in redirect.headers["location"]
        logs = (await owner_get(stack, f"/api/jobs/{job_id}/logs")).json()
        assert logs["entries"][0]["message"] == "COLMAP feature extraction"
        assert not (stack["root"] / job_id).exists()  # completed: the local folder is removed
        await api.close()
    run(scenario())


def test_worker_retries_camera_estimation_once(stack):
    async def scenario():
        job_id = await owner_prepare_job(stack)
        bridge = FakeBridge(stack["root"], fail_stage3_once=True)
        api = make_api(stack)
        await CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0, heartbeat_seconds=0.05).run(once=True)
        assert bridge.runs == 2
        assert (await owner_get(stack, f"/api/jobs/{job_id}")).json()["status"] == "completed"
        await api.close()
    run(scenario())


def test_owner_cancel_reaches_the_running_pipeline(stack):
    async def scenario():
        job_id = await owner_prepare_job(stack)
        bridge = FakeBridge(stack["root"], block_until_cancel=True)
        api = make_api(stack)
        worker = CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0, heartbeat_seconds=0.05)
        task = asyncio.create_task(worker.run(once=True))
        await asyncio.sleep(0.3)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=stack["asgi"]), base_url="http://cloud",
                                     headers=owner_headers()) as client:
            await client.post(f"/api/jobs/{job_id}/pipeline/cancel")
        await asyncio.wait_for(task, 10)
        assert (await owner_get(stack, f"/api/jobs/{job_id}")).json()["status"] == "cancelled"
        assert (stack["root"] / job_id / ".cloud-finished").is_file()  # kept for diagnostics
        await api.close()
    run(scenario())


def test_lost_lease_stops_the_worker_without_reporting(stack):
    async def scenario():
        job_id = await owner_prepare_job(stack)
        bridge = FakeBridge(stack["root"], block_until_cancel=True)
        api = make_api(stack)
        worker = CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0, heartbeat_seconds=0.05)
        task = asyncio.create_task(worker.run(once=True))
        await asyncio.sleep(0.3)
        stack["owner"].execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second'")
        await asyncio.to_thread(Reconciler(stack["db"], stack["store"]).run_once)  # requeues attempt 2
        await asyncio.wait_for(task, 10)
        row = stack["owner"].execute("SELECT status, attempt FROM neuralcanvas.jobs WHERE id=%s", (job_id,)).fetchone()
        assert row == ("queued", 1)  # fenced: the stale run reported nothing
        assert bridge.cancelled.is_set()
        await api.close()
    run(scenario())


def test_existing_folder_without_marker_is_never_touched(stack):
    async def scenario():
        job_id = await owner_prepare_job(stack)
        foreign = stack["root"] / job_id
        foreign.mkdir()
        (foreign / "precious.txt").write_text("keep me")
        api = make_api(stack)
        with pytest.raises(RuntimeError, match="without its cloud marker"):
            await CloudWorker(api, FakeBridge(stack["root"]), local_backend_url=None, min_free_bytes=0).poll_once()
        assert (foreign / "precious.txt").read_text() == "keep me"
        await api.close()
    run(scenario())


# ----------------------------------------------------------------------------- retention
def test_retention_removes_only_old_marked_finished_folders(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    def finished(job_id: str, age_days: float, marker=True) -> Path:
        d = root / job_id
        d.mkdir()
        (d / "metadata.json").write_text("{}")
        if marker:
            write_job_marker(d, job_id)
        when = datetime.now(timezone.utc) - timedelta(days=age_days)
        (d / ".cloud-finished").write_text(when.isoformat())
        return d

    old = finished("job_000001", 8)
    recent = finished("job_000002", 1)
    unmarked = finished("job_000003", 30, marker=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").write_text("x")
    (root / "job_000004").symlink_to(outside)
    worker = CloudWorker.__new__(CloudWorker)
    worker.root = root
    assert worker.apply_retention() == ["job_000001"]
    assert not old.exists() and recent.exists() and unmarked.exists() and (outside / "x").exists()
    assert (unmarked / JOB_MARKER).exists() is False
    assert os.path.islink(root / "job_000004")


def test_log_batches_stay_under_the_request_limit():
    entries = [{"time": "t", "level": "info", "message": "x" * 1900, "stage_id": 4} for _ in range(500)]
    batches = log_batches(entries)
    assert sum(len(b) for b in batches) == 500 and len(batches) > 1
    assert all(len(json.dumps(b)) <= MAX_LOG_BATCH_BYTES + 2100 for b in batches)

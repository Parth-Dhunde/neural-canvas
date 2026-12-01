"""Worker recovery: API outages, lost leases, restarts and stage-level resume (real cloud API)."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections import Counter
from pathlib import Path

import httpx
import pytest

from app.cloud import CODE_VERSION
from app.cloud.reconciler import Reconciler
from app.cloud.worker.runner import (
    FINISHED_MARKER,
    INTERRUPTED_MARKER,
    LEASE_FILE,
    ApiUnavailable,
    Backoff,
    CloudAPI,
    CloudWorker,
)

from test_cloud_api import WORKER
from test_cloud_worker import GLB, FakeBridge, owner_get, owner_prepare_job, stack  # noqa: F401

STAGES = (2, 3, 4, 5, 6, 7)


class FlakyTransport(httpx.AsyncBaseTransport):
    """The real API behind a switch: while ``down`` every request fails to connect."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.down = False
        self.fail_next = 0
        self.refused = Counter()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.down or self.fail_next > 0:
            self.fail_next = max(0, self.fail_next - 1)
            self.refused[request.url.path] += 1
            raise httpx.ConnectError("connection refused", request=request)
        return await self.inner.handle_async_request(request)


class ResumableBridge(FakeBridge):
    """Like the local pipeline: completed stages are recorded in the job folder and skipped."""

    def __init__(self, root: Path, *, block_stage: int | None = None, fail_stage: int | None = None) -> None:
        super().__init__(root)
        self.block_stage = block_stage
        self.fail_stage = fail_stage
        self.unblock = asyncio.Event()
        self.stage_runs = Counter()
        self.ingests = 0
        self.downloads_seen = 0
        self.current: int | None = None

    def _state(self, job_id) -> Path:
        return self.root / job_id / "fake_stages.json"

    def completed(self, job_id) -> list[int]:
        path = self._state(job_id)
        return json.loads(path.read_text()) if path.exists() else []

    async def ingest(self, job_id, files):
        self.ingests += 1
        return await super().ingest(job_id, files)

    async def run_pipeline(self, job_id):
        self.runs += 1
        self.cancelled.clear()
        for stage in STAGES:
            if stage in self.completed(job_id):
                continue
            self.stage_runs[stage] += 1
            self.current = stage
            if stage == self.fail_stage:
                self.status = "failed"
                return {"stopped_reason": "stage_failed"}
            if stage == self.block_stage and not self.unblock.is_set():
                waiter = asyncio.create_task(self.unblock.wait())
                cancel = asyncio.create_task(self.cancelled.wait())
                await asyncio.wait({waiter, cancel}, return_when=asyncio.FIRST_COMPLETED)
                waiter.cancel()
                cancel.cancel()
                if self.cancelled.is_set():
                    self.current = None
                    self.status = "cancelled"
                    return {"stopped_reason": "cancelled"}  # the interrupted stage is not recorded
            self._state(job_id).write_text(json.dumps(self.completed(job_id) + [stage]))
        self.current = None
        self.status = "completed"
        return {"stopped_reason": "completed"}

    async def pipeline_view(self, job_id):
        done = self.completed(job_id) if (self.root / job_id).exists() else []
        stages = [{"id": s, "name": f"Stage {s}", "progress": 0, "completed_at": None,
                   "status": "completed" if s in done else "running" if s == self.current else
                   "failed" if s == self.fail_stage and self.status == "failed" else "waiting"} for s in STAGES]
        return {"stages": stages, "execution": {"status": "idle", "current_stage_id": self.current,
                                                "last_error": "Stage failed" if self.status == "failed" else None}}


def make_flaky_api(stack) -> tuple[CloudAPI, FlakyTransport]:  # noqa: F811
    transport = FlakyTransport(httpx.ASGITransport(app=stack["asgi"]))
    headers = {"Authorization": f"Bearer {WORKER}", "X-NC-Worker-Version": CODE_VERSION}
    client = httpx.AsyncClient(transport=transport, base_url="http://cloud", headers=headers)
    downloads = httpx.AsyncClient(transport=httpx.MockTransport(stack["serve_b2"]))
    return CloudAPI("http://cloud", WORKER, "gpu1", client=client, download_client=downloads), transport


def make_worker(api, bridge) -> CloudWorker:
    return CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0, heartbeat_seconds=0.05,
                       log_ship_seconds=0.05, retry_base_seconds=0.01, retry_cap_seconds=0.05,
                       idle_retry_cap_seconds=0.05)


def job_row(stack, job_id):  # noqa: F811
    return stack["owner"].execute("SELECT status, attempt, lease_expiries FROM neuralcanvas.jobs WHERE id=%s",
                                  (job_id,)).fetchone()


async def until(predicate, timeout: float = 10.0) -> None:
    async def wait():
        while not predicate():
            await asyncio.sleep(0.02)
    await asyncio.wait_for(wait(), timeout)


def run(coro):
    return asyncio.run(coro)


def expire_and_requeue(stack) -> None:  # noqa: F811
    stack["owner"].execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second' "
                           "WHERE status = 'running'")
    Reconciler(stack["db"], stack["store"]).run_once()


# ----------------------------------------------------------------------------- backoff
def test_backoff_is_bounded_and_jittered():
    low = Backoff(2.0, 60.0, rng=lambda: 0.0)
    assert [low.next() for _ in range(8)] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]
    high = Backoff(2.0, 60.0, rng=lambda: 1.0)
    assert [high.next() for _ in range(8)] == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0]
    high.reset()
    assert high.next() == 2.0


def test_platform_errors_are_outages_but_budget_refusals_are_not():
    async def scenario():
        def handler(request):
            return {
                "/a": httpx.Response(503, text="<html>Service Unavailable</html>"),
                "/b": httpx.Response(502, text="Bad Gateway"),
                "/c": httpx.Response(503, json={"detail": "Cloud transfers are stopped"}),
            }[request.url.path]
        api = CloudAPI("http://x", WORKER, "gpu1", client=httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                                                          base_url="http://x"))
        for path in ("/a", "/b"):
            with pytest.raises(ApiUnavailable):
                await api._post(path, {})
        from app.cloud.worker.runner import BudgetBlocked
        with pytest.raises(BudgetBlocked):
            await api._post("/c", {})
        await api.close()
    run(scenario())


# ----------------------------------------------------------------------------- API outages
def test_api_unavailable_when_the_worker_starts(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, transport = make_flaky_api(stack)
        transport.fail_next = 5  # hello and the first claims cannot connect
        bridge = ResumableBridge(stack["root"])
        await make_worker(api, bridge).run(once=True)
        assert transport.refused["/api/worker/v1/hello"] >= 1
        assert job_row(stack, job_id)[0] == "completed"
        await api.close()
    run(scenario())


def test_api_disconnects_and_reconnects_during_a_stage(stack):  # noqa: F811
    """The stage keeps running, nothing is marked failed, and the run completes once."""
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, transport = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"], block_stage=4)
        task = asyncio.create_task(make_worker(api, bridge).run(once=True))
        await until(lambda: bridge.current == 4)
        transport.down = True
        await until(lambda: transport.refused["/api/worker/v1/jobs/" + job_id + "/heartbeat"] >= 3)
        # Meanwhile the lease runs out, but nobody has taken the job over.
        stack["owner"].execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second'")
        assert job_row(stack, job_id)[0] == "running"
        transport.down = False
        await asyncio.sleep(0.2)  # the heartbeat renews the expired lease
        bridge.unblock.set()
        await asyncio.wait_for(task, 10)
        assert job_row(stack, job_id) == ("completed", 1, 0)
        assert bridge.runs == 1 and all(count == 1 for count in bridge.stage_runs.values())
        await api.close()
    run(scenario())


def test_api_outage_while_finishing_is_retried(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, transport = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"])
        original = bridge.exports_view

        async def exports_then_outage(jid):
            transport.fail_next = 6  # the output token and finish calls hit an outage
            return await original(jid)
        bridge.exports_view = exports_then_outage
        await make_worker(api, bridge).run(once=True)
        assert job_row(stack, job_id)[0] == "completed"
        redirect = await owner_get(stack, f"/api/jobs/{job_id}/exports/cleaned/glb")
        assert redirect.status_code == 302
        await api.close()
    run(scenario())


# ----------------------------------------------------------------------------- worker outages
def test_worker_disconnect_requeues_then_resumes_from_completed_stages(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, transport = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"], block_stage=4)
        worker = make_worker(api, bridge)
        task = asyncio.create_task(worker.run(once=True))
        await until(lambda: bridge.current == 4)
        transport.down = True  # the workstation loses its connection...
        expire_and_requeue(stack)  # ...long enough for the API to give the job up
        row = job_row(stack, job_id)
        assert row[0] == "queued" and row[2] == 1  # waiting for a worker, not failed
        transport.down = False
        await asyncio.wait_for(task, 10)  # the stale run is fenced: it stops and reports nothing
        job_dir = stack["root"] / job_id
        assert (job_dir / INTERRUPTED_MARKER).is_file() and not (job_dir / LEASE_FILE).exists()
        assert bridge.completed(job_id) == [2, 3]
        assert job_row(stack, job_id)[0] == "queued"

        bridge.unblock.set()
        await make_worker(api, bridge).run(once=True)  # the next claim resumes
        assert job_row(stack, job_id) == ("completed", 2, 1)
        assert bridge.ingests == 1  # inputs were not downloaded and ingested again
        assert bridge.stage_runs[2] == 1 and bridge.stage_runs[3] == 1  # completed: not repeated
        assert bridge.stage_runs[4] == 2  # interrupted: started again from its beginning
        assert not job_dir.exists()  # completed: the folder is removed
        await api.close()
    run(scenario())


def test_worker_restart_resumes_its_own_leased_job(stack):  # noqa: F811
    """The worker process stops mid-stage (Ctrl+C, crash) and is started again."""
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, _transport = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"], block_stage=5)
        task = asyncio.create_task(make_worker(api, bridge).run(once=True))
        await until(lambda: bridge.current == 5)
        task.cancel()  # the process dies: no cleanup, no report
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (stack["root"] / job_id / LEASE_FILE).is_file()
        assert job_row(stack, job_id)[0] == "running"

        bridge.unblock.set()
        await make_worker(api, bridge).run(once=True)  # a new process on the same workstation
        assert job_row(stack, job_id) == ("completed", 1, 0)  # same lease, no requeue needed
        assert [bridge.stage_runs[s] for s in STAGES] == [1, 1, 1, 2, 1, 1]
        assert bridge.ingests == 1
        await api.close()
    run(scenario())


def test_restart_after_the_lease_expired_resumes_on_the_next_claim(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, _transport = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"], block_stage=6)
        task = asyncio.create_task(make_worker(api, bridge).run(once=True))
        await until(lambda: bridge.current == 6)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        expire_and_requeue(stack)  # the workstation was off for a while

        bridge.unblock.set()
        await make_worker(api, bridge).run(once=True)
        assert job_row(stack, job_id) == ("completed", 2, 1)
        assert [bridge.stage_runs[s] for s in STAGES] == [1, 1, 1, 1, 2, 1]
        await api.close()
    run(scenario())


def test_no_duplicate_execution_with_two_workers(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api1, _ = make_flaky_api(stack)
        api2, _ = make_flaky_api(stack)
        api2.worker_id = "gpu2"
        root2 = stack["root"].parent / "worker-root-2"
        root2.mkdir()
        bridge1, bridge2 = ResumableBridge(stack["root"]), ResumableBridge(root2)
        handled = await asyncio.gather(make_worker(api1, bridge1).poll_once(), make_worker(api2, bridge2).poll_once())
        assert sorted(handled) == [False, True]
        assert bridge1.runs + bridge2.runs == 1
        assert job_row(stack, job_id)[0] == "completed"
        await api1.close()
        await api2.close()
    run(scenario())


def test_real_pipeline_errors_still_fail_the_job(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, _ = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"], fail_stage=4)
        await make_worker(api, bridge).run(once=True)
        assert job_row(stack, job_id)[0] == "failed"
        job = (await owner_get(stack, f"/api/jobs/{job_id}")).json()
        assert job["last_error"] == "Stage failed"
        assert (stack["root"] / job_id / FINISHED_MARKER).is_file()

        # A retry resumes from the completed stages; the failed stage runs again.
        bridge.fail_stage = None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=stack["asgi"]), base_url="http://cloud",
                                     headers={"Authorization": "Bearer owner-token-for-tests-only-0123456789"}) as c:
            assert (await c.post(f"/api/jobs/{job_id}/pipeline/start")).status_code == 200
        await make_worker(api, bridge).run(once=True)
        assert job_row(stack, job_id)[0] == "completed"
        assert [bridge.stage_runs[s] for s in STAGES] == [1, 1, 2, 1, 1, 1]
        await api.close()
    run(scenario())


def test_changed_inputs_start_a_fresh_folder(stack):  # noqa: F811
    async def scenario():
        job_id = await owner_prepare_job(stack)
        api, _ = make_flaky_api(stack)
        bridge = ResumableBridge(stack["root"], fail_stage=3)
        await make_worker(api, bridge).run(once=True)
        manifest = stack["root"] / job_id / ".cloud-inputs.json"
        manifest.write_text("[]")  # as if the folder came from different inputs
        bridge.fail_stage = None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=stack["asgi"]), base_url="http://cloud",
                                     headers={"Authorization": "Bearer owner-token-for-tests-only-0123456789"}) as c:
            await c.post(f"/api/jobs/{job_id}/pipeline/start")
        await make_worker(api, bridge).run(once=True)
        assert bridge.ingests == 2 and job_row(stack, job_id)[0] == "completed"
        await api.close()
    run(scenario())


def test_old_interrupted_folders_are_cleaned_up(tmp_path):
    from datetime import datetime, timedelta, timezone

    from app.cloud.worker.isolation import write_job_marker

    root = tmp_path / "root"
    root.mkdir()
    old = root / "job_000009"
    old.mkdir()
    write_job_marker(old, "job_000009")
    (old / INTERRUPTED_MARKER).write_text((datetime.now(timezone.utc) - timedelta(days=8)).isoformat())
    bridge = FakeBridge(root)
    worker = CloudWorker(None, bridge, local_backend_url=None)  # type: ignore[arg-type]
    assert worker.apply_retention() == ["job_000009"]
    assert not old.exists()
    shutil.rmtree(root)

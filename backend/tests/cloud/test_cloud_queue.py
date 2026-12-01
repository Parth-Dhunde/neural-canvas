"""GPU queue: positions, one job at a time, updates, estimates and privacy (real database)."""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx

from app.cloud.queue import MIN_HISTORY, QueueCache, estimate_wait
from app.cloud.worker.runner import CloudWorker

from helpers import jpeg
from test_cloud_api import cloud, create_job, owner_headers, upload_images, worker_headers  # noqa: F401
from test_cloud_worker import FakeBridge, make_api, owner_get, owner_prepare_job, stack  # noqa: F401


def queued_job(client, name: str, seed: int) -> str:
    job_id = create_job(client)
    upload_images(client, job_id, {f"{name}_{c}.jpg": jpeg(3000 + i, seed * 10 + i) for i, c in enumerate("abcdef")})
    assert client.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers()).status_code == 200
    return job_id


def queue(client, job_id: str) -> dict:
    response = client.get(f"/api/jobs/{job_id}/queue", headers=owner_headers())
    assert response.status_code == 200, response.text
    return response.json()


def claim(client) -> dict | None:
    r = client.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers())
    return None if r.status_code == 204 else r.json()


def finish(client, job_id: str, lease: str, outcome: str = "completed", seconds: float | None = None) -> None:
    view = {"pipeline_duration_seconds": seconds} if seconds is not None else None
    r = client.post(f"/api/worker/v1/jobs/{job_id}/finish", json={"lease_token": lease, "outcome": outcome,
                    "error": None if outcome == "completed" else "Stage 4 failed", "job_view": view},
                    headers=worker_headers())
    assert r.status_code == 200, r.text


def positions(client, jobs: list[str]) -> list[int | None]:
    return [queue(client, j)["position"] for j in jobs]


def test_three_queued_jobs_have_ordered_positions(cloud):  # noqa: F811
    jobs = [queued_job(cloud, n, i) for i, n in enumerate(["a", "b", "c", "d"])]
    views = [queue(cloud, j) for j in jobs]
    assert [v["position"] for v in views] == [1, 2, 3, 4]
    assert [v["ahead"] for v in views] == [0, 1, 2, 3]
    assert all(v["waiting"] == 4 and v["in_queue"] and not v["gpu_busy"] for v in views)
    assert views[2]["poll_after_seconds"] == 10


def test_positions_move_when_jobs_start_complete_fail_cancel_and_retry(cloud):  # noqa: F811
    a, b, c, d = (queued_job(cloud, n, i) for i, n in enumerate("abcd"))
    first = claim(cloud)
    assert first["job_id"] == a
    assert positions(cloud, [a, b, c, d]) == [None, 1, 2, 3]
    running = queue(cloud, a)
    assert running["status"] == "running" and running["running_is_this_job"] and running["position"] is None
    assert queue(cloud, b)["gpu_busy"] is True

    cloud.post(f"/api/jobs/{c}/pipeline/cancel", headers=owner_headers())  # cancelled while queued
    assert positions(cloud, [b, c, d]) == [1, None, 2]

    finish(cloud, a, first["lease_token"], "failed")  # a genuine failure leaves the queue
    assert queue(cloud, a)["status"] == "failed"
    assert queue(cloud, b)["gpu_busy"] is False

    cloud.post(f"/api/jobs/{a}/pipeline/start", headers=owner_headers())  # retry joins at the back
    cloud.post(f"/api/jobs/{c}/pipeline/start", headers=owner_headers())  # and so does the cancelled one
    assert positions(cloud, [b, d, a, c]) == [1, 2, 3, 4]

    second = claim(cloud)
    assert second["job_id"] == b
    finish(cloud, b, second["lease_token"])
    assert positions(cloud, [d, a, c]) == [1, 2, 3]
    assert queue(cloud, b)["status"] == "completed" and queue(cloud, b)["in_queue"] is False

    cloud.delete(f"/api/jobs/{a}", headers=owner_headers())  # a deleted job leaves the queue
    assert positions(cloud, [d, c]) == [1, 2]


def test_only_one_job_runs_on_the_gpu_at_a_time(cloud):  # noqa: F811
    a, b = queued_job(cloud, "a", 1), queued_job(cloud, "b", 2)
    first = claim(cloud)
    assert first["job_id"] == a
    other = cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu2"}, headers=worker_headers())
    assert other.status_code == 204  # a second worker gets nothing while a job runs
    # Even once the lease has run out, nothing else starts until the job is requeued.
    cloud.owner_conn.execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second'")
    assert claim(cloud) is None
    finish(cloud, a, first["lease_token"])
    assert claim(cloud)["job_id"] == b


def test_concurrent_claims_never_run_two_jobs(stack):  # noqa: F811
    async def scenario():
        for _ in range(3):
            await owner_prepare_job(stack)
        apis = [make_api(stack) for _ in range(4)]
        for i, api in enumerate(apis):
            api.worker_id = f"gpu{i}"
        results = await asyncio.gather(*(api.claim() for api in apis))
        assert sum(r is not None for r in results) == 1
        running = stack["owner"].execute("SELECT count(*) FROM neuralcanvas.jobs WHERE status='running'").fetchone()[0]
        assert running == 1
        for api in apis:
            await api.close()
    asyncio.run(scenario())


def test_worker_offline_then_reconnects_and_drains_the_queue(stack):  # noqa: F811
    async def scenario():
        jobs = [await owner_prepare_job(stack) for _ in range(3)]
        offline = (await owner_get(stack, f"/api/jobs/{jobs[2]}/queue")).json()
        assert offline["worker_online"] is False and offline["position"] == 3
        assert offline["estimate"] == {"available": False, "reason": "worker_offline"}
        for j in jobs:  # safely waiting, not failed
            assert (await owner_get(stack, f"/api/jobs/{j}")).json()["status"] == "queued"

        api = make_api(stack)
        bridge = FakeBridge(stack["root"])
        worker = CloudWorker(api, bridge, local_backend_url=None, min_free_bytes=0, heartbeat_seconds=0.05)
        for _ in jobs:
            await worker.run(once=True)  # one job at a time, in queue order
        statuses = [(await owner_get(stack, f"/api/jobs/{j}")).json()["status"] for j in jobs]
        assert statuses == ["completed"] * 3 and bridge.runs == 3
        order = [r[0] for r in stack["owner"].execute(
            "SELECT id FROM neuralcanvas.jobs ORDER BY started_at").fetchall()]
        assert order == jobs
        await api.close()
    asyncio.run(scenario())


def test_all_clients_see_the_same_queue_and_polling_is_cheap(cloud):  # noqa: F811
    jobs = [queued_job(cloud, n, i) for i, n in enumerate("abc")]
    cache: QueueCache = cloud.app_ref.state.queue
    cache.invalidate()
    before = cache.refreshes
    answers = [queue(cloud, jobs[1]) for _ in range(10)]
    assert all(a == answers[0] for a in answers)  # one snapshot, identical answers
    assert cache.refreshes - before == 1  # ten polls, one set of queries
    other_client = [queue(cloud, j) for j in jobs]
    assert {a["checked_at"] for a in other_client} == {answers[0]["checked_at"]}
    assert {a["waiting"] for a in other_client} == {3}


def test_queue_answers_never_identify_other_jobs(cloud):  # noqa: F811
    mine = queued_job(cloud, "mine", 1)
    others = [queued_job(cloud, f"other{i}", i + 2) for i in range(3)]
    cloud.owner_conn.execute("UPDATE neuralcanvas.jobs SET name = 'Secret project' WHERE id <> %s", (mine,))
    body = json.dumps(queue(cloud, others[-1]))
    assert all(other not in body for other in [mine, *others[:-1]])
    assert "Secret" not in body and ".jpg" not in body
    assert set(queue(cloud, mine)) == {"job_id", "status", "in_queue", "position", "ahead", "waiting", "gpu_busy",
                                       "running_is_this_job", "worker_online", "worker_last_seen", "estimate",
                                       "checked_at", "poll_after_seconds"}
    assert cloud.get(f"/api/jobs/{mine}/queue").status_code == 401  # owner authentication still required


def test_estimates_need_history_and_an_online_worker():
    assert estimate_wait(2, 1, (600.0,) * (MIN_HISTORY - 1), True) == {
        "available": False, "reason": "not_enough_history", "based_on": MIN_HISTORY - 1}
    assert estimate_wait(2, 1, (600.0,) * 5, False) == {"available": False, "reason": "worker_offline"}
    est = estimate_wait(2, 1, (500.0, 600.0, 700.0, 1e9), True)  # the median ignores the outlier
    assert est["available"] and est["approximate"] and est["based_on"] == 4
    center = (2 + 0.5) * 650.0
    assert (est["low_seconds"], est["high_seconds"]) == (int(center * 0.6), int(center * 1.5))
    assert estimate_wait(0, 0, (600.0,) * 3, True)["starting_soon"] is True


def test_estimate_from_completed_runs(cloud):  # noqa: F811
    cloud.post("/api/worker/v1/hello", json={"worker_id": "gpu1", "version": "1.0.0"}, headers=worker_headers())
    for i, seconds in enumerate([1200.0, 1500.0, 1800.0]):
        job = queued_job(cloud, f"done{i}", i)
        lease = claim(cloud)["lease_token"]
        finish(cloud, job, lease, seconds=seconds)
    a, b = queued_job(cloud, "next", 7), queued_job(cloud, "later", 8)
    claim(cloud)  # a is running now
    view = queue(cloud, b)
    assert view["position"] == 1 and view["gpu_busy"] and view["worker_online"]
    est = view["estimate"]
    assert est["available"] and est["based_on"] == 3
    assert est["low_seconds"] == int(0.5 * 1500 * 0.6) and est["high_seconds"] == int(0.5 * 1500 * 1.5)
    assert a != b


def test_unknown_or_foreign_job_is_not_found(cloud):  # noqa: F811
    assert cloud.get("/api/jobs/job_999999/queue", headers=owner_headers()).status_code == 404
    assert cloud.get(f"/api/jobs/{uuid.uuid4()}/queue", headers=owner_headers()).status_code == 404
    httpx  # imported for parity with the other cloud tests

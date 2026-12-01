"""Migration 0003: photo limits, recoverable worker outages and retries (real database)."""

from __future__ import annotations

import uuid

import pytest

from app.cloud.db import CloudError, Database
from app.cloud.reconciler import Reconciler

from fakes import FakeObjectStore
from helpers import jpeg, request_upload, upload
from test_cloud_api import cloud, create_job, owner_headers, upload_images, worker_headers  # noqa: F401

D = 5_000


@pytest.fixture
def env(migrated_db):
    db = Database(migrated_db.app_url, max_size=2)
    db.open()
    store = FakeObjectStore()
    owner = migrated_db.owner()
    yield db, store, owner
    owner.close()
    db.close()


def new_job(db: Database) -> str:
    return db.call("create_job", "test", "Instant-NGP", None)[0]["id"]


def job_with_photos(db, store, tmp_path, count: int) -> str:
    job = new_job(db)
    for i in range(count):
        upload(db, store, tmp_path, job, f"p{i:03d}.jpg", jpeg(D, i))
    return job


def status(owner, job: str) -> tuple:
    return owner.execute("SELECT status, lease_expiries, last_error FROM neuralcanvas.jobs WHERE id=%s",
                         (job,)).fetchone()


# ----------------------------------------------------------------------------- photo limits
def test_defaults_after_migration(env):
    _db, _store, owner = env
    row = owner.execute("SELECT min_files_per_job, max_files_per_job, max_lease_expiries FROM neuralcanvas.limits").fetchone()
    assert row == (6, 2000, 10)


def test_fewer_than_six_photos_are_refused_by_the_database(env, tmp_path):
    db, store, owner = env
    job = job_with_photos(db, store, tmp_path, 5)
    with pytest.raises(CloudError) as exc:
        db.call("submit_job", job)
    assert exc.value.code == "NC036"
    upload(db, store, tmp_path, job, "p005.jpg", jpeg(D, 5))
    assert db.call("submit_job", job)[0]["status"] == "queued"


def test_more_than_100_photos_per_job_subject_to_byte_limits(env):
    db, _store, owner = env
    job = new_job(db)
    for i in range(150):
        request_upload(db, job, f"p{i:03d}.jpg", jpeg(1000, i))
    assert owner.execute("SELECT count(*) FROM neuralcanvas.objects WHERE job_id=%s", (job,)).fetchone()[0] == 150
    # The per-job byte cap still applies, whatever the count.
    owner.execute("UPDATE neuralcanvas.limits SET job_original_cap_bytes = 151000")
    request_upload(db, job, "p150.jpg", jpeg(1000, 150))
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "p151.jpg", jpeg(1000, 151))
    assert exc.value.code == "NC002"
    # And so does the per-file size limit.
    with pytest.raises(CloudError) as exc:
        request_upload(db, new_job(db), "huge.jpg", jpeg(60 * 1024 * 1024))
    assert exc.value.code == "NC000"


def test_image_count_limit_is_configurable(env):
    db, _store, owner = env
    owner.execute("UPDATE neuralcanvas.limits SET max_files_per_job = 7")
    job = new_job(db)
    for i in range(7):
        request_upload(db, job, f"p{i}.jpg", jpeg(1000, i))
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "p7.jpg", jpeg(1000, 7))
    assert exc.value.code == "NC001"
    with pytest.raises(Exception, match="limits_min_files_not_above_max"):
        owner.execute("UPDATE neuralcanvas.limits SET max_files_per_job = 5")


def test_api_explains_the_minimum(cloud):  # noqa: F811
    job_id = create_job(cloud)
    upload_images(cloud, job_id, {f"{c}.jpg": jpeg(4000, i) for i, c in enumerate("abcde")})
    response = cloud.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers())
    assert response.status_code == 409
    assert response.json()["detail"].startswith("This job has 5 photos; at least 6 are needed.")
    caps = cloud.get("/api/cloud/capabilities", headers=owner_headers()).json()["limits"]
    assert caps["min_files_per_job"] == 6 and caps["max_files_per_job"] == 2000
    assert caps["max_files_per_request"] == 100


# ----------------------------------------------------------------------------- worker outages
def run_job(db, store, owner, tmp_path) -> tuple[str, uuid.UUID]:
    job = job_with_photos(db, store, tmp_path, 6)
    db.call("submit_job", job)
    lease = uuid.uuid4()
    assert db.call("claim_job", "w1", lease)[0]["job_id"] == job
    return job, lease


def expire(owner) -> None:
    owner.execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second' WHERE status = 'running'")


def test_expired_lease_still_belongs_to_its_holder_until_requeued(env, tmp_path):
    """A worker cut off by an outage renews its lease when it reconnects (nobody else has it)."""
    db, store, owner = env
    job, lease = run_job(db, store, owner, tmp_path)
    expire(owner)
    reply = db.call("heartbeat", job, lease, None, None)[0]
    assert reply["cancel_requested"] is False
    renewed = owner.execute("SELECT lease_expires_at > now() FROM neuralcanvas.jobs WHERE id=%s", (job,)).fetchone()[0]
    assert renewed
    with pytest.raises(CloudError) as exc:  # a different token is still refused
        db.call("heartbeat", job, uuid.uuid4(), None, None)
    assert exc.value.code == "NC030"


def test_worker_outage_requeues_without_using_up_attempts(env, tmp_path):
    db, store, owner = env
    job, _lease = run_job(db, store, owner, tmp_path)
    rec = Reconciler(db, store)
    for expected in range(1, 4):  # more outages than max_attempts (2) would have allowed
        expire(owner)
        rec.run_once()
        state, expiries, error = status(owner, job)
        assert (state, expiries) == ("queued", expected)
        assert error.startswith("Waiting for the workstation")
        assert db.call("claim_job", "w1", uuid.uuid4())[0]["job_id"] == job
        assert status(owner, job)[2] is None  # claiming clears the waiting message


def test_a_job_that_keeps_losing_its_worker_eventually_fails(env, tmp_path):
    db, store, owner = env
    owner.execute("UPDATE neuralcanvas.limits SET max_lease_expiries = 2")
    job, _lease = run_job(db, store, owner, tmp_path)
    rec = Reconciler(db, store)
    for _ in range(2):
        expire(owner)
        rec.run_once()
        db.call("claim_job", "w1", uuid.uuid4())
    expire(owner)
    rec.run_once()
    state, expiries, error = status(owner, job)
    assert (state, expiries) == ("failed", 3)
    assert "too many times" in error


def test_reconciler_grace_after_api_restart(env, tmp_path):
    db, store, owner = env
    job, lease = run_job(db, store, owner, tmp_path)
    expire(owner)
    Reconciler(db, store, lease_grace_seconds=300).run_once()
    assert status(owner, job)[0] == "running"  # left for the worker to reconnect
    db.call("heartbeat", job, lease, None, None)  # and it does
    Reconciler(db, store).run_once()
    assert status(owner, job)[0] == "running"


def test_pipeline_failure_still_fails_the_job(env, tmp_path):
    db, store, owner = env
    job, lease = run_job(db, store, owner, tmp_path)
    db.call("finish_job", job, lease, "failed", "COLMAP registered too few images", None, None, None)
    assert status(owner, job)[0] == "failed"


# ----------------------------------------------------------------------------- retry
def test_failed_and_cancelled_jobs_can_be_retried(env, tmp_path):
    db, store, owner = env
    job, lease = run_job(db, store, owner, tmp_path)
    db.call("finish_job", job, lease, "failed", "Stage 4 failed", None, None, None)
    row = db.call("retry_job", job)[0]
    assert row["status"] == "queued" and row["last_error"] is None and row["lease_expiries"] == 0
    assert db.call("retry_job", job)[0]["status"] == "queued"  # idempotent while queued
    db.call("cancel_job", job)
    assert db.call("retry_job", job)[0]["status"] == "queued"
    lease2 = uuid.uuid4()
    assert db.call("claim_job", "w1", lease2)[0]["attempt"] == 2
    db.call("finish_job", job, lease2, "completed", None, None, None, None)
    with pytest.raises(CloudError) as exc:
        db.call("retry_job", job)
    assert exc.value.code == "NC037"


def test_start_on_a_failed_job_retries_it(cloud):  # noqa: F811
    job_id = create_job(cloud)
    upload_images(cloud, job_id, {f"{c}.jpg": jpeg(4000, i) for i, c in enumerate("abcdef")})
    assert cloud.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers()).status_code == 200
    claim = cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers()).json()
    cloud.post(f"/api/worker/v1/jobs/{job_id}/finish", json={"lease_token": claim["lease_token"], "outcome": "failed",
               "error": "Mesh generation failed"}, headers=worker_headers())
    assert cloud.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()["status"] == "failed"
    started = cloud.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers()).json()
    assert started["stopped_reason"] == "queued" and "again" in started["logs"][0]
    assert cloud.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()["status"] == "queued"


def test_job_view_flags_a_job_waiting_for_its_worker(cloud):  # noqa: F811
    job_id = create_job(cloud)
    upload_images(cloud, job_id, {f"{c}.jpg": jpeg(4000, i) for i, c in enumerate("abcdef")})
    cloud.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers())
    cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers())
    running = cloud.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()["cloud"]
    assert running["waiting_for_worker"] is False and running["lease_expires_at"] is not None
    cloud.owner_conn.execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second'")
    Reconciler(cloud.db, cloud.store).run_once()
    waiting = cloud.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()
    assert waiting["status"] == "queued" and waiting["cloud"]["waiting_for_worker"] is True
    assert waiting["cloud"]["worker_disconnects"] == 1


# ----------------------------------------------------------------------------- worker status
def test_worker_status_online_and_offline(cloud):  # noqa: F811
    assert cloud.get("/api/cloud/worker", headers=owner_headers()).json()["online"] is False
    cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers())
    state = cloud.get("/api/cloud/worker", headers=owner_headers()).json()
    assert state["online"] is True and state["last_seen"] is not None
    cloud.owner_conn.execute("UPDATE neuralcanvas.worker_status SET last_seen = now() - interval '10 minutes'")
    assert cloud.get("/api/cloud/worker", headers=owner_headers()).json()["online"] is False
    assert cloud.get("/api/cloud/worker").status_code == 401


def test_heartbeat_keeps_a_busy_worker_online(env, tmp_path):
    db, store, owner = env
    db.call("worker_seen", "w1", "1.0.0", None)
    job, lease = run_job(db, store, owner, tmp_path)
    owner.execute("UPDATE neuralcanvas.worker_status SET last_seen = now() - interval '10 minutes'")
    db.call("heartbeat", job, lease, None, None)
    fresh = owner.execute("SELECT last_seen > now() - interval '1 minute' FROM neuralcanvas.worker_status").fetchone()[0]
    assert fresh

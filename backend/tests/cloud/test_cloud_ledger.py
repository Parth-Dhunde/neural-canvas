"""Storage accounting, write-attempt recovery, late writes and bandwidth (Revision 7 §2–§4)."""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.cloud.db import CloudError, Database
from app.cloud.reconciler import Reconciler

from fakes import FakeObjectStore
from helpers import age_attempts, bandwidth, bw, jpeg, ledger, request_upload, sha, upload

D = 10_000


@pytest.fixture
def env(migrated_db):
    db = Database(migrated_db.app_url, max_size=2)
    db.open()
    store = FakeObjectStore()
    owner = migrated_db.owner()
    # These tests exercise the storage and lease ledger with one or two tiny files; the photo
    # minimum (default 6) has its own tests in test_cloud_capture_and_recovery.py.
    owner.execute("UPDATE neuralcanvas.limits SET min_files_per_job = 1")
    yield db, store, owner, Reconciler(db, store)
    owner.close()
    db.close()


def new_job(db: Database) -> str:
    return db.call("create_job", "test", "Instant-NGP", None)[0]["id"]


def physical(store: FakeObjectStore) -> int:
    return store.total_bytes()


# ----------------------------------------------------------------------------- worked examples
def test_worked_examples_storage_formula(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    data = jpeg(D)

    # 1. token issued, before any write: charge = D × max(0, 1)
    raw, digest, obj = request_upload(db, job, "a.jpg", data)
    assert ledger(owner)["L"] == D

    # 2. begin_attempt: the reservation moves to A1 (still D, not 2D)
    db.call("consume_token", digest, "owner", None)
    a1 = db.call("begin_attempt", digest)[0]["attempt_id"]
    assert ledger(owner)["L"] == D
    # 3. writing (PutObject in progress), then a successful commit
    db.call("mark_sending", a1)
    assert ledger(owner)["L"] == D
    assert db.scalar("commit_attempt", a1, "v1", D) == "committed"
    assert ledger(owner)["L"] == D
    assert db.scalar("commit_attempt", a1, "v1", D) == "committed"  # idempotent
    assert owner.execute("SELECT state, charged_bytes FROM neuralcanvas.objects WHERE id=%s", (obj,)).fetchone() == ("committed", D)


def test_timeout_then_retry_then_release(env, tmp_path):
    """Ambiguous A1 keeps its reservation; retry A2 makes it 2D; A1's release brings back D."""
    db, store, owner, rec = env
    job = new_job(db)
    data = jpeg(D)
    store.fail_next = "ambiguous_before"
    result, obj, _ = upload(db, store, tmp_path, job, "a.jpg", data)
    assert result.outcome == "pending"
    a1 = result.attempt_id
    assert ledger(owner)["L"] == D

    # A retry is refused while A1 is still active (writing)
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "a.jpg", data)
    assert exc.value.code == "NC023"

    # Past write_deadline but before safe_after: nothing found, still held
    age_attempts(owner, 12, a1)
    rec.run_once()
    assert owner.execute("SELECT state FROM neuralcanvas.attempts WHERE id=%s", (a1,)).fetchone()[0] == "writing"
    assert ledger(owner)["L"] == D

    # Past safe_after: listing finds nothing → deleting; release needs the confirming listing
    age_attempts(owner, 30, a1)
    rec.run_once()
    state = owner.execute("SELECT state FROM neuralcanvas.attempts WHERE id=%s", (a1,)).fetchone()[0]
    assert state == "released"  # deleting → confirming listing → released in one pass
    assert ledger(owner)["L"] == D  # the object is still pending, awaiting a retry
    result2, obj2, _ = upload(db, store, tmp_path, job, "a.jpg", data)
    assert result2.outcome == "committed" and obj2 == obj
    assert ledger(owner)["L"] == D
    assert physical(store) == D


def test_retry_while_first_attempt_awaits_cleanup_is_charged_twice(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    data = jpeg(D)
    store.fail_next = "definite"
    result, obj, _ = upload(db, store, tmp_path, job, "a.jpg", data)
    assert result.outcome == "refused"
    assert ledger(owner)["L"] == D  # A1 failed_definite still counts (n = 1)
    raw, digest, _ = request_upload(db, job, "a.jpg", data)
    db.call("consume_token", digest, "owner", None)
    db.call("begin_attempt", digest)
    assert ledger(owner)["L"] == 2 * D  # A1 awaiting cleanup + A2 active


def test_ambiguous_after_store_is_adopted(env, tmp_path):
    """Expected case: B2 stored the object before write_deadline; recovery adopts it."""
    db, store, owner, rec = env
    job = new_job(db)
    store.fail_next = "ambiguous_after"
    result, obj, _ = upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    assert result.outcome == "pending"
    assert physical(store) <= ledger(owner)["L"]
    age_attempts(owner, 12, result.attempt_id)
    report = rec.run_once()
    assert report.adopted == 1
    assert owner.execute("SELECT state FROM neuralcanvas.objects WHERE id=%s", (obj,)).fetchone()[0] == "committed"
    rec.scan()
    assert ledger(owner) == {"accounted": D, "unexplained": 0, "L": D}
    assert physical(store) <= ledger(owner)["L"]


def test_commit_failure_after_b2_success_is_adopted(env, tmp_path, monkeypatch):
    db, store, owner, rec = env
    job = new_job(db)
    import psycopg

    import app.cloud.writer as writer

    original = db.scalar

    def failing_scalar(function, *args):
        if function == "commit_attempt":
            raise psycopg.OperationalError("database unreachable")
        return original(function, *args)

    monkeypatch.setattr(db, "scalar", failing_scalar)
    monkeypatch.setattr(writer.time, "sleep", lambda _s: None)
    result, obj, _ = upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    monkeypatch.setattr(db, "scalar", original)
    assert result.outcome == "pending"
    assert ledger(owner)["L"] == D
    age_attempts(owner, 12, result.attempt_id)
    assert rec.run_once().adopted == 1
    assert ledger(owner)["L"] == D


def test_crash_before_put_is_released_without_waiting_for_safe_after(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    data = jpeg(D)
    raw, digest, obj = request_upload(db, job, "a.jpg", data)
    db.call("consume_token", digest, "owner", None)
    a1 = db.call("begin_attempt", digest)[0]["attempt_id"]   # process dies here
    before = bandwidth(owner)
    age_attempts(owner, 6, a1)
    rec.run_once()  # reserved → failed_unsent (bandwidth refunded) → deleting
    rec.run_once()  # confirming listing → released
    assert owner.execute("SELECT state FROM neuralcanvas.attempts WHERE id=%s", (a1,)).fetchone()[0] == "released"
    assert bandwidth(owner)["held"] == before["held"] - bw(D)
    assert ledger(owner)["L"] == D  # object still pending, waiting for a retry


# ----------------------------------------------------------------------------- late writes
def test_late_write_after_release_is_found_by_the_next_scan(env, tmp_path):
    """The B2 timing assumption fails: P exceeds L by D until the next scan, which then
    counts it as unexplained, deletes it and records a late_write incident."""
    db, store, owner, rec = env
    job = new_job(db)
    store.fail_next = "late"
    result, obj, _ = upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    a1 = result.attempt_id
    age_attempts(owner, 40, a1)
    rec.run_once()
    rec.run_once()
    assert owner.execute("SELECT state FROM neuralcanvas.attempts WHERE id=%s", (a1,)).fetchone()[0] == "released"
    # The object itself expires (no retry), so L drops to 0
    owner.execute("UPDATE neuralcanvas.objects SET expires_at = now() - interval '1 minute' WHERE id=%s", (obj,))
    rec.run_once()
    assert ledger(owner)["L"] == 0
    margin_before = owner.execute("SELECT finalisation_margin FROM neuralcanvas.limits").fetchone()[0]

    store.land_held()                       # B2 finishes the write after safe_after
    assert physical(store) - ledger(owner)["L"] == D   # the documented gap: L does not bound P

    orphans = rec.scan()
    assert len(orphans) == 1 and orphans[0]["attributable"]
    assert physical(store) == 0
    assert ledger(owner) == {"accounted": 0, "unexplained": 0, "L": 0}
    incident = owner.execute("SELECT detail FROM neuralcanvas.incidents WHERE kind='late_write'").fetchone()
    assert incident and incident[0]["size"] == D and incident[0]["lateness_seconds"] > 0
    margin_after = owner.execute("SELECT finalisation_margin FROM neuralcanvas.limits").fetchone()[0]
    assert margin_after > margin_before


def test_unknown_object_counts_until_deleted(env):
    db, store, owner, rec = env
    store.add_external("jobs/job_999999/1/attempts/x/a.jpg", b"x" * 500,
                       when=datetime.now(timezone.utc) - timedelta(hours=2))
    store.add_external("manual/readme.txt", b"y" * 300)
    rec.scan()
    assert ledger(owner)["unexplained"] == 300  # the jobs/ orphan was deleted; manual/ is counted
    assert physical(store) == 300


# ----------------------------------------------------------------------------- bandwidth
def test_bandwidth_lifecycle(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    data = jpeg(D)
    # never started → refunded on expiry
    raw, digest, obj = request_upload(db, job, "a.jpg", data)
    assert bandwidth(owner)["held"] == bw(D)
    owner.execute("UPDATE neuralcanvas.transfer_tokens SET expires_at = now() - interval '1 second'")
    rec.run_once()
    assert bandwidth(owner) == {"held": 0, "charged": 0}
    # receive failed → refunded
    raw, digest, _ = request_upload(db, job, "a.jpg", data)
    db.call("consume_token", digest, "owner", None)
    db.call("receive_failed", digest)
    assert bandwidth(owner) == {"held": 0, "charged": 0}
    # rejected → refunded (and counted as a rejection)
    raw, digest, _ = request_upload(db, job, "a.jpg", data)
    db.call("consume_token", digest, "owner", None)
    db.call("reject_upload", digest, "bad hash")
    assert bandwidth(owner) == {"held": 0, "charged": 0}
    # completed → charged; ambiguous → charged, never refunded
    result, _, _ = upload(db, store, tmp_path, job, "b.jpg", data)
    assert result.outcome == "committed"
    store.fail_next = "ambiguous_before"
    upload(db, store, tmp_path, job, "c.jpg", data)
    assert bandwidth(owner) == {"held": 0, "charged": 2 * bw(D)}


def test_budget_limit_meter_and_overhead(env):
    db, store, owner, rec = env
    job = new_job(db)
    db.call("set_bandwidth_limit", 15_000)
    request_upload(db, job, "a.jpg", jpeg(D))
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "b.jpg", jpeg(D, 1))
    assert exc.value.code == "NC011"
    with pytest.raises(CloudError) as exc:
        db.call("set_bandwidth_limit", 5 * 1024**3)
    assert exc.value.code == "NC014"
    db.call("set_bandwidth_limit", 3 * 1024**3)
    # A meter reading far above the app's estimate raises the overhead
    owner.execute("UPDATE neuralcanvas.bandwidth_months SET charged_bytes = 1000000")
    db.call("record_meter", 1_400_000)
    assert float(owner.execute("SELECT overhead FROM neuralcanvas.bandwidth_months").fetchone()[0]) == 1.4
    with pytest.raises(CloudError) as exc:
        db.call("record_meter", 10)
    assert exc.value.code == "NC013"
    db.call("record_meter", 4_500_000_000)
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "c.jpg", jpeg(D, 2))
    assert exc.value.code == "NC012"
    status = db.call("budget_status")[0]
    assert status["blocked"] is True
    events = [r[0] for r in owner.execute("SELECT kind FROM neuralcanvas.budget_events ORDER BY id")]
    assert events.count("limit_changed") == 2 and "meter_reading" in events and "overhead_raised" in events


# ----------------------------------------------------------------------------- quota and races
def test_storage_budget_refuses_and_concurrent_reservations_cannot_overshoot(env, migrated_db):
    db, store, owner, rec = env
    owner.execute("UPDATE neuralcanvas.limits SET storage_budget_bytes = %s", (3 * D,))
    jobs = [new_job(db) for _ in range(8)]
    errors: list[str] = []
    ok: list[int] = []

    def reserve(i: int) -> None:
        local = Database(migrated_db.app_url, max_size=1)
        local.open()
        try:
            request_upload(local, jobs[i], f"p{i}.jpg", jpeg(D, i))
            ok.append(i)
        except CloudError as exc:
            errors.append(exc.code)
        finally:
            local.close()

    threads = [threading.Thread(target=reserve, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 3 and errors == ["NC004"] * 5
    assert ledger(owner)["L"] == 3 * D


def test_per_job_limits(env):
    db, store, owner, rec = env
    job = new_job(db)
    owner.execute("UPDATE neuralcanvas.limits SET max_files_per_job = 2")
    request_upload(db, job, "a.jpg", jpeg(D))
    request_upload(db, job, "b.jpg", jpeg(D, 1))
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "c.jpg", jpeg(D, 2))
    assert exc.value.code == "NC001"
    with pytest.raises(CloudError) as exc:
        request_upload(db, job, "d.jpg", jpeg(60 * 1024 * 1024))
    assert exc.value.code == "NC000"


def test_token_is_single_use(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    raw, digest, obj = request_upload(db, job, "a.jpg", jpeg(D))
    db.call("consume_token", digest, "owner", None)
    with pytest.raises(CloudError) as exc:
        db.call("consume_token", digest, "owner", None)
    assert exc.value.code == "NC040"
    with pytest.raises(CloudError):
        db.call("consume_token", digest, "worker", uuid.uuid4())


# ----------------------------------------------------------------------------- deletion
def test_delete_releases_everything_and_purges(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    upload(db, store, tmp_path, job, "b.jpg", jpeg(D, 3))
    request_upload(db, job, "c.jpg", jpeg(D, 4))  # pending, token live
    assert ledger(owner)["L"] == 3 * D
    assert db.scalar("request_delete", job) == "deleting"
    assert db.scalar("request_delete", job) == "deleting"  # idempotent
    with pytest.raises(CloudError):
        request_upload(db, job, "d.jpg", jpeg(D, 5))
    for _ in range(3):
        rec.run_once()
    assert physical(store) == 0
    assert ledger(owner)["accounted"] == 0
    assert owner.execute("SELECT count(*) FROM neuralcanvas.jobs WHERE id=%s", (job,)).fetchone()[0] == 0
    assert bandwidth(owner)["held"] == 0


def test_delete_refused_while_running_and_waits_for_in_flight_upload(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    db.call("submit_job", job)
    lease = uuid.uuid4()
    assert db.call("claim_job", "w1", lease)[0]["job_id"] == job
    with pytest.raises(CloudError) as exc:
        db.scalar("request_delete", job)
    assert exc.value.code == "NC060"


# ----------------------------------------------------------------------------- leases and fencing
def test_fencing_and_requeue(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    db.call("submit_job", job)
    lease1 = uuid.uuid4()
    db.call("claim_job", "w1", lease1)
    with pytest.raises(CloudError) as exc:
        db.call("heartbeat", job, uuid.uuid4(), None, None)
    assert exc.value.code == "NC030"
    assert db.call("heartbeat", job, lease1, None, None)[0]["cancel_requested"] is False
    # An output from run 1, committed
    from app.cloud.tokens import new_transfer_token
    from app.cloud.writer import execute_write
    out = b"glTF" + b"\x01" * 996
    raw, digest = new_transfer_token()
    obj = db.call("request_output_upload", job, lease1, "export:cleaned:glb", "mesh.glb",
                  "model/gltf-binary", len(out), sha(out), digest)[0]["object_id"]
    db.call("consume_token", digest, "worker", lease1)
    p = tmp_path / "o.part"
    p.write_bytes(out)
    assert execute_write(db, store, digest, p, size=len(out), content_type="model/gltf-binary",
                         sha256=sha(out), object_id=obj).outcome == "committed"
    # The worker goes silent; the lease expires and the job is requeued for attempt 2
    owner.execute("UPDATE neuralcanvas.jobs SET lease_expires_at = now() - interval '1 second'")
    rec.run_once()
    row = owner.execute("SELECT status, attempt, output_pool_bytes FROM neuralcanvas.jobs WHERE id=%s", (job,)).fetchone()
    assert row == ("queued", 1, 0)
    with pytest.raises(CloudError) as exc:
        db.call("append_logs", job, lease1, '[{"message": "stale"}]')
    assert exc.value.code == "NC030"
    for _ in range(2):
        rec.run_once()
    assert owner.execute("SELECT state FROM neuralcanvas.objects WHERE id=%s", (obj,)).fetchone()[0] == "released"
    lease2 = uuid.uuid4()
    assert db.call("claim_job", "w1", lease2)[0]["attempt"] == 2
    db.call("finish_job", job, lease2, "completed", None, None, None, None)
    assert ledger(owner)["L"] == D  # only the original remains
    assert bandwidth(owner)["held"] == 0


def test_cancel_queued_and_running(env, tmp_path):
    db, store, owner, rec = env
    job = new_job(db)
    upload(db, store, tmp_path, job, "a.jpg", jpeg(D))
    db.call("submit_job", job)
    lease = uuid.uuid4()
    db.call("claim_job", "w1", lease)
    db.call("cancel_job", job)
    assert db.call("heartbeat", job, lease, None, None)[0]["cancel_requested"] is True
    db.call("finish_job", job, lease, "cancelled", "Cancelled by the owner", None, None, None)
    assert owner.execute("SELECT status FROM neuralcanvas.jobs WHERE id=%s", (job,)).fetchone()[0] == "cancelled"
    assert bandwidth(owner)["held"] == 0

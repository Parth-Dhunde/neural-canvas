"""Unfinished original uploads: visible in the job view, block the start, and recover by retry.

Reproduces production job_000004 (2026-12-11): 120 files registered, 118 committed, and two
B2 writes with an uncertain outcome (HTTP 202). The reconciler found nothing in B2 and
released both attempts, but the two file records stay ``pending`` until they are retried or
expire, so ``submit_job`` refuses the job (NC034) while the dashboard said "ready".
"""

from __future__ import annotations

import pytest

from app.cloud import views
from app.cloud.db import CloudError
from app.cloud.reconciler import Reconciler

from helpers import age_attempts, jpeg, sha
from test_cloud_api import ORIGIN, cloud, create_job, owner_headers, upload_images  # noqa: F401 (fixture)

STUCK = ("r_80.png", "r_87.png")


def _files(names) -> dict[str, bytes]:
    return {name: jpeg(800 + 7 * i, i + 1) for i, name in enumerate(names)}


def _grant(client, job_id: str, name: str, data: bytes) -> dict:
    spec = {"name": name, "size": len(data), "sha256": sha(data), "content_type": "image/jpeg"}
    response = client.post(f"/api/cloud/jobs/{job_id}/uploads", json={"files": [spec]}, headers=owner_headers())
    assert response.status_code == 200, response.text
    return response.json()["uploads"][0]


def _send(client, token: str, data: bytes):
    return client.post("/api/transfer/upload", content=data,
                       headers={"Authorization": f"Bearer {token}", "Origin": ORIGIN})


def _uncertain_upload(client, job_id: str, name: str, data: bytes, mode: str = "ambiguous_before") -> int:
    """One upload whose B2 outcome is unknown: the API answers 202 and leaves it pending."""
    grant = _grant(client, job_id, name, data)
    assert grant["status"] == "ready"
    client.store.fail_next = mode
    response = _send(client, grant["token"], data)
    assert response.status_code == 202 and response.json()["status"] == "pending", response.text
    return grant["object_id"]


def _job(client, job_id: str) -> dict:
    return client.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()


def _start(client, job_id: str):
    return client.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers())


def _attempt_states(client, object_id: int) -> list[str]:
    rows = client.owner_conn.execute(
        "SELECT state FROM neuralcanvas.attempts WHERE object_id = %s ORDER BY created_at", (object_id,)
    ).fetchall()
    return [row[0] for row in rows]


@pytest.fixture
def job_000004(cloud):  # noqa: F811 (pytest fixture injection)
    """118 committed originals and two uncertain writes (r_80.png, r_87.png), as in production."""
    job_id = create_job(cloud)
    names = [f"r_{n}.png" for n in range(80, 200)]
    files = _files(names)
    committed = [(name, data) for name, data in files.items() if name not in STUCK]
    for start in range(0, len(committed), 50):  # the grant route takes at most 100 files per call
        for result in upload_images(cloud, job_id, dict(committed[start:start + 50])):
            assert result["status"] == 201, result
    stuck_ids = {name: _uncertain_upload(cloud, job_id, name, files[name]) for name in STUCK}
    return cloud, job_id, files, stuck_ids


def test_job_view_reports_unfinished_uploads_and_keeps_upload_incomplete(job_000004) -> None:
    cloud, job_id, _files_, _ids = job_000004
    job = _job(cloud, job_id)
    assert job["image_count"] == 118
    assert job["uploads_unfinished"] == {"count": 2, "files": list(STUCK), "truncated": False}
    upload = job["stages"][0]
    assert upload["id"] == 1 and upload["status"] == "waiting" and upload["progress"] == 98

    pipeline = cloud.get(f"/api/jobs/{job_id}/pipeline", headers=owner_headers()).json()
    assert pipeline["stages"][0]["status"] == "waiting" and pipeline["stages"][0]["progress"] == 98

    listed = next(j for j in cloud.get("/api/jobs", headers=owner_headers()).json()["jobs"] if j["id"] == job_id)
    assert listed["uploads_unfinished"]["count"] == 2 and listed["stages"][0]["status"] == "waiting"

    # The per-file states the uploader polls agree.
    states = cloud.get(f"/api/cloud/jobs/{job_id}/uploads", headers=owner_headers()).json()["files"]
    assert sorted(f["name"] for f in states if f["state"] == "pending") == list(STUCK)


def test_start_is_refused_with_the_file_names_while_uploads_are_unfinished(job_000004) -> None:
    cloud, job_id, _files_, _ids = job_000004
    response = _start(cloud, job_id)
    assert response.status_code == 409
    assert response.json()["detail"] == (
        "2 uploads unfinished: r_80.png, r_87.png. Retry these files (upload the same files again), "
        "or wait for them to expire, before starting reconstruction."
    )
    # The database enforces the same rule on its own (NC034), with the clearer message.
    with pytest.raises(CloudError) as excinfo:
        cloud.db.call("submit_job", job_id)
    assert excinfo.value.code == "NC034" and excinfo.value.status == 409
    assert "Retry those files" in excinfo.value.message and "expire" in excinfo.value.message
    assert _job(cloud, job_id)["status"] == "waiting"


def test_retry_after_the_reconciler_finds_nothing_recovers_the_same_files(job_000004) -> None:
    cloud, job_id, files, stuck_ids = job_000004
    usage_before = cloud.get("/api/cloud/usage", headers=owner_headers()).json()["storage"]["logical_bytes"]

    # While the uncertain write is unresolved, a retry is refused (it could still land in B2).
    early = _grant(cloud, job_id, "r_80.png", files["r_80.png"])
    assert early["status"] == "error" and early["code"] == "NC023"

    # After safe_after the reconciler confirms nothing reached B2 and releases the attempts;
    # the file records stay pending, so the job still cannot start.
    age_attempts(cloud.owner_conn, 30)
    Reconciler(cloud.db, cloud.store).run_once()
    for object_id in stuck_ids.values():
        assert _attempt_states(cloud, object_id) == ["released"]
    assert _job(cloud, job_id)["uploads_unfinished"]["count"] == 2
    assert _start(cloud, job_id).status_code == 409

    # A different file under the same name is refused: identity is size + checksum.
    other = _grant(cloud, job_id, "r_87.png", files["r_87.png"] + b"x")
    assert other["status"] == "error" and other["code"] == "NC022"

    # Retrying the same files reuses the same records and gets fresh tokens.
    for name in STUCK:
        grant = _grant(cloud, job_id, name, files[name])
        assert grant["status"] == "ready" and grant["object_id"] == stuck_ids[name]
        response = _send(cloud, grant["token"], files[name])
        assert response.status_code == 201 and response.json()["status"] == "committed", response.text
    tokens = cloud.owner_conn.execute(
        "SELECT display_name, tokens_issued FROM neuralcanvas.objects WHERE id = ANY(%s) ORDER BY display_name",
        (list(stuck_ids.values()),),
    ).fetchall()
    assert [t[1] for t in tokens] == [2, 2]  # the third token per file is still spare

    job = _job(cloud, job_id)
    assert job["image_count"] == 120 and job["uploads_unfinished"]["count"] == 0
    assert job["stages"][0]["status"] == "completed"
    # Storage is charged once per committed file: the released attempts cost nothing.
    usage = cloud.get("/api/cloud/usage", headers=owner_headers()).json()["storage"]["logical_bytes"]
    assert usage == sum(map(len, files.values()))
    assert usage_before == usage  # pending files were already reserved at their declared size
    assert _start(cloud, job_id).json()["stopped_reason"] == "queued"


def test_start_succeeds_once_unfinished_uploads_have_safely_expired(cloud) -> None:  # noqa: F811
    job_id = create_job(cloud)
    files = _files([f"img_{i}.png" for i in range(7)])
    stuck = "img_6.png"
    for result in upload_images(cloud, job_id, {n: d for n, d in files.items() if n != stuck}):
        assert result["status"] == 201
    object_id = _uncertain_upload(cloud, job_id, stuck, files[stuck])
    assert _start(cloud, job_id).status_code == 409

    age_attempts(cloud.owner_conn, 30)
    reconciler = Reconciler(cloud.db, cloud.store)  # one holder: it keeps the maintenance lease
    reconciler.run_once()  # nothing in B2: the attempt is released
    cloud.owner_conn.execute(
        "UPDATE neuralcanvas.objects SET expires_at = now() - interval '1 minute' WHERE id = %s", (object_id,)
    )
    reconciler.run_once()  # the record expires (pending -> released)
    state = cloud.owner_conn.execute(
        "SELECT state, release_reason FROM neuralcanvas.objects WHERE id = %s", (object_id,)
    ).fetchone()
    assert state == ("released", "expired")
    job = _job(cloud, job_id)
    assert job["uploads_unfinished"]["count"] == 0 and job["image_count"] == 6
    assert job["stages"][0]["status"] == "completed"
    assert _start(cloud, job_id).json()["stopped_reason"] == "queued"


def test_uncertain_write_that_did_reach_b2_is_adopted_without_a_retry(cloud) -> None:  # noqa: F811
    job_id = create_job(cloud)
    files = _files([f"img_{i}.png" for i in range(6)])
    for result in upload_images(cloud, job_id, {n: d for n, d in files.items() if n != "img_5.png"}):
        assert result["status"] == 201
    _uncertain_upload(cloud, job_id, "img_5.png", files["img_5.png"], mode="ambiguous_after")
    assert _job(cloud, job_id)["uploads_unfinished"]["files"] == ["img_5.png"]

    age_attempts(cloud.owner_conn, 15)  # past the write deadline
    Reconciler(cloud.db, cloud.store).run_once()
    job = _job(cloud, job_id)
    assert job["uploads_unfinished"]["count"] == 0 and job["image_count"] == 6
    assert _start(cloud, job_id).json()["stopped_reason"] == "queued"


# ---------------------------------------------------------------- views (pure)


def _row(**over) -> dict:
    return {"id": "job_000004", "name": "x", "engine": "Instant-NGP", "status": "waiting",
            "created_at": None, "job_view": None, **over}


def test_view_without_unfinished_uploads_is_unchanged() -> None:
    job = views.job_response(_row(), ["a.png"] * 6)
    assert job["stages"][0]["status"] == "completed" and job["stages"][0]["progress"] == 100
    assert job["uploads_unfinished"] == {"count": 0, "files": [], "truncated": False}
    assert views.pipeline_response(_row(), True)["stages"][0]["status"] == "completed"


def test_view_marks_upload_incomplete_even_over_a_stored_job_view() -> None:
    stored = {"stages": [{"id": 1, "name": "Upload", "status": "completed", "progress": 100,
                          "started_at": None, "completed_at": "t"},
                         {"id": 2, "name": "Background Removal", "status": "waiting", "progress": 0,
                          "started_at": None, "completed_at": None}]}
    job = views.job_response(_row(job_view=stored), ["a.png"], ["b.png"])
    assert job["stages"][0] == {"id": 1, "name": "Upload", "status": "waiting", "progress": 50,
                                "started_at": None, "completed_at": None}
    assert job["stages"][1]["status"] == "waiting"
    assert stored["stages"][0]["status"] == "completed"  # the stored row is not mutated
    assert views.job_response(_row(), [], ["b.png"])["stages"][0]["progress"] == 0
    assert views.job_response(_row(), [], ["b.png"])["progress"] == 0


def test_unfinished_names_are_capped_but_counted_exactly() -> None:
    names = [f"f{i:03d}.png" for i in range(60)]
    summary = views.unfinished_uploads(names)
    assert summary["count"] == 60 and len(summary["files"]) == views.MAX_UNFINISHED_NAMES and summary["truncated"]
    assert views.unfinished_message(names).startswith("60 uploads unfinished: f000.png, f001.png, f002.png, "
                                                      "f003.png, f004.png and 55 more. Retry these files")
    assert views.unfinished_message(["one.png"]) == (
        "1 upload unfinished: one.png. Retry this file (upload the same file again), or wait for it "
        "to expire, before starting reconstruction."
    )

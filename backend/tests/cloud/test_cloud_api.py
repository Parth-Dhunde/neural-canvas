"""Cloud API end to end with the real database, a fake object store and TestClient."""

from __future__ import annotations

import copy
import hashlib
import uuid

import pytest
from fastapi.testclient import TestClient

from app.cloud import CODE_VERSION
from app.cloud.db import Database
from app.cloud.main import create_cloud_app
from app.cloud.reconciler import Reconciler
from app.cloud.settings import CloudSettings

from fakes import FakeObjectStore
from helpers import jpeg, sha

OWNER = "owner-token-for-tests-only-0123456789"
WORKER = "worker-token-for-tests-only-0123456789"
ORIGIN = "https://neuralcanvas-test.vercel.app"


def _settings(tmp_path, app_url: str) -> CloudSettings:
    return CloudSettings(
        CLOUD_MODE="1", DATABASE_URL=app_url, B2_ENDPOINT="https://s3.example.invalid", B2_REGION="test",
        B2_BUCKET="test", B2_KEY_ID="test", B2_APPLICATION_KEY="test",
        OWNER_TOKEN_SHA256=hashlib.sha256(OWNER.encode()).hexdigest(),
        WORKER_TOKEN_SHA256=hashlib.sha256(WORKER.encode()).hexdigest(),
        TRANSFER_ALLOWED_ORIGIN=ORIGIN, TRANSFER_TMP_DIR=str(tmp_path / "transfer"),
    )


@pytest.fixture
def cloud(migrated_db, tmp_path):
    store = FakeObjectStore()
    settings = _settings(tmp_path, migrated_db.app_url)
    db = Database(migrated_db.app_url, max_size=3)
    app = create_cloud_app(settings, db=db, store=store, background=False)
    with TestClient(app.state.byte_counter) as client:
        client.store = store
        client.db = db
        client.app_ref = app
        client.owner_conn = migrated_db.owner()
        yield client
        client.owner_conn.close()


def owner_headers() -> dict:
    return {"Authorization": f"Bearer {OWNER}"}


def worker_headers() -> dict:
    return {"Authorization": f"Bearer {WORKER}", "X-NC-Worker-Version": CODE_VERSION}


def create_job(client) -> str:
    response = client.post("/api/jobs", json={"name": "Mug", "engine": "Instant-NGP"}, headers=owner_headers())
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload_images(client, job_id: str, files: dict[str, bytes]) -> list[dict]:
    specs = [{"name": n, "size": len(d), "sha256": sha(d), "content_type": "image/jpeg"} for n, d in files.items()]
    response = client.post(f"/api/cloud/jobs/{job_id}/uploads", json={"files": specs}, headers=owner_headers())
    assert response.status_code == 200, response.text
    results = []
    for item in response.json()["uploads"]:
        assert item["status"] == "ready", item
        r = client.post("/api/transfer/upload", content=files[item["name"]],
                        headers={"Authorization": f"Bearer {item['token']}", "Origin": ORIGIN})
        results.append({"name": item["name"], "status": r.status_code, "body": r.json(), "token": item["token"]})
    return results


def test_health_needs_no_auth_and_owner_routes_do(cloud):
    assert cloud.get("/health").json() == {"status": "ok"}
    assert cloud.get("/api/jobs").status_code == 401
    assert cloud.get("/api/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_token_route_matrix(cloud):
    """The worker token reaches no owner route and the owner token no worker route."""
    app = cloud.app_ref
    for route in app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        concrete = path.replace("{job_id}", "job_000001").replace("{stage_id}", "1").replace(
            "{source}", "original").replace("{filename}", "a.jpg").replace("{variant}", "cleaned").replace("{fmt}", "glb")
        for method in methods - {"HEAD"}:
            if path.startswith("/api/worker/"):
                r = cloud.request(method, concrete, headers={"Authorization": f"Bearer {OWNER}",
                                                              "X-NC-Worker-Version": CODE_VERSION}, json={})
                assert r.status_code == 401, (method, path)
            elif path.startswith("/api/") and path != "/api/transfer/upload":
                r = cloud.request(method, concrete, headers={"Authorization": f"Bearer {WORKER}"}, json={})
                assert r.status_code == 401, (method, path)


def test_full_cloud_job_flow(cloud, tmp_path):
    job_id = create_job(cloud)
    files = {f"{c}.jpg": jpeg(5000 + 1000 * i, i + 1) for i, c in enumerate("abcdef")}  # the minimum of six
    for result in upload_images(cloud, job_id, files):
        assert result["status"] == 201 and result["body"]["status"] == "committed"
    job = cloud.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()
    assert job["image_count"] == 6 and job["image_filenames"] == sorted(files)
    assert job["stages"][0]["status"] == "completed"

    # An image request redirects to a short-lived, version-pinned B2 URL
    r = cloud.get(f"/api/jobs/{job_id}/images/original/a.jpg", headers=owner_headers(), follow_redirects=False)
    assert r.status_code == 302 and "versionId=" in r.headers["location"] and "ttl=60" in r.headers["location"]

    assert cloud.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers()).json()["stopped_reason"] == "queued"
    assert cloud.post(f"/api/jobs/{job_id}/pipeline/pause", headers=owner_headers()).status_code == 409

    # Worker: hello, claim (inputs are version-pinned presigned GETs), heartbeat, logs
    assert cloud.post("/api/worker/v1/hello", json={"worker_id": "gpu1", "version": CODE_VERSION,
                      "system_view": {"engines": {"workspace": {"found": True}, "instant_ngp": {"installed": True, "ready": True},
                                                  "backend": {"ready": True}}}}, headers=worker_headers()).status_code == 200
    claim = cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers()).json()
    lease = claim["lease_token"]
    assert claim["job_id"] == job_id and len(claim["inputs"]) == 6
    assert all("versionId=" in i["url"] and "ttl=900" in i["url"] for i in claim["inputs"])
    assert cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers()).status_code == 204
    hb = cloud.post(f"/api/worker/v1/jobs/{job_id}/heartbeat", json={"lease_token": lease,
                    "pipeline_view": {"stages": [{"id": 1, "name": "Upload", "status": "completed", "progress": 100, "completed_at": None}],
                                      "execution": {"status": "running", "current_stage_id": 3, "last_error": None}}},
                    headers=worker_headers()).json()
    assert hb["cancel_requested"] is False
    stale = cloud.post(f"/api/worker/v1/jobs/{job_id}/heartbeat", json={"lease_token": str(uuid.uuid4())}, headers=worker_headers())
    assert stale.status_code == 409
    assert cloud.post(f"/api/worker/v1/jobs/{job_id}/logs", json={"lease_token": lease, "entries": [
        {"message": "COLMAP started", "level": "info", "stage_id": 3}, {"message": "done", "level": "ok"}]},
        headers=worker_headers()).json()["appended"] == 2
    logs = cloud.get(f"/api/jobs/{job_id}/logs?after=0", headers=owner_headers()).json()
    assert [e["message"] for e in logs["entries"]] == ["COLMAP started", "done"] and logs["next_after"] == 2
    assert cloud.get(f"/api/jobs/{job_id}/pipeline", headers=owner_headers()).json()["execution"]["status"] == "running"
    assert cloud.delete(f"/api/jobs/{job_id}", headers=owner_headers()).status_code == 409  # running

    # Output upload through the relay, bound to the lease
    glb = b"glTF" + b"\x02" * 2000
    out = cloud.post(f"/api/worker/v1/jobs/{job_id}/outputs", json={"lease_token": lease, "role": "export:cleaned:glb",
                     "name": "mesh.glb", "content_type": "model/gltf-binary", "size": len(glb), "sha256": sha(glb)},
                     headers=worker_headers()).json()
    without_lease = cloud.post("/api/transfer/upload", content=glb, headers={"Authorization": f"Bearer {out['token']}"})
    assert without_lease.status_code == 401  # audience mismatch: needs the lease header
    out = cloud.post(f"/api/worker/v1/jobs/{job_id}/outputs", json={"lease_token": lease, "role": "export:cleaned:glb",
                     "name": "mesh.glb", "content_type": "model/gltf-binary", "size": len(glb), "sha256": sha(glb)},
                     headers=worker_headers()).json()
    r = cloud.post("/api/transfer/upload", content=glb, headers={"Authorization": f"Bearer {out['token']}", "X-NC-Lease": lease})
    assert r.status_code == 201, r.text
    exports_view = {"job_id": job_id, "preferred": "cleaned", "viewer_url": f"/api/jobs/{job_id}/exports/cleaned/glb",
                    "variants": {"cleaned": {"source": "stage6", "complete": False,
                                             "formats": {"glb": {"available": True, "bytes": len(glb), "path": None,
                                                                 "url": f"/api/jobs/{job_id}/exports/cleaned/glb"}}},
                                 "original": {"source": "stage5", "formats": {}, "complete": False}}}
    done = cloud.post(f"/api/worker/v1/jobs/{job_id}/finish", json={"lease_token": lease, "outcome": "completed",
                      "exports_view": exports_view, "job_view": {"status": "completed", "psnr_db": None}}, headers=worker_headers())
    assert done.status_code == 200, done.text

    job = cloud.get(f"/api/jobs/{job_id}", headers=owner_headers()).json()
    assert job["status"] == "completed"
    assert cloud.get(f"/api/jobs/{job_id}/exports", headers=owner_headers()).json()["preferred"] == "cleaned"
    r = cloud.get(f"/api/jobs/{job_id}/exports/cleaned/glb", headers=owner_headers(), follow_redirects=False)
    assert r.status_code == 302 and "versionId=" in r.headers["location"]
    r = cloud.get(f"/api/jobs/{job_id}/mesh", headers=owner_headers(), follow_redirects=False)
    assert r.status_code == 302
    summary = cloud.get("/api/dashboard/summary", headers=owner_headers()).json()
    assert summary["jobs"]["completed_total"] == 1
    usage = cloud.get("/api/cloud/usage", headers=owner_headers()).json()
    assert usage["storage"]["logical_bytes"] == sum(map(len, files.values())) + len(glb)

    # Delete: disappears from the list at once; storage is released by the reconciler
    assert cloud.delete(f"/api/jobs/{job_id}", headers=owner_headers()).status_code == 204
    assert cloud.get("/api/jobs", headers=owner_headers()).json()["total"] == 0
    Reconciler(cloud.db, cloud.store).run_once()
    assert cloud.store.total_bytes() == 0
    assert cloud.get("/api/cloud/usage", headers=owner_headers()).json()["storage"]["logical_bytes"] == 0


def test_rejections_and_capacity(cloud):
    job_id = create_job(cloud)
    data = jpeg(4000, 9)
    spec = {"name": "a.jpg", "size": len(data), "sha256": sha(data), "content_type": "image/jpeg"}
    token = cloud.post(f"/api/cloud/jobs/{job_id}/uploads", json={"files": [spec]}, headers=owner_headers()).json()["uploads"][0]["token"]

    # Transfers at capacity: 503 before the token is consumed
    gate = cloud.app_ref.state.gate
    held = [gate.acquire(10), gate.acquire(10)]
    busy = cloud.post("/api/transfer/upload", content=data, headers={"Authorization": f"Bearer {token}"})
    assert busy.status_code == 503 and busy.headers["retry-after"] == "5"
    for receive_id in held:
        gate.release(receive_id)

    # Wrong content (hash mismatch) → rejected, counted; nothing stored
    bad = jpeg(4000, 10)
    r = cloud.post("/api/transfer/upload", content=bad, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422 and "SHA-256" in r.json()["detail"]
    assert cloud.store.total_bytes() == 0
    assert cloud.owner_conn.execute("SELECT upload_rejections FROM neuralcanvas.jobs WHERE id=%s", (job_id,)).fetchone()[0] == 1
    # The token is single use
    r = cloud.post("/api/transfer/upload", content=data, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    # Wrong type and missing length
    png_named = cloud.post(f"/api/cloud/jobs/{job_id}/uploads", json={"files": [{**spec, "name": "x.gif"}]},
                           headers=owner_headers()).json()["uploads"][0]
    assert png_named["status"] == "error"
    assert list((cloud.app_ref.state.gate.boot_dir).glob("*.part")) == []


def test_cors_preflight_only_for_the_vercel_origin(cloud):
    ok = cloud.options("/api/transfer/upload", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"})
    assert ok.status_code == 204 and ok.headers["access-control-allow-origin"] == ORIGIN
    bad = cloud.options("/api/transfer/upload", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert bad.status_code == 403
    assert "access-control-allow-origin" not in cloud.get("/api/jobs", headers=owner_headers()).headers


def test_budget_admin_routes(cloud):
    status = cloud.get("/api/cloud/budget", headers=owner_headers()).json()
    assert status["limit_bytes"] == int(3.5 * 1024**3) and status["max_limit_bytes"] == 4 * 1024**3
    assert cloud.post("/api/cloud/budget/limit", json={"bytes": 5 * 1024**3}, headers=owner_headers()).status_code == 422
    assert cloud.post("/api/cloud/budget/meter", json={"bytes": 1000}, headers=owner_headers()).json()["meter_bytes"] == 1000
    assert cloud.post("/api/cloud/budget/meter", json={"bytes": 10}, headers=owner_headers()).status_code == 409


def test_worker_version_must_match(cloud):
    r = cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"},
                   headers={"Authorization": f"Bearer {WORKER}", "X-NC-Worker-Version": "0.1.0"})
    assert r.status_code == 426


def test_refuses_to_start_without_cloud_mode(tmp_path):
    from app.cloud.settings import CloudConfigError

    with pytest.raises(CloudConfigError, match="CLOUD_MODE"):
        create_cloud_app(CloudSettings())


# --------------------------------------------------------------------------- export links
def _prod_like_exports_view(job_id: str) -> dict:
    """What the worker really stores (as for production job_000003): strip_paths has turned every
    "/..." string into None, so all urls and viewer_url are null while availability is intact."""
    fmt = lambda size: {"available": True, "bytes": size, "path": None, "url": None}  # noqa: E731
    return {"job_id": job_id, "preferred": "cleaned", "viewer_url": None,
            "variants": {"cleaned": {"source": "stage6", "complete": True, "cleanup_id": "c1", "unavailable_reason": None,
                                     "formats": {"glb": fmt(10), "obj": fmt(20), "ply": fmt(30)}},
                         "original": {"source": "stage5", "complete": True,
                                      "formats": {"glb": fmt(40), "obj": fmt(50), "ply": fmt(60)}}}}


def test_exports_response_builds_api_links_for_stored_null_urls():
    from app.cloud import views

    stored = _prod_like_exports_view("job_000003")
    row = {"id": "job_000003", "exports_view": stored}
    snapshot = copy.deepcopy(stored)
    every = {f"export:{v}:{f}" for v in ("cleaned", "original") for f in ("glb", "obj", "ply")}
    view = views.exports_response(row, every)
    for variant in ("cleaned", "original"):
        for fmt in ("glb", "obj", "ply"):
            entry = view["variants"][variant]["formats"][fmt]
            assert entry["url"] == f"/api/jobs/job_000003/exports/{variant}/{fmt}"
            assert entry["path"] is None and entry["available"] is True
    assert view["preferred"] == "cleaned"
    assert view["viewer_url"] == "/api/jobs/job_000003/exports/cleaned/glb"
    assert stored == snapshot  # the stored record is never modified
    assert views.exports_response(row)["viewer_url"] == view["viewer_url"]  # no storage check given


def test_exports_response_never_fabricates_links():
    from app.cloud import views

    stored = _prod_like_exports_view("job_1")
    stored["variants"]["cleaned"]["formats"]["obj"]["available"] = False
    stored["variants"]["original"]["formats"]["ply"] = {"available": False, "bytes": None, "path": "/home/x/mesh.ply",
                                                        "url": "/api/jobs/job_1/exports/original/ply"}
    stored["variants"]["cleaned"]["formats"]["usdz"] = {"available": True, "url": None}  # no such API route
    committed = {"export:cleaned:glb", "export:cleaned:ply", "export:original:obj"}  # original glb never uploaded
    view = views.exports_response({"id": "job_1", "exports_view": stored}, committed)
    cleaned, original = view["variants"]["cleaned"]["formats"], view["variants"]["original"]["formats"]
    assert cleaned["glb"]["url"] and cleaned["ply"]["url"] and original["obj"]["url"]
    assert cleaned["obj"]["url"] is None          # marked unavailable
    assert original["ply"]["url"] is None and original["ply"]["path"] is None  # unavailable; path hidden
    assert original["glb"]["url"] is None         # available on the workstation but not in storage
    assert cleaned["usdz"]["url"] is None         # not a format the download route serves
    assert view["viewer_url"] == "/api/jobs/job_1/exports/cleaned/glb"
    # Preferred variant without a stored GLB: no viewer link
    stored["preferred"] = "original"
    assert views.exports_response({"id": "job_1", "exports_view": stored}, committed)["viewer_url"] is None
    # No worker view yet: the empty response is unchanged
    empty = views.exports_response({"id": "job_2", "exports_view": None}, set())
    assert empty["viewer_url"] is None and empty["preferred"] is None


def test_completed_job_with_null_urls_is_viewable_through_the_api(cloud):
    job_id = create_job(cloud)
    files = {f"{c}.jpg": jpeg(5000 + 1000 * i, i + 1) for i, c in enumerate("abcdef")}
    for result in upload_images(cloud, job_id, files):
        assert result["status"] == 201
    assert cloud.post(f"/api/jobs/{job_id}/pipeline/start", headers=owner_headers()).status_code == 200
    assert cloud.post("/api/worker/v1/hello", json={"worker_id": "gpu1", "version": CODE_VERSION},
                      headers=worker_headers()).status_code == 200
    lease = cloud.post("/api/worker/v1/claim", json={"worker_id": "gpu1"}, headers=worker_headers()).json()["lease_token"]
    glb = b"glTF" + b"\x02" * 2000
    out = cloud.post(f"/api/worker/v1/jobs/{job_id}/outputs", json={"lease_token": lease, "role": "export:cleaned:glb",
                     "name": "mesh.glb", "content_type": "model/gltf-binary", "size": len(glb), "sha256": sha(glb)},
                     headers=worker_headers()).json()
    r = cloud.post("/api/transfer/upload", content=glb, headers={"Authorization": f"Bearer {out['token']}", "X-NC-Lease": lease})
    assert r.status_code == 201, r.text
    stored = _prod_like_exports_view(job_id)  # exactly what a real worker stores
    done = cloud.post(f"/api/worker/v1/jobs/{job_id}/finish", json={"lease_token": lease, "outcome": "completed",
                      "exports_view": stored, "job_view": {"status": "completed"}}, headers=worker_headers())
    assert done.status_code == 200, done.text

    view = cloud.get(f"/api/jobs/{job_id}/exports", headers=owner_headers()).json()
    assert view["viewer_url"] == f"/api/jobs/{job_id}/exports/cleaned/glb"
    assert view["variants"]["cleaned"]["formats"]["glb"]["url"] == view["viewer_url"]
    # Only the uploaded file gets a link; the others are marked available but are not in storage.
    assert view["variants"]["cleaned"]["formats"]["obj"]["url"] is None
    assert view["variants"]["original"]["formats"]["glb"]["url"] is None
    # The link resolves through the existing authenticated download route.
    r = cloud.get(view["viewer_url"], headers=owner_headers(), follow_redirects=False)
    assert r.status_code == 302 and "versionId=" in r.headers["location"]
    assert cloud.get(view["viewer_url"], follow_redirects=False).status_code == 401  # owner only
    r = cloud.get(f"/api/jobs/{job_id}/exports/original/glb", headers=owner_headers(), follow_redirects=False)
    assert r.status_code == 404
    assert cloud.get(f"/api/jobs/{job_id}/mesh", headers=owner_headers(), follow_redirects=False).status_code == 302

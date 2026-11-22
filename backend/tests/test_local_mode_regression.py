"""Local mode must stay exactly as before cloud mode was added."""

from __future__ import annotations

from app.main import create_app

EXPECTED_LOCAL_ROUTES = {
    ("GET", "/"), ("GET", "/health"), ("GET", "/version"),
    ("POST", "/api/jobs"), ("GET", "/api/jobs"), ("POST", "/api/jobs/bulk-delete"),
    ("DELETE", "/api/jobs/{job_id}"), ("GET", "/api/jobs/{job_id}"),
    ("POST", "/api/jobs/{job_id}/upload"), ("GET", "/api/jobs/{job_id}/preview/{filename}"),
    ("GET", "/api/jobs/{job_id}/pipeline"), ("GET", "/api/jobs/{job_id}/logs"),
    ("POST", "/api/jobs/{job_id}/pipeline/start"), ("POST", "/api/jobs/{job_id}/pipeline/stages/{stage_id}/run"),
    ("POST", "/api/jobs/{job_id}/pipeline/stages/{stage_id}/reset"), ("POST", "/api/jobs/{job_id}/pipeline/pause"),
    ("POST", "/api/jobs/{job_id}/pipeline/resume"), ("POST", "/api/jobs/{job_id}/pipeline/cancel"),
    ("POST", "/api/jobs/{job_id}/pipeline/recover"), ("POST", "/api/jobs/{job_id}/background-removal"),
    ("GET", "/api/jobs/{job_id}/images/{source}/{filename}"), ("GET", "/api/jobs/{job_id}/mesh"),
    ("GET", "/api/jobs/{job_id}/exports"), ("GET", "/api/jobs/{job_id}/exports/{variant}/{fmt}"),
    ("GET", "/api/dashboard/summary"), ("GET", "/api/hardware"), ("GET", "/api/system/engines"),
    ("GET", "/api/system/config"),
}


def test_local_routes_are_unchanged():
    schema = create_app().openapi()
    routes = {(method.upper(), path) for path, item in schema["paths"].items() for method in item}
    assert routes == EXPECTED_LOCAL_ROUTES


def test_local_cors_and_health_unchanged():
    from fastapi.testclient import TestClient

    client = TestClient(create_app())
    assert client.get("/health").json() == {"status": "ok"}
    preflight = client.options("/api/jobs", headers={"Origin": "http://localhost:5173",
                                                     "Access-Control-Request-Method": "GET"})
    assert preflight.headers.get("access-control-allow-origin") in ("*", "http://localhost:5173")

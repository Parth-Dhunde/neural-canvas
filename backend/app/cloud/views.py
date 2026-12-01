"""Build responses in the local API's shapes from cloud rows, so the frontend works unchanged.

Once a worker has picked a job up, it sends views produced by the unchanged local API running
in its own process (``job_view``, ``pipeline_view``, ``exports_view``); these are stored as-is
and overlaid with the authoritative lifecycle fields from the database.
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

STAGES = (
    (1, "Upload"), (2, "Background Removal"), (3, "Camera Estimation"), (4, "Reconstruction"),
    (5, "Mesh Generation"), (6, "Mesh Cleanup"), (7, "Export"),
)
ACTIVE_STATUSES = ("queued", "running", "paused")


def too_few_photos_message(count: int, minimum: int) -> str:
    """The same wording as local mode (app.pipeline.photo_requirements)."""
    have = f"{count} photo" + ("" if count == 1 else "s")
    return (f"This job has {have}; at least {minimum} are needed. Take overlapping photos of the "
            "object from different directions (front, back, both sides, above and below), "
            "not several shots from the same spot.")


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


def base_stages(upload_done: bool) -> list[dict[str, Any]]:
    stages = []
    for stage_id, name in STAGES:
        done = stage_id == 1 and upload_done
        stages.append({
            "id": stage_id, "name": name, "status": "completed" if done else "waiting",
            "progress": 100 if done else 0, "started_at": None, "completed_at": None,
        })
    return stages


def job_response(row: dict, originals: list[str]) -> dict[str, Any]:
    view = dict(row.get("job_view") or {})
    upload_done = bool(originals)
    status = row["status"]
    if not view:
        stages = base_stages(upload_done)
        view = {
            "job_type": "image_to_3d", "progress": round(100 / 7) if upload_done else 0,
            "started_at": None, "completed_at": None, "interrupted": False, "failed_stage": None,
            "stages": stages, "training_duration_seconds": None, "pipeline_duration_seconds": None,
            "training_metrics": None, "psnr_db": None,
            "outputs": {"mesh": False, "cleaned_mesh": False, "exports": {}},
            "camera_estimated_at": None, "transforms_path": None, "registered_image_count": 0,
            "reconstruction_started_at": None, "reconstruction_completed_at": None,
            "snapshot_path": None, "mesh_generated_at": None, "mesh_path": None, "mesh_formats": [],
            "vertex_count": 0, "triangle_count": 0, "mesh_cleanup": None, "exports": None,
        }
    view.update({
        "id": row["id"], "name": row["name"], "engine": row["engine"], "status": status,
        "created_at": _iso(row["created_at"]), "image_count": len(originals),
        "image_filenames": originals, "uploaded_at": _iso(row.get("uploads_locked_at")) or view.get("uploaded_at"),
        "last_error": row.get("last_error") if status in ("failed", "cancelled") or row.get("last_error") else view.get("last_error"),
    })
    if status in ("completed", "failed", "cancelled"):
        view["completed_at"] = _iso(row.get("completed_at")) or view.get("completed_at")
    if status == "queued":
        view["interrupted"] = False
    expiries = int(row.get("lease_expiries") or 0)
    view["cloud"] = {
        "status": status, "attempt": row.get("attempt", 0), "cancel_requested": row.get("cancel_requested_at") is not None,
        "queued_at": _iso(row.get("queued_at")),
        # The run was interrupted because the GPU worker stopped responding; the job is queued
        # again and continues from its completed stages when a worker reconnects.
        "waiting_for_worker": status == "queued" and expiries > 0,
        "worker_disconnects": expiries,
        "lease_expires_at": _iso(row.get("lease_expires_at")) if status == "running" else None,
    }
    return view


def pipeline_response(row: dict, upload_done: bool) -> dict[str, Any]:
    view = row.get("pipeline_view")
    if view:
        result = {"stages": view.get("stages", []), "execution": dict(view.get("execution") or {})}
    else:
        result = {
            "stages": [{k: s[k] for k in ("id", "name", "status", "progress", "completed_at")}
                       for s in base_stages(upload_done)],
            "execution": {"status": "idle", "current_stage_id": None, "last_error": None},
        }
    execution = result["execution"]
    status = row["status"]
    if status != "running" and execution.get("status") in ("running", "paused"):
        execution["status"] = "idle"
    if status in ("failed", "cancelled") and row.get("last_error"):
        execution["last_error"] = row["last_error"]
    if status == "cancelled":
        execution["status"] = "cancelled"
    return result


def empty_exports(job_id: str) -> dict[str, Any]:
    variant = {"source": "", "formats": {}, "complete": False, "cleanup_id": None,
               "unavailable_reason": "No mesh has been generated yet."}
    return {"job_id": job_id, "preferred": None, "viewer_url": None,
            "variants": {"cleaned": dict(variant), "original": dict(variant)}}


def exports_response(row: dict) -> dict[str, Any]:
    return row.get("exports_view") or empty_exports(row["id"])


def preferred_glb(row: dict) -> str | None:
    view = row.get("exports_view") or {}
    preferred = view.get("preferred")
    return f"export:{preferred}:glb" if preferred in ("cleaned", "original") else None


def _median(values: list[Any], unit: str, reason: str) -> dict[str, Any]:
    valid = [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    return {
        "statistic": "median", "value": statistics.median(valid) if valid else None, "unit": unit,
        "sample_size": len(valid), "unavailable_reason": None if valid else reason,
    }


def dashboard_summary(jobs: list[dict], storage_bytes: int, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    completed = [j for j in jobs if j["status"] == "completed"]
    recent = [j for j in completed if j.get("completed_at") and now - j["completed_at"] <= timedelta(days=7)]
    views = [(j, j.get("job_view") or {}) for j in completed]
    training_reason = "No completed job has recorded training start and end times."
    engines: dict[str, Any] = {}
    for engine in sorted({j["engine"] for j in jobs}):
        done = [v for j, v in views if j["engine"] == engine]
        engines[engine] = {
            "completed_jobs": len(done),
            "median_psnr_db": _median([v.get("psnr_db") for v in done], "dB",
                                      "The production pipeline does not evaluate PSNR."),
            "median_training_seconds": _median([v.get("training_duration_seconds") for v in done], "s", training_reason),
            "median_peak_vram_mib": _median([(v.get("training_metrics") or {}).get("peak_vram_mib") for v in done],
                                            "MiB", "Peak VRAM was not recorded."),
        }
    return {
        "generated_at": now.isoformat(),
        "jobs": {
            "total": len(jobs),
            "active": sum(1 for j in jobs if j["status"] in ACTIVE_STATUSES),
            "active_statuses": sorted(ACTIVE_STATUSES),
            "completed_total": len(completed),
            "completed_7d": len(recent),
            "failed": sum(1 for j in jobs if j["status"] == "failed"),
        },
        "training": _median([v.get("training_duration_seconds") for _, v in views], "s", training_reason),
        "storage": {"bytes": storage_bytes, "scope": "cloud storage (logical quota, all objects and attempts)"},
        "engines": engines,
        "experimental": [],
    }


def offline_engines() -> dict[str, Any]:
    return {
        "workspace": {"found": True, "ready": True},
        "instant_ngp": {"installed": False, "compiled": None, "python_bindings": None, "ready": False,
                        "message": "No GPU worker has connected recently. Jobs wait in the queue until it starts."},
        "backend": {"ready": True},
    }

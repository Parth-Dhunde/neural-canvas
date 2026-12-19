"""Build responses in the local API's shapes from cloud rows, so the frontend works unchanged.

Once a worker has picked a job up, it sends views produced by the unchanged local API running
in its own process (``job_view``, ``pipeline_view``, ``exports_view``); these are stored as-is
and overlaid with the authoritative lifecycle fields from the database.
"""

from __future__ import annotations

import copy
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

STAGES = (
    (1, "Upload"), (2, "Background Removal"), (3, "Camera Estimation"), (4, "Reconstruction"),
    (5, "Mesh Generation"), (6, "Mesh Cleanup"), (7, "Export"),
)
ACTIVE_STATUSES = ("queued", "running", "paused")
# Names listed in a job's ``uploads_unfinished`` (the count is always exact).
MAX_UNFINISHED_NAMES = 50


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


def unfinished_uploads(names: list[str]) -> dict[str, Any]:
    """Original uploads that are still ``pending`` (in flight, or awaiting a retry or expiry)."""
    return {"count": len(names), "files": names[:MAX_UNFINISHED_NAMES],
            "truncated": len(names) > MAX_UNFINISHED_NAMES}


def unfinished_message(names: list[str]) -> str:
    """Why a job cannot start yet; the same rule the database enforces (NC034)."""
    shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
    plural = len(names) != 1
    return (f"{len(names)} upload{'s' if plural else ''} unfinished: {shown}. "
            f"Retry {'these files' if plural else 'this file'} (upload the same "
            f"{'files' if plural else 'file'} again), or wait for {'them' if plural else 'it'} to expire, "
            "before starting reconstruction.")


def _upload_incomplete(stages: list[dict[str, Any]], committed: int, unfinished: int) -> list[dict[str, Any]]:
    """The Upload stage is not complete while any original upload is unfinished."""
    progress = min(99, (100 * committed) // max(committed + unfinished, 1))
    return [{**stage, "status": "waiting", "progress": progress, "completed_at": None}
            if stage.get("id") == 1 else stage for stage in stages]


def job_response(row: dict, originals: list[str], unfinished: list[str] | None = None,
                 *, include_metrics: bool = True) -> dict[str, Any]:
    """The job in the local API's shape; the job list leaves out ``metrics`` (as the local API does)."""
    view = dict(row.get("job_view") or {})
    unfinished = list(unfinished or [])
    upload_done = bool(originals) and not unfinished
    status = row["status"]
    if not view:
        stages = base_stages(upload_done)
        view = {
            "job_type": "image_to_3d", "progress": round(100 / 7) if upload_done else 0,
            "started_at": None, "completed_at": None, "interrupted": False, "failed_stage": None,
            "stages": stages, "training_duration_seconds": None, "pipeline_duration_seconds": None,
            "training_metrics": None, "psnr_db": None, "metrics": None,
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
        "uploads_unfinished": unfinished_uploads(unfinished),
    })
    if not include_metrics:
        view["metrics"] = None
    if unfinished:
        view["stages"] = _upload_incomplete(list(view.get("stages") or []), len(originals), len(unfinished))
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


def pipeline_response(row: dict, upload_done: bool, *, committed: int = 0,
                      unfinished: list[str] | None = None) -> dict[str, Any]:
    view = row.get("pipeline_view")
    if view:
        result = {"stages": view.get("stages", []), "execution": dict(view.get("execution") or {})}
    else:
        result = {
            "stages": [{k: s[k] for k in ("id", "name", "status", "progress", "completed_at")}
                       for s in base_stages(upload_done and not unfinished)],
            "execution": {"status": "idle", "current_stage_id": None, "last_error": None},
        }
    if unfinished:
        result["stages"] = _upload_incomplete(list(result["stages"]), committed, len(unfinished))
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


EXPORT_VARIANTS = ("cleaned", "original")
EXPORT_FORMATS = ("glb", "obj", "ply")


def export_url(job_id: str, variant: str, fmt: str) -> str:
    """The cloud API's own authenticated download route (GET /api/jobs/{id}/exports/{variant}/{fmt})."""
    return f"/api/jobs/{job_id}/exports/{variant}/{fmt}"


def exports_response(row: dict, committed_roles: set[str] | None = None) -> dict[str, Any]:
    """The worker's export manifest, with download links that belong to this API.

    The stored view never carries usable links: the worker drops every string starting with "/"
    (to keep workstation paths private), which also removes the local API's link form. Links are
    therefore rebuilt here on every response, so jobs stored with ``url: null`` work without a
    migration, a worker update or a change to their record. A link is only given for a format the
    manifest marks available and, when ``committed_roles`` is passed, whose file is committed in
    storage (role ``export:{variant}:{fmt}``); anything else gets ``url: None``.
    """
    stored = row.get("exports_view")
    if not stored:
        return empty_exports(row["id"])
    job_id = row["id"]
    view = copy.deepcopy(stored)
    view["job_id"] = job_id

    def linked(variant: str, fmt: str, entry: Any) -> bool:
        if not isinstance(entry, dict) or entry.get("available") is not True:
            return False
        return committed_roles is None or f"export:{variant}:{fmt}" in committed_roles

    variants = view.get("variants") if isinstance(view.get("variants"), dict) else {}
    for variant, data in variants.items():
        formats = data.get("formats") if isinstance(data, dict) else None
        if not isinstance(formats, dict):
            continue
        for fmt, entry in formats.items():
            if not isinstance(entry, dict):
                continue
            entry["path"] = None
            ok = variant in EXPORT_VARIANTS and fmt in EXPORT_FORMATS and linked(variant, fmt, entry)
            entry["url"] = export_url(job_id, variant, fmt) if ok else None

    preferred = view.get("preferred")
    glb = ((variants.get(preferred) or {}).get("formats") or {}).get("glb") if preferred in EXPORT_VARIANTS else None
    view["viewer_url"] = export_url(job_id, preferred, "glb") if glb and glb.get("url") else None
    return view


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

"""Structured, read-only metrics for one job: quality, dataset, training, timings, mesh, cleanup
and export.

Every value has one source, and ``None`` means "not measured": nothing is estimated or filled
in with a default. Sources, in order of preference:

1. what the pipeline recorded in ``metadata.json`` while the job ran (``background_removal``,
   ``camera_metrics``, ``training_metrics``, ``mesh_extraction``, ``mesh_diagnostics``,
   ``mesh_cleanup``, ``exports``) and the stage timestamps in ``pipeline.json``;
2. for jobs that ran before a value was recorded, the same value read back from files the
   pipeline already keeps (COLMAP's text model, ``training.log``, ``diagnostics.json``, the
   export files). Each block says which source it came from.

Nothing here writes to a job directory, so older and protected jobs are reported unchanged.
Paths are never returned, and absolute paths inside free-text messages are shortened to their
file name, because this view also leaves the workstation in cloud mode.

PSNR, SSIM and LPIPS are always ``None``: production reconstruction trains on every uploaded
photo and renders no evaluation views, so there is nothing to measure them on (see
``NOT_EVALUATED_REASON``). The training loss is reported as a training loss only.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from app.core.config import Settings, get_settings
from app.engines.camera_estimation.model_stats import selected_model_stats
from app.engines.instant_ngp.training_metrics import parse_training_log
from app.jobs.lifecycle import seconds_between
from app.jobs.structure import (
    SUPPORTED_IMAGE_EXTENSIONS,
    camera_model_text_path,
    instant_ngp_training_log_path,
    job_root_path,
    masked_images_path,
    uploaded_images_path,
)
from app.models.job import Job
from app.pipeline.constants import PIPELINE_STAGE_DEFINITIONS
from app.services.export_service import (
    ExportService,
    cleanup_is_current,
    cleanup_rejected_is_current,
)

METRICS_VERSION = 1
UPLOAD_STAGE_ID = 1

NOT_EVALUATED_REASON = (
    "Not evaluated: every uploaded photo is used to train the model, so there are no held-out "
    "views to compare renders against, and the production pipeline renders no evaluation images. "
    "PSNR, SSIM and LPIPS need images the model was not trained on; the training loss only shows "
    "how well the model fits its own training photos."
)

_ABSOLUTE_PATH = re.compile(r"(?<![\w.])/(?:[^\s'\"(),;:]+/)+([^\s'\"(),;:]+)")


def _private(text: Any) -> str | None:
    """Text with absolute paths shortened to their last component (``None`` for non-text)."""
    if not isinstance(text, str):
        return None
    return _ABSOLUTE_PATH.sub(lambda match: match.group(1), text)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and value not in (float("inf"), float("-inf")) else None


# --- cached read-only file helpers ------------------------------------------------------------

_dir_cache: dict[str, tuple[int, tuple[int, int]]] = {}
_json_cache: dict[str, tuple[tuple[int, int], Any]] = {}
_cache_lock = threading.Lock()


def _image_dir_stats(directory: Path) -> tuple[int, int] | None:
    """(image count, total bytes) of a photo directory; cached by the directory's mtime."""
    try:
        mtime = directory.stat().st_mtime_ns
    except OSError:
        return None
    key = str(directory)
    with _cache_lock:
        cached = _dir_cache.get(key)
        if cached is not None and cached[0] == mtime:
            return cached[1]
    count = 0
    total = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if Path(entry.name).suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
                    continue
                count += 1
                total += entry.stat(follow_symlinks=False).st_size
    except OSError:
        return None
    with _cache_lock:
        _dir_cache[key] = (mtime, (count, total))
    return count, total


def _read_json(path: Path) -> Any:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path)
    signature = (stat.st_size, stat.st_mtime_ns)
    with _cache_lock:
        cached = _json_cache.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    with _cache_lock:
        _json_cache[key] = (signature, data)
    return data


def _inside(root: Path, relative: Any) -> Path | None:
    if not isinstance(relative, str) or not relative:
        return None
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root.resolve()) else None


# --- sections --------------------------------------------------------------------------------


def _performance(document: dict[str, Any] | None) -> dict[str, Any]:
    by_id = {stage.get("id"): stage for stage in (document or {}).get("stages", []) if "id" in stage}
    stages = []
    for stage_id, name in PIPELINE_STAGE_DEFINITIONS:
        stage = by_id.get(stage_id) or {}
        started, completed = stage.get("started_at"), stage.get("completed_at")
        stages.append(
            {
                "id": stage_id,
                "name": name,
                "status": str(stage.get("status", "waiting")),
                "started_at": started,
                "completed_at": completed,
                "duration_seconds": seconds_between(started, completed),
            }
        )
    processing = [stage for stage in stages if stage["id"] != UPLOAD_STAGE_ID]
    timed = [stage for stage in processing if stage["duration_seconds"] is not None]
    all_timed = bool(processing) and all(
        stage["status"] == "completed" and stage["duration_seconds"] is not None for stage in processing
    )
    slowest = max(timed, key=lambda stage: stage["duration_seconds"], default=None)
    return {
        "stages": stages,
        # Upload is user-driven (photos arrive over minutes or days), so only stages 2-7 are timed.
        "timed_stage_ids": [stage["id"] for stage in timed],
        "processing_seconds": sum(stage["duration_seconds"] for stage in timed) if all_timed else None,
        "measured_seconds": sum(stage["duration_seconds"] for stage in timed) if timed else None,
        "complete": all_timed,
        "slowest_stage": (
            {"id": slowest["id"], "name": slowest["name"], "duration_seconds": slowest["duration_seconds"]}
            if slowest
            else None
        ),
    }


def _dataset(job: Job, jobs_root: Path, stage_status: dict[int, str]) -> dict[str, Any]:
    root = job_root_path(jobs_root, job.id)
    uploads = _image_dir_stats(uploaded_images_path(jobs_root, job.id))

    removal = job.background_removal if isinstance(job.background_removal, dict) else None
    masked = None
    if removal:
        removal_view = {
            "processed": _int(removal.get("processed")),
            "failed": _int(removal.get("failed")),
            "total": _int(removal.get("total")),
            "source": "pipeline",
        }
    elif stage_status.get(2) == "completed":
        masked_stats = _image_dir_stats(masked_images_path(jobs_root, job.id))
        masked = masked_stats[0] if masked_stats else None
        removal_view = (
            {"processed": masked, "failed": None, "total": None, "source": "masked_images"}
            if masked is not None
            else None
        )
    else:
        removal_view = None

    recorded = job.camera_metrics if isinstance(job.camera_metrics, dict) else None
    camera_done = stage_status.get(3) == "completed"
    camera: dict[str, Any] | None = None
    eligible = registered = None
    if recorded:
        eligible = _int(recorded.get("eligible_images"))
        registered = _int(recorded.get("registered_images"))
        camera = {
            key: recorded.get(key)
            for key in (
                "cameras",
                "sparse_points",
                "mean_track_length",
                "mean_observations_per_image",
                "mean_reprojection_error_px",
            )
        }
        camera.update({"status": recorded.get("status"), "source": "pipeline"})
    elif camera_done:
        registered = job.registered_image_count or None
        stats = selected_model_stats(root, camera_model_text_path(jobs_root, job.id))
        if stats:
            camera = {key: value for key, value in stats.items() if key != "registered_images"}
            camera.update({"status": "succeeded", "source": "colmap_model"})
        # Stage 3 registers the background-removed photos; older jobs did not record how many.
        if removal_view and removal_view["processed"] is not None:
            eligible = removal_view["processed"]
    if eligible is None and removal_view and removal_view["processed"] is not None and (camera_done or recorded):
        eligible = removal_view["processed"]

    return {
        "uploaded_images": job.image_count,
        "dataset_bytes": uploads[1] if uploads and uploads[0] and uploads[1] else None,
        "background_removal": removal_view,
        "eligible_images": eligible,
        "registered_images": registered,
        "unregistered_images": (eligible - registered) if eligible is not None and registered is not None else None,
        "registration_pct": (
            round(100.0 * registered / eligible, 1) if eligible and registered is not None else None
        ),
        "camera": camera,
    }


def _training(
    job: Job,
    jobs_root: Path,
    stage4_completed: bool,
    training_seconds: float | None,
    summary_metrics: dict[str, Any] | None,
) -> dict[str, Any]:
    # The job summary's training record: Stage 4's own, or its read-only training.log backfill.
    recorded = summary_metrics if isinstance(summary_metrics, dict) else None
    parsed = None
    if stage4_completed and (recorded is None or not recorded.get("loss_history")):
        parsed = parse_training_log(instant_ngp_training_log_path(jobs_root, job.id))
    metrics = recorded or parsed or {}
    source = (recorded or {}).get("source") or ("training_log" if parsed else None)

    history_points = (recorded or {}).get("loss_history") or (parsed or {}).get("loss_history") or []
    history_source = (
        ((recorded or {}).get("source") or "pipeline")
        if (recorded or {}).get("loss_history")
        else ("training_log" if history_points else None)
    )
    points = [
        [int(step), float(loss)]
        for step, loss in (pair for pair in history_points if isinstance(pair, (list, tuple)) and len(pair) == 2)
        if _num(step) is not None and _num(loss) is not None
    ]

    hardware = metrics.get("hardware") if isinstance(metrics.get("hardware"), dict) else None
    return {
        "engine": job.engine,
        "source": source,
        "steps_completed": _int(metrics.get("last_logged_step")),
        # Measured: the step count the training run itself reported (its --n_steps).
        "configured_steps": _int(metrics.get("configured_steps")) or _int(metrics.get("total_steps")),
        "final_loss": _num(metrics.get("final_loss")),
        "duration_seconds": training_seconds,
        "mean_steps_per_second": _num(metrics.get("mean_steps_per_second")),
        "peak_vram_mib": _num(metrics.get("peak_vram_mib")),
        "checkpoints": _int(metrics.get("checkpoint_count")),
        "hardware": (
            {key: hardware.get(key) for key in ("gpu", "driver", "cuda", "vram_total_gb")} if hardware else None
        ),
        "loss_history": {"points": points, "source": history_source} if points else None,
    }


def _clipping_view(summary: dict[str, Any] | None, source: str) -> dict[str, Any] | None:
    if not isinstance(summary, dict) or not summary.get("verdict"):
        return None
    main = summary.get("main_component") or {}
    pieces = summary.get("pieces_cut_by_box") or {}
    outside = summary.get("outside_box") or {}
    return {
        "verdict": summary.get("verdict"),
        "reason": _private(summary.get("reason")),
        "components": _int(summary.get("components")),
        "largest_component_pct": _num(main.get("share_pct")),
        "largest_component_faces": _int(main.get("faces")),
        "open_edges": _int(summary.get("boundary_edges")),
        "open_edges_on_box": _int(summary.get("open_edges_on_box")),
        "open_edges_elsewhere": _int(summary.get("open_edges_elsewhere")),
        "nonmanifold_edges": _int(summary.get("nonmanifold_edges")),
        "min_clearance_cells": _num(main.get("min_clearance_cells")),
        "significant_pieces_cut": _int(pieces.get("significant")),
        "floaters_cut": _int(pieces.get("floaters")),
        "floater_faces_cut": _int(pieces.get("floater_faces")),
        "faces_outside_box": _int(outside.get("faces")),
        "open_edges_per_face": summary.get("open_edges_per_face") or None,
        "box_source": summary.get("box_source"),
        "error": _private(summary.get("error")),
        "source": source,
    }


def _mesh(job: Job, jobs_root: Path) -> dict[str, Any]:
    root = job_root_path(jobs_root, job.id)
    cleanup = job.mesh_cleanup if isinstance(job.mesh_cleanup, dict) else {}
    cleanup_source = cleanup.get("source") or {}
    applies = bool(job.mesh_path) and (cleanup_is_current(job) or cleanup_rejected_is_current(job))

    extraction = job.mesh_extraction if isinstance(job.mesh_extraction, dict) else None
    stage5 = job.mesh_diagnostics if isinstance(job.mesh_diagnostics, dict) else None
    bounds = None
    if stage5:
        report = _read_json(_inside(root, stage5.get("file")) or root / "__none__")
        box = (report or {}).get("box") if isinstance(report, dict) else None
        if isinstance(box, dict) and box.get("lo") and box.get("hi"):
            bounds = {"lo": box.get("lo"), "hi": box.get("hi"), "source": box.get("source")}
            if extraction is None and _int(box.get("resolution")):
                extraction = {"resolution": box["resolution"], "density_threshold": None, "source": "diagnostics"}
    if extraction is not None and "source" not in extraction:
        extraction = {**extraction, "source": "pipeline"}

    diagnostics = _clipping_view(stage5, "stage5")
    if diagnostics is None and applies:
        # Cleanup measured the same Stage 5 mesh as its input (jobs whose Stage 5 predates diagnostics).
        diagnostics = _clipping_view((cleanup.get("clipping") or {}).get("input"), "cleanup_input")

    if applies and _int(cleanup_source.get("faces")):
        raw = {"vertices": _int(cleanup_source.get("vertices")), "faces": _int(cleanup_source.get("faces")), "source": "stage5_ply"}
    elif job.mesh_path:
        raw = {"vertices": job.vertex_count or None, "faces": job.triangle_count or None, "source": "stage5"}
    else:
        raw = None

    removed = cleanup.get("removed") or {} if applies else {}
    return {
        "extraction": extraction,
        "bounds": bounds,
        "raw": raw,
        "diagnostics": diagnostics,
        "degenerate_faces": _int(removed.get("zero_area_faces_kept")),
        # Not calculated by the pipeline; reported as unavailable rather than estimated.
        "surface_area": None,
    }


def _cleanup(job: Job) -> dict[str, Any]:
    cleanup = job.mesh_cleanup if isinstance(job.mesh_cleanup, dict) else None
    if not cleanup or cleanup.get("status") not in ("succeeded", "rejected", "failed"):
        return {"status": "not_run", "applies_to_current_mesh": False}
    status = cleanup["status"]
    current = cleanup_is_current(job) or cleanup_rejected_is_current(job) or status == "failed"
    gate = cleanup.get("safety_gate") if isinstance(cleanup.get("safety_gate"), dict) else None
    output = cleanup.get("output") or {}
    smoothing = cleanup.get("smoothing") or {}
    decimation = cleanup.get("decimation") or {}
    validation = cleanup.get("output_validation") or {}
    clipping = cleanup.get("clipping") or {}
    return {
        "status": status,
        "applies_to_current_mesh": bool(current),
        "completed_at": cleanup.get("completed_at"),
        "decision": (gate or {}).get("decision") or ("accepted" if status == "succeeded" and gate else None),
        "gate_recorded": gate is not None,
        "reasons": [_private(reason) for reason in (gate or {}).get("reasons") or [] if isinstance(reason, str)],
        "error": _private(cleanup.get("error")),
        "topology": (gate or {}).get("topology") or None,
        "new_boundary_loops": _int((gate or {}).get("new_boundary_loops")),
        "new_nonmanifold_edges": _int((gate or {}).get("new_nonmanifold_edges")),
        "removed": {
            key: _int((cleanup.get("removed") or {}).get(key))
            for key in ("components_removed", "component_faces_removed", "duplicate_faces_removed",
                        "collapsed_faces_removed", "zero_area_faces_kept")
        } if cleanup.get("removed") else None,
        "smoothing": {
            "applied": smoothing.get("applied"),
            "iterations": _int(smoothing.get("iterations")),
            "max_vertex_displacement": _num(smoothing.get("max_vertex_displacement")),
        } if smoothing else None,
        "decimation": {
            "applied": decimation.get("applied"),
            "faces_before": _int(decimation.get("faces_before")),
            "faces_after": _int(decimation.get("faces_after")),
            "surface_area_ratio": _num(decimation.get("surface_area_ratio")),
            "reason": _private(decimation.get("reason")),
        } if decimation else None,
        "output": {"vertices": _int(output.get("vertices")), "faces": _int(output.get("faces"))} if output else None,
        "output_validation": {
            "watertight": validation.get("watertight"),
            "winding_consistent": validation.get("winding_consistent"),
            "components": _int(validation.get("components")),
            "problems": [_private(p) for p in validation.get("problems") or [] if isinstance(p, str)],
        } if validation else None,
        "output_clipping": _clipping_view(clipping.get("output"), "cleanup_output"),
        "warnings": [_private(w) for w in cleanup.get("warnings") or [] if isinstance(w, str)],
        "parameters": cleanup.get("parameters") if isinstance(cleanup.get("parameters"), dict) else None,
    }


def _export(job: Job, jobs_root: Path, settings: Settings, cleanup: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any]:
    recorded = job.exports if isinstance(job.exports, dict) else None
    if not job.mesh_path:
        return {"status": "not_run", "preferred": None, "variants": {}, "fallback_reason": None, "generated_at": None}
    try:
        manifest = ExportService(_RepositoryShim(jobs_root, settings)).manifest(job)
    except Exception:  # noqa: BLE001 - metrics never fail a job response
        manifest = None
    variants: dict[str, Any] = {}
    for name, variant in ((manifest or {}).get("variants") or {}).items():
        formats = variant.get("formats") or {}
        variants[name] = {
            "files": {
                fmt: _int(entry.get("bytes")) if entry.get("available") else None for fmt, entry in formats.items()
            },
            "complete": bool(variant.get("complete")),
            "unavailable_reason": _private(variant.get("unavailable_reason")),
        }
    output = cleanup.get("output") or {}
    if "original" in variants and raw:
        variants["original"].update({"vertices": raw.get("vertices"), "faces": raw.get("faces")})
    if "cleaned" in variants and cleanup.get("status") == "succeeded" and cleanup.get("applies_to_current_mesh"):
        variants["cleaned"].update({"vertices": output.get("vertices"), "faces": output.get("faces")})
    preferred = (manifest or {}).get("preferred")
    fallback = None
    if preferred == "original":
        fallback = (variants.get("cleaned") or {}).get("unavailable_reason")
    return {
        "status": "completed" if recorded and recorded.get("generated_at") else "not_run",
        "generated_at": (recorded or {}).get("generated_at"),
        "preferred": preferred,
        "variants": variants,
        "fallback_reason": fallback,
    }


class _RepositoryShim:
    """The two attributes ``ExportService.manifest`` reads, without creating a repository."""

    def __init__(self, jobs_root: Path, settings: Settings) -> None:
        self.jobs_root = jobs_root
        self.settings = settings


def build_job_metrics(
    job: Job,
    jobs_root: Path,
    document: dict[str, Any] | None,
    *,
    training_seconds: float | None,
    training_metrics: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """The ``metrics`` block of a job response (see the module docstring)."""
    cfg = settings or get_settings()
    stage_status = {
        stage.get("id"): str(stage.get("status", "waiting"))
        for stage in (document or {}).get("stages", [])
        if "id" in stage
    }
    training = _training(
        job, jobs_root, stage_status.get(4) == "completed", training_seconds, training_metrics
    )
    mesh = _mesh(job, jobs_root)
    cleanup = _cleanup(job)
    return {
        "version": METRICS_VERSION,
        "quality": {
            "psnr_db": None,
            "ssim": None,
            "lpips": None,
            "evaluated": False,
            "evaluation_images": 0,
            "not_evaluated_reason": NOT_EVALUATED_REASON,
            "final_training_loss": training["final_loss"],
        },
        "dataset": _dataset(job, jobs_root, stage_status),
        "training": training,
        "performance": _performance(document),
        "mesh": mesh,
        "cleanup": cleanup,
        "export": _export(job, jobs_root, cfg, cleanup, mesh["raw"]),
        # The backend's current settings: what new runs use, not necessarily what this job used.
        "configuration": {
            "training_steps": cfg.instant_ngp_n_steps,
            "mesh_resolution": cfg.mesh_resolution,
            "mesh_density_threshold": cfg.mesh_density_threshold,
        },
    }

"""Tests for the structured job metrics: recording during stages, read-only backfill for older
jobs, honest gaps (no fabricated PSNR or timings), cleanup/export outcomes and path privacy."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import trimesh

from app.core.config import Settings
from app.engines.camera_estimation.base import CameraEstimationResult
from app.engines.camera_estimation.model_stats import colmap_model_stats
from app.engines.instant_ngp.training_metrics import LOSS_HISTORY_POINTS, TrainingMetricsTracker
from app.jobs.lifecycle import pipeline_duration_seconds
from app.jobs.pipeline_repository import PipelineRepository
from app.jobs.repository import JobRepository
from app.models.job import Job
from app.pipeline.constants import PIPELINE_STAGE_DEFINITIONS
from app.services.background_removal_service import BackgroundRemovalService
from app.services.camera_estimation_service import CameraEstimationError, CameraEstimationService
from app.services.job_metrics import NOT_EVALUATED_REASON, build_job_metrics
from app.services.job_summary import build_job_summary

JOB_ID = "job_000701"
RUN = "2026-12-01T100000_000000_0000"
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

CAMERAS_TXT = """# Camera list with one line of data per camera:
#   CAMERA_ID, MODEL, WIDTH, HEIGHT, PARAMS[]
# Number of cameras: 1
1 OPENCV 800 600 1100 1100 400 300 0 0 0 0
"""
IMAGES_TXT = """# Image list with two lines of data per image:
#   IMAGE_ID, QW, QX, QY, QZ, TX, TY, TZ, CAMERA_ID, NAME
#   POINTS2D[] as (X, Y, POINT3D_ID)
# Number of images: 3, mean observations per image: 120.5
1 1 0 0 0 0 0 0 1 a.png
10 10 1
2 1 0 0 0 0 0 0 1 b.png
10 10 1
3 1 0 0 0 0 0 0 1 c.png
10 10 1
"""
POINTS_TXT = """# 3D point list with one line of data per point:
#   POINT3D_ID, X, Y, Z, R, G, B, ERROR, TRACK[] as (IMAGE_ID, POINT2D_IDX)
# Number of points: 2, mean track length: 3.5
1 0 0 0 255 255 255 0.5 1 0 2 0
2 1 1 1 255 255 255 1.5 1 1 3 0
"""


def _document(*statuses: str, timed: bool = True) -> dict:
    stages = []
    for (stage_id, name), status in zip(PIPELINE_STAGE_DEFINITIONS, statuses):
        stage = {"id": stage_id, "name": name, "status": status, "progress": 100 if status == "completed" else 0}
        if status == "completed":
            end = T0 + timedelta(minutes=10 * stage_id)
            stage["completed_at"] = end.isoformat()
            # Upload never records a start time; the other stages do from this version on.
            if timed and stage_id != 1:
                stage["started_at"] = (end - timedelta(seconds=60 * stage_id)).isoformat()
        stages.append(stage)
    return {"execution": {"status": "idle"}, "stages": stages}


@pytest.fixture
def env(tmp_path: Path):
    settings = Settings(JOBS_ROOT=str(tmp_path / "jobs"))
    repository = JobRepository(settings=settings)
    repository.create_folder_structure(JOB_ID)
    root = repository.jobs_root / JOB_ID
    return settings, repository, root


def _write_mesh(root: Path) -> None:
    run_dir = root / "meshes" / RUN
    run_dir.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.icosphere(subdivisions=2)
    for fmt in ("ply", "obj", "glb"):
        mesh.export(str(run_dir / f"mesh.{fmt}"), file_type=fmt)


def _write_colmap(root: Path) -> None:
    model = root / "camera" / "model_text"
    model.mkdir(parents=True, exist_ok=True)
    (model / "cameras.txt").write_text(CAMERAS_TXT)
    (model / "images.txt").write_text(IMAGES_TXT)
    (model / "points3D.txt").write_text(POINTS_TXT)


def _metrics(settings: Settings, repository: JobRepository, document: dict | None = None) -> dict:
    job = repository.get(JOB_ID)
    if document is not None:
        PipelineRepository(settings).save(JOB_ID, document)
    summary = build_job_summary(job, repository.jobs_root, PipelineRepository(settings), include_metrics=True)
    return summary


# --- recording during stages ---------------------------------------------------------------


def test_loss_history_is_bounded_ordered_and_ends_at_final_loss() -> None:
    tracker = TrainingMetricsTracker()
    for step in range(0, 35001, 7):
        tracker.observe(f"Training: |#| {step}/35000 [01:00<01:00, 25.0steps/s, loss={0.05 / (1 + step):.6f}]")
    history = tracker.loss_history()
    assert 100 < len(history) <= LOSS_HISTORY_POINTS + 1
    steps = [step for step, _loss in history]
    assert steps == sorted(steps) and steps[-1] == 35000
    assert history[-1][1] == tracker.final_loss
    assert tracker.to_dict()["loss_history"] == history


def test_loss_history_ignores_lines_without_loss() -> None:
    tracker = TrainingMetricsTracker()
    tracker.observe("Training: |#| 0/35000 [00:00<?, ?steps/s]")
    assert tracker.loss_history() == [] and tracker.final_loss is None


def test_colmap_model_stats_reads_counts_and_mean_reprojection_error(tmp_path: Path) -> None:
    _write_colmap(tmp_path)
    stats = colmap_model_stats(tmp_path / "camera" / "model_text")
    assert stats == {
        "cameras": [{"model": "OPENCV", "width": 800, "height": 600}],
        "registered_images": 3,
        "mean_observations_per_image": 120.5,
        "sparse_points": 2,
        "mean_track_length": 3.5,
        "mean_reprojection_error_px": 1.0,
    }
    assert colmap_model_stats(tmp_path / "missing") is None


class _CameraEngine:
    def __init__(self, result: CameraEstimationResult) -> None:
        self.result = result

    def validate(self, job):
        return CameraEstimationResult(success=True, message="ok")

    def estimate(self, job, **_kwargs):
        return self.result


def test_stage3_records_colmap_statistics(env) -> None:
    _settings, repository, root = env
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=4))
    _write_colmap(root)
    result = CameraEstimationResult(
        success=True, message="ok", registered_images=3, transforms_path="camera/transforms/transforms.json",
        data={"eligible_images": 4, "sparse_path": "camera/sparse/0"},
    )
    asyncio.run(CameraEstimationService(repository, _CameraEngine(result)).estimate_cameras(JOB_ID))
    recorded = repository.get(JOB_ID).camera_metrics
    assert recorded["status"] == "succeeded"
    assert (recorded["eligible_images"], recorded["registered_images"]) == (4, 3)
    assert recorded["sparse_points"] == 2 and recorded["mean_reprojection_error_px"] == 1.0


def test_stage3_failure_records_how_far_registration_got(env) -> None:
    _settings, repository, _root = env
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=10))
    result = CameraEstimationResult(
        success=False, message="too few", error_code="INSUFFICIENT_REGISTRATION", registered_images=3,
        data={"eligible_images": 10},
    )
    with pytest.raises(CameraEstimationError):
        asyncio.run(CameraEstimationService(repository, _CameraEngine(result)).estimate_cameras(JOB_ID))
    recorded = repository.get(JOB_ID).camera_metrics
    assert recorded["status"] == "failed" and recorded["error_code"] == "INSUFFICIENT_REGISTRATION"
    assert (recorded["eligible_images"], recorded["registered_images"]) == (10, 3)
    assert repository.get(JOB_ID).camera_estimated_at is None  # failure is not a completed stage


class _RemovalEngine:
    def remove_background(self, source: Path, destination: Path) -> None:
        if source.name == "bad.png":
            raise RuntimeError("unreadable")
        destination.write_bytes(source.read_bytes())


def test_stage2_records_processed_and_failed_counts(env) -> None:
    _settings, repository, root = env
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=3))
    for name in ("a.png", "b.png", "bad.png"):
        (root / "uploaded_images" / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    asyncio.run(BackgroundRemovalService(repository, _RemovalEngine()).process_images(JOB_ID))
    recorded = repository.get(JOB_ID).background_removal
    assert (recorded["processed"], recorded["failed"], recorded["total"]) == (2, 1, 3)


# --- the metrics view --------------------------------------------------------------------------


def test_pipeline_duration_ignores_the_untimed_upload_stage() -> None:
    assert pipeline_duration_seconds(_document(*("completed",) * 7)) == pytest.approx(60 * sum(range(2, 8)))
    assert pipeline_duration_seconds(_document(*("completed",) * 7, timed=False)) is None


def test_quality_is_never_fabricated(env) -> None:
    settings, repository, _root = env
    repository.save(
        Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP",
            training_metrics={"final_loss": 0.0005, "source": "pipeline"})
    )
    quality = _metrics(settings, repository, _document(*("completed",) * 7))["metrics"]["quality"]
    assert (quality["psnr_db"], quality["ssim"], quality["lpips"]) == (None, None, None)
    assert quality["evaluated"] is False and quality["evaluation_images"] == 0
    assert quality["not_evaluated_reason"] == NOT_EVALUATED_REASON
    assert quality["final_training_loss"] == 0.0005


def test_completed_job_reports_every_category(env) -> None:
    settings, repository, root = env
    _write_mesh(root)
    _write_colmap(root)
    history = [[1000, 0.01], [35000, 0.0005]]
    start = T0 + timedelta(minutes=40) - timedelta(seconds=240)
    repository.save(
        Job(
            id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=4, registered_image_count=3,
            reconstruction_started_at=start.isoformat(),
            reconstruction_completed_at=(T0 + timedelta(minutes=40)).isoformat(),
            mesh_path=f"meshes/{RUN}/mesh.glb", vertex_count=42, triangle_count=80,
            background_removal={"processed": 4, "failed": 0, "total": 4},
            camera_metrics={"status": "succeeded", "eligible_images": 4, "registered_images": 3,
                            "sparse_points": 2, "mean_reprojection_error_px": 1.0, "cameras": []},
            training_metrics={"final_loss": 0.0005, "last_logged_step": 34998, "total_steps": 35000,
                              "configured_steps": 35000, "mean_steps_per_second": 25.0,
                              "checkpoint_count": 1, "peak_vram_mib": 1500, "loss_history": history,
                              "hardware": {"gpu": "Test GPU", "driver": "1.0", "cuda": "12.0"},
                              "source": "pipeline"},
            mesh_extraction={"resolution": 256, "density_threshold": 2.5},
            exports={"generated_at": T0.isoformat(), "preferred": "original"},
        )
    )
    metrics = _metrics(settings, repository, _document(*("completed",) * 7))["metrics"]

    dataset = metrics["dataset"]
    assert (dataset["uploaded_images"], dataset["eligible_images"], dataset["registered_images"]) == (4, 4, 3)
    assert dataset["unregistered_images"] == 1 and dataset["registration_pct"] == 75.0
    assert dataset["camera"]["source"] == "pipeline"

    training = metrics["training"]
    assert training["loss_history"] == {"points": history, "source": "pipeline"}
    assert training["duration_seconds"] == 240 and training["peak_vram_mib"] == 1500
    assert training["hardware"]["gpu"] == "Test GPU"

    performance = metrics["performance"]
    assert performance["complete"] is True
    assert performance["processing_seconds"] == pytest.approx(60 * sum(range(2, 8)))
    assert performance["slowest_stage"]["id"] == 7
    assert performance["stages"][0]["duration_seconds"] is None  # Upload is not timed

    mesh = metrics["mesh"]
    assert mesh["extraction"] == {"resolution": 256, "density_threshold": 2.5, "source": "pipeline"}
    assert mesh["raw"] == {"vertices": 42, "faces": 80, "source": "stage5"}
    assert mesh["surface_area"] is None

    export = metrics["export"]
    assert export["preferred"] == "original" and export["status"] == "completed"
    assert all(size > 0 for size in export["variants"]["original"]["files"].values())
    assert export["fallback_reason"] == "mesh cleanup has not run"
    assert metrics["cleanup"]["status"] == "not_run"


def test_older_job_is_backfilled_read_only_and_gaps_stay_empty(env) -> None:
    settings, repository, root = env
    _write_colmap(root)
    (root / "masked_images").mkdir(exist_ok=True)
    for name in ("a.png", "b.png", "c.png", "d.png"):
        (root / "masked_images" / name).write_bytes(b"x")
    log = root / "instant_ngp" / "training.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        "Training:  50%|#| 17500/35000 [10:00<10:00, 29.10steps/s, loss=0.0012]\r"
        "Training: 100%|#| 35000/35000 [20:00<00:00, 29.20steps/s, loss=0.0004]\n"
    )
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=4, registered_image_count=3))
    metadata_before = (root / "metadata.json").read_bytes()

    metrics = _metrics(settings, repository, _document(*("completed",) * 7, timed=False))["metrics"]

    assert (root / "metadata.json").read_bytes() == metadata_before  # nothing written back
    assert metrics["training"]["source"] == "training_log"
    assert metrics["training"]["loss_history"]["points"] == [[17500, 0.0012], [35000, 0.0004]]
    assert metrics["training"]["peak_vram_mib"] is None and metrics["training"]["hardware"] is None
    assert metrics["dataset"]["camera"]["source"] == "colmap_model"
    assert metrics["dataset"]["background_removal"]["source"] == "masked_images"
    assert metrics["dataset"]["registration_pct"] == 75.0
    assert metrics["performance"]["processing_seconds"] is None
    assert metrics["performance"]["slowest_stage"] is None
    assert metrics["mesh"]["extraction"] is None and metrics["mesh"]["raw"] is None


def test_failed_job_reports_what_it_reached(env) -> None:
    settings, repository, _root = env
    repository.save(
        Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=10,
            background_removal={"processed": 10, "failed": 0, "total": 10},
            camera_metrics={"status": "failed", "error_code": "INSUFFICIENT_REGISTRATION",
                            "eligible_images": 10, "registered_images": 3})
    )
    document = _document("completed", "completed", "failed", "waiting", "waiting", "waiting", "waiting")
    metrics = _metrics(settings, repository, document)["metrics"]
    assert metrics["dataset"]["registration_pct"] == 30.0
    assert metrics["dataset"]["camera"]["status"] == "failed"
    assert metrics["training"]["loss_history"] is None and metrics["training"]["final_loss"] is None
    assert metrics["performance"]["complete"] is False
    assert metrics["performance"]["measured_seconds"] == pytest.approx(120)
    assert metrics["export"]["status"] == "not_run"


def test_rejected_cleanup_reports_gate_and_original_export(env) -> None:
    settings, repository, root = env
    _write_mesh(root)
    gate = {
        "decision": "rejected",
        "reasons": ["cleanup opened 3 new holes (boundary loops): output has 5, input 2, after floater removal 2"],
        "new_boundary_loops": 3,
        "new_nonmanifold_edges": 0,
        "topology": {"input": {"faces": 80, "boundary_loops": 2}, "output": {"faces": 60, "boundary_loops": 5}},
    }
    repository.save(
        Job(
            id=JOB_ID, name=JOB_ID, engine="Instant-NGP", mesh_path=f"meshes/{RUN}/mesh.glb",
            mesh_cleanup={
                "status": "rejected", "source": {"dir": f"meshes/{RUN}", "vertices": 42, "faces": 80},
                "output": {"vertices": 30, "faces": 60, "files": {}}, "safety_gate": gate,
                "warnings": ["see /home/someone/private/jobs/job_000701/cleanup.json for details"],
                "fallback": {"variant": "original", "reason": "safety gate"},
            },
            exports={"generated_at": T0.isoformat(), "preferred": "original"},
        )
    )
    metrics = _metrics(settings, repository, _document(*("completed",) * 7))["metrics"]
    cleanup = metrics["cleanup"]
    assert cleanup["status"] == "rejected" and cleanup["decision"] == "rejected"
    assert cleanup["applies_to_current_mesh"] is True and cleanup["new_boundary_loops"] == 3
    assert cleanup["topology"]["output"]["boundary_loops"] == 5
    assert cleanup["warnings"] == ["see cleanup.json for details"]  # absolute paths never leave
    assert metrics["mesh"]["raw"] == {"vertices": 42, "faces": 80, "source": "stage5_ply"}
    export = metrics["export"]
    assert export["preferred"] == "original"
    assert "rejected by the topology safety gate" in export["fallback_reason"]
    assert export["variants"]["cleaned"]["files"] == {}
    assert "/home/" not in json.dumps(metrics)


def test_running_job_has_partial_metrics(env) -> None:
    settings, repository, _root = env
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=5))
    document = _document("completed", "completed", "running", "waiting", "waiting", "waiting", "waiting")
    metrics = _metrics(settings, repository, document)["metrics"]
    stage3 = metrics["performance"]["stages"][2]
    assert stage3["status"] == "running" and stage3["duration_seconds"] is None
    assert metrics["dataset"]["registered_images"] is None
    assert metrics["cleanup"]["status"] == "not_run"


def test_dashboard_summary_does_not_build_metrics(env) -> None:
    settings, repository, _root = env
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP"))
    summary = build_job_summary(repository.get(JOB_ID), repository.jobs_root, PipelineRepository(settings))
    assert "metrics" not in summary


def test_metrics_builder_never_breaks_on_malformed_records(env) -> None:
    settings, repository, _root = env
    repository.save(
        Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", training_metrics={"loss_history": [["x", None], 5]},
            mesh_cleanup={"status": "succeeded", "safety_gate": "nonsense"}, camera_metrics={"eligible_images": "4"})
    )
    metrics = build_job_metrics(repository.get(JOB_ID), repository.jobs_root, None, training_seconds=None)
    assert metrics["training"]["loss_history"] is None
    assert metrics["cleanup"]["gate_recorded"] is False


def test_cloud_views_keep_stored_metrics_for_detail_and_omit_them_from_the_list() -> None:
    from app.cloud import views

    created = datetime(2026, 12, 1, tzinfo=timezone.utc)
    stored = {"stages": [], "metrics": {"version": 1, "training": {"final_loss": 0.0005}}}
    row = {"id": "job_000702", "name": "n", "engine": "Instant-NGP", "status": "completed",
           "created_at": created, "completed_at": created, "job_view": stored}
    assert views.job_response(row, ["a.png"])["metrics"]["training"]["final_loss"] == 0.0005
    assert views.job_response(row, ["a.png"], include_metrics=False)["metrics"] is None
    # A job no worker has picked up still gets the default view (and no metrics yet).
    fresh = {**row, "status": "waiting", "job_view": None}
    view = views.job_response(fresh, ["a.png"], include_metrics=False)
    assert view["metrics"] is None and len(view["stages"]) == 7


def test_dataset_size_is_unknown_when_the_photos_are_not_on_disk(env) -> None:
    settings, repository, root = env
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=12))
    dataset = _metrics(settings, repository)["metrics"]["dataset"]
    assert dataset["uploaded_images"] == 12
    assert dataset["dataset_bytes"] is None  # never "0 B" for photos that exist elsewhere

    (root / "uploaded_images" / "a.png").write_bytes(b"x" * 2048)
    assert _metrics(settings, repository)["metrics"]["dataset"]["dataset_bytes"] == 2048

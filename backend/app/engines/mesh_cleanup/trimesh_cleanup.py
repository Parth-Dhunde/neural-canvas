"""Mesh cleanup engine: reads the Stage 5 mesh and writes cleaned exports beside it.

Layout (Stage 5 files are never modified)::

    meshes/<run>/mesh.{ply,obj,glb}                  # Stage 5 originals
    meshes/<run>/cleanup/<cleanup_id>/mesh.{ply,obj,glb}
    meshes/<run>/cleanup/<cleanup_id>/cleanup.json  # parameters, validation, counts

Outputs are written to a hidden temporary directory, re-loaded and validated, and only then
renamed into place, so a failed or partial run can never look like a successful cleanup.
"""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.engines import mesh_diagnostics
from app.engines.mesh_cleanup.base import (
    ControlCallback,
    LogCallback,
    MeshCleanupEngine,
    MeshCleanupResult,
    ProgressCallback,
)
from app.engines.mesh_cleanup.processing import (
    CleanupParameters,
    MeshCleanupError,
    clean_mesh,
)
from app.jobs.repository import JobRepository
from app.jobs.structure import (
    MESH_CLEANUP_DIR,
    MESH_CLEANUP_REJECTED_PLY,
    MESH_CLEANUP_REPORT_FILE,
    MESH_FORMATS,
    MESH_PLY_FILE,
    camera_transforms_file,
    job_root_path,
)
from app.models.job import Job, utc_now_iso
from app.pipeline.pipeline_manager import PipelineControlError

logger = get_logger(__name__)


def parameters_from_settings(settings: Settings) -> CleanupParameters:
    return CleanupParameters(
        taubin_iterations=settings.mesh_cleanup_taubin_iterations,
        taubin_lambda=settings.mesh_cleanup_taubin_lambda,
        taubin_nu=settings.mesh_cleanup_taubin_nu,
        smooth_min_component_faces=settings.mesh_cleanup_smooth_min_component_faces,
        min_component_faces=settings.mesh_cleanup_min_component_faces,
        decimate_min_faces=settings.mesh_cleanup_decimate_min_faces,
        decimate_max_faces=settings.mesh_cleanup_decimate_max_faces,
    )


def _within(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def verify_mesh_file(path: Path, expected_faces: int | None = None) -> dict[str, Any]:
    """Re-load an exported mesh file and check it is complete and finite."""
    if not path.is_file() or path.stat().st_size == 0:
        raise MeshCleanupError(f"{path.name} was not written")
    loaded = trimesh.load(str(path), force="mesh", process=False)
    vertices = np.asarray(loaded.vertices)
    faces = np.asarray(loaded.faces)
    if len(vertices) == 0 or len(faces) == 0:
        raise MeshCleanupError(f"{path.name} contains no geometry")
    if not np.isfinite(vertices).all():
        raise MeshCleanupError(f"{path.name} contains NaN/inf vertices")
    if expected_faces is not None and len(faces) != expected_faces:
        raise MeshCleanupError(
            f"{path.name} has {len(faces)} faces after re-loading, expected {expected_faces}"
        )
    return {"bytes": path.stat().st_size, "vertices": int(len(vertices)), "faces": int(len(faces))}


class TrimeshMeshCleanupEngine(MeshCleanupEngine):
    """Validate, repair, smooth and decimate the Stage 5 mesh with trimesh."""

    name = "trimesh"

    def __init__(
        self,
        settings: Settings | None = None,
        repository: JobRepository | None = None,
        params: CleanupParameters | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._repository = repository or JobRepository(self._settings)
        self._params = params or parameters_from_settings(self._settings)

    def source_paths(self, job: Job) -> tuple[Path, Path] | None:
        """Return (run directory, source PLY) for the job's Stage 5 mesh, if it is safe."""
        if not job.mesh_path:
            return None
        root = job_root_path(self._repository.jobs_root, job.id)
        run_dir = (root / Path(job.mesh_path)).parent
        source = run_dir / MESH_PLY_FILE
        if not _within(root, run_dir) or not _within(root, source):
            return None
        return run_dir, source

    def validate(self, job: Job) -> MeshCleanupResult:
        try:
            self._params.validate()
        except ValueError as exc:
            return MeshCleanupResult(False, f"Invalid cleanup parameters: {exc}", "INVALID_PARAMETERS")
        paths = self.source_paths(job)
        if paths is None:
            return MeshCleanupResult(
                False,
                "No Stage 5 mesh is recorded for this job. Run mesh generation first.",
                "SOURCE_MESH_MISSING",
            )
        _, source = paths
        if not source.is_file() or source.stat().st_size == 0:
            return MeshCleanupResult(
                False, f"Stage 5 source mesh not found: {source.name}", "SOURCE_MESH_MISSING"
            )
        return MeshCleanupResult(True, "Validation passed.", data={"source": str(source)})

    def clean(
        self,
        job: Job,
        *,
        log: LogCallback | None = None,
        on_progress: ProgressCallback | None = None,
        check_control: ControlCallback | None = None,
    ) -> MeshCleanupResult:
        validation = self.validate(job)
        if not validation.success:
            return validation

        emit = _make_logger(log)
        progress = on_progress or (lambda _value: None)
        check = check_control or (lambda: None)

        root = job_root_path(self._repository.jobs_root, job.id)
        run_dir, source = self.source_paths(job)  # type: ignore[misc]
        cleanup_id = utc_now_iso().replace(":", "").replace("+", "_").replace(".", "_")
        cleanup_root = run_dir / MESH_CLEANUP_DIR
        final_dir = cleanup_root / cleanup_id
        temp_dir = cleanup_root / f".tmp-{cleanup_id}-{uuid.uuid4().hex[:8]}"

        try:
            check()
            emit(f"Loading Stage 5 mesh {source.relative_to(root)}")
            mesh = trimesh.load(str(source), force="mesh", process=False)
            progress(10)

            check()
            emit(
                f"Cleaning {len(mesh.vertices)} vertices / {len(mesh.faces)} faces "
                f"(params: {json.dumps(self._params.to_dict())})"
            )
            outcome = clean_mesh(mesh, self._params)
            progress(60)
            for name, info in outcome.steps.items():
                emit(f"{name}: {json.dumps(info)}")
            for warning in outcome.warnings:
                emit(warning, "warn")

            check()
            box, box_note = mesh_diagnostics.resolve_extraction_box(
                run_dir,
                camera_transforms_file(self._repository.jobs_root, job.id),
                self._settings.mesh_resolution,
            )
            clipping = {
                "box_note": box_note,
                "input": mesh_diagnostics.safe_clipping_diagnostics(mesh.vertices, mesh.faces, box),
                "output": mesh_diagnostics.safe_clipping_diagnostics(
                    outcome.mesh.vertices, outcome.mesh.faces, box
                ),
            }
            emit("Input " + mesh_diagnostics.log_line(clipping["input"]))
            emit("Output " + mesh_diagnostics.log_line(clipping["output"]))

            gate = outcome.safety_gate
            rejected = gate.get("decision") == "rejected"
            if rejected:
                for reason in gate["reasons"]:
                    emit(f"Topology safety gate: {reason}", "warn")
                emit(
                    "Topology safety gate REJECTED the cleaned mesh; the original Stage 5 mesh "
                    f"({source.relative_to(root)}) will be used. The rejected result is kept for "
                    f"inspection as {MESH_CLEANUP_REJECTED_PLY} and is not exported.",
                    "warn",
                )
            else:
                emit(
                    "Topology safety gate accepted the cleaned mesh "
                    f"(new boundary edges {gate.get('new_boundary_edges', 0)}, "
                    f"new non-manifold edges {gate.get('new_nonmanifold_edges', 0)})."
                )

            check()
            temp_dir.mkdir(parents=True, exist_ok=False)
            files: dict[str, dict[str, Any]] = {}
            rejected_files: dict[str, dict[str, Any]] = {}
            expected_faces = len(outcome.mesh.faces)
            if rejected:
                path = temp_dir / MESH_CLEANUP_REJECTED_PLY
                outcome.mesh.export(str(path), file_type="ply")
                info = verify_mesh_file(path, expected_faces)
                rejected_files["ply"] = {"path": str((final_dir / path.name).relative_to(root)), **info}
                progress(95)
            else:
                for index, fmt in enumerate(MESH_FORMATS):
                    check()
                    path = temp_dir / f"mesh.{fmt}"
                    emit(f"Exporting cleaned {fmt.upper()}...")
                    outcome.mesh.export(str(path), file_type=fmt)
                    info = verify_mesh_file(path, expected_faces)
                    files[fmt] = {"path": str((final_dir / path.name).relative_to(root)), **info}
                    progress(65 + 10 * (index + 1))

            report = {
                "status": "rejected" if rejected else "succeeded",
                "cleanup_id": cleanup_id,
                "completed_at": utc_now_iso(),
                "source": {
                    "dir": str(run_dir.relative_to(root)),
                    "ply": str(source.relative_to(root)),
                    "vertices": int(outcome.input_validation.vertices),
                    "faces": int(outcome.input_validation.faces),
                },
                "output": {
                    "dir": str(final_dir.relative_to(root)),
                    "vertices": int(len(outcome.mesh.vertices)),
                    "faces": expected_faces,
                    "files": files,
                    **({"rejected_files": rejected_files} if rejected else {}),
                },
                "parameters": self._params.to_dict(),
                "steps": outcome.steps,
                "validation": {
                    "input": outcome.input_validation.to_dict(),
                    "reference_after_floater_removal": (
                        outcome.reference_validation.to_dict() if outcome.reference_validation else None
                    ),
                    "output": outcome.output_validation.to_dict(),
                },
                "safety_gate": gate,
                "clipping": clipping,
                "warnings": outcome.warnings,
            }
            if rejected:
                report["fallback"] = {
                    "variant": "original",
                    "mesh": str(source.relative_to(root)),
                    "reason": "; ".join(gate["reasons"]),
                }
            # Strict JSON: NaN/Infinity become null and are counted in the report (never silent).
            report, report_text = mesh_diagnostics.strict_json_document(report)
            if report.get("non_finite_values_replaced"):
                emit(
                    f"Cleanup report contained {report['non_finite_values_replaced']} non-finite values; "
                    "they are written as null",
                    "warn",
                )
            (temp_dir / MESH_CLEANUP_REPORT_FILE).write_text(report_text, encoding="utf-8")
            check()
            # Publish atomically: only a fully written and verified directory gets its final name.
            temp_dir.rename(final_dir)
            progress(100)
            if rejected:
                emit(
                    f"Cleanup rejected: {report['source']['faces']} -> {expected_faces} faces failed the "
                    f"topology safety gate; report written to {final_dir.relative_to(root)}",
                    "warn",
                )
                return MeshCleanupResult(
                    True,
                    "Mesh cleanup rejected by the topology safety gate; the original Stage 5 mesh is used.",
                    data=report,
                )
            emit(
                f"Cleanup complete: {report['source']['faces']} -> {expected_faces} faces, "
                f"written to {final_dir.relative_to(root)}"
            )
            return MeshCleanupResult(True, "Mesh cleanup complete.", data=report)
        except PipelineControlError:
            _discard(temp_dir)
            raise
        except MeshCleanupError as exc:
            _discard(temp_dir)
            emit(f"Mesh cleanup failed: {exc}", "error")
            return MeshCleanupResult(False, str(exc), "CLEANUP_FAILED")
        except Exception as exc:  # unexpected trimesh/IO failure: keep originals, report clearly
            _discard(temp_dir)
            logger.exception("Mesh cleanup failed | job_id=%s", job.id)
            emit(f"Mesh cleanup failed: {exc}", "error")
            return MeshCleanupResult(False, f"Mesh cleanup failed: {exc}", "CLEANUP_FAILED")


def _discard(temp_dir: Path) -> None:
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)


def _make_logger(log: LogCallback | None) -> Callable[..., None]:
    def emit(message: str, level: str = "info") -> None:
        if log is None:
            return
        try:
            log(message, level)
        except TypeError:
            log(message)

    return emit

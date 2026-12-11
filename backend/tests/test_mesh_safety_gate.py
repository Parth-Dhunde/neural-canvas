"""Tests for the Stage 6 topology safety gate and the fallback to the original Stage 5 mesh.

Deterministic and CPU-only. Real decimation is replaced by small, explicit stand-ins where a test
needs cleanup to open holes or add non-manifold edges; the gate only sees the topology.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
import trimesh

from app.core.config import Settings
from app.engines import mesh_diagnostics
from app.engines.mesh_cleanup import processing
from app.engines.mesh_cleanup.processing import (
    CleanupParameters,
    ValidationReport,
    clean_mesh,
    evaluate_safety_gate,
)
from app.engines.mesh_cleanup.trimesh_cleanup import TrimeshMeshCleanupEngine
from app.jobs.pipeline_repository import PipelineRepository
from app.jobs.repository import JobRepository
from app.models.job import Job
from app.pipeline.pipeline_manager import PipelineManager
from app.pipeline.pipeline_state import PipelineState
from app.pipeline.stage_registry import StageRegistry
from app.pipeline.stages.export_stage import ExportStage
from app.pipeline.stages.mesh_cleanup_stage import MeshCleanupStage
from app.services.export_service import ExportService, cleanup_is_current, cleanup_rejected_is_current
from app.services.mesh_cleanup_service import MeshCleanupService

JOB_ID = "job_000701"
RUN = "2026-12-11T090000_000000_0000"
# Small decimation floor so the 5,120-face test sphere is decimated (validate() requires >= 1).
DECIMATING = CleanupParameters(decimate_min_faces=1_000, decimate_max_faces=250_000)


def _report(
    boundary: int = 0, nonmanifold: int = 0, faces: int = 100, closed: int = 1, loops: int | None = None
) -> ValidationReport:
    return ValidationReport(
        faces=faces, boundary_edges=boundary, nonmanifold_edges=nonmanifold, components=closed,
        boundary_loops=(1 if boundary else 0) if loops is None else loops,
        closed_components=closed, watertight=boundary == 0 and nonmanifold == 0, usable=True,
    )


def _sphere(subdivisions: int = 4) -> trimesh.Trimesh:
    s = trimesh.creation.icosphere(subdivisions=subdivisions)
    colors = np.tile(np.array([[200, 120, 40, 255]], dtype=np.uint8), (len(s.vertices), 1))
    return trimesh.Trimesh(vertices=s.vertices, faces=s.faces, vertex_colors=colors, process=False)


def _sphere_and_piece() -> trimesh.Trimesh:
    """A closed sphere plus a separate closed 20-face piece (kept by the 12-face floater rule)."""
    s = _sphere()
    ico = trimesh.creation.icosahedron()
    vertices = np.vstack([s.vertices, ico.vertices * 0.2 + [3.0, 0.0, 0.0]])
    faces = np.vstack([s.faces, ico.faces + len(s.vertices)])
    colors = np.tile(np.array([[200, 120, 40, 255]], dtype=np.uint8), (len(vertices), 1))
    return trimesh.Trimesh(vertices=vertices, faces=faces, vertex_colors=colors, process=False)


def _open_sphere(holes: int) -> trimesh.Trimesh:
    """Sphere with ``holes`` faces removed far apart: 3 open edges per removed face."""
    s = _sphere()
    drop = np.linspace(0, len(s.faces) - 1, holes).astype(int)
    keep = np.ones(len(s.faces), bool)
    keep[drop] = False
    return trimesh.Trimesh(vertices=s.vertices, faces=s.faces[keep], vertex_colors=s.visual.vertex_colors, process=False)


def _punch_holes(count: int):
    """Stand-in for decimation that removes ``count`` spread-out faces (opens 3 edges each)."""

    def decimate(mesh: trimesh.Trimesh, target_faces: int) -> trimesh.Trimesh:
        faces = np.asarray(mesh.faces)
        keep = np.ones(len(faces), bool)
        keep[np.linspace(1, len(faces) - 2, count).astype(int)] = False
        return trimesh.Trimesh(vertices=mesh.vertices, faces=faces[keep], vertex_colors=mesh.visual.vertex_colors, process=False)

    return decimate


def _attach_tetra_on_an_edge(mesh: trimesh.Trimesh, target_faces: int) -> trimesh.Trimesh:
    """Stand-in for decimation that folds geometry onto an existing edge (like collapsing a thin
    part): a closed tetrahedron sharing one sphere edge, so that edge has 4 faces (non-manifold)
    and no edge becomes open. The separate closed piece is dropped (no holes) so the face count
    still goes down, as decimation requires."""
    faces = np.asarray(mesh.faces)
    vertices = np.asarray(mesh.vertices)
    labels = trimesh.graph.connected_component_labels(mesh.face_adjacency, node_count=len(faces))
    main = np.argmax(np.bincount(labels))
    keep = labels == main  # drop the extra closed piece(s): fewer faces, no holes
    a, b = faces[keep][0][:2]
    c, d = len(vertices), len(vertices) + 1
    mid = (vertices[a] + vertices[b]) / 2
    new_vertices = np.vstack([vertices, mid * 1.3, mid * 1.3 + [0.05, 0.05, 0.0]])
    tetra = np.array([[a, b, c], [b, a, d], [a, c, d], [b, d, c]])
    colors = np.vstack([mesh.visual.vertex_colors, np.tile(mesh.visual.vertex_colors[:1], (2, 1))])
    return trimesh.Trimesh(vertices=new_vertices, faces=np.vstack([faces[keep], tetra]), vertex_colors=colors, process=False)


# ---------------------------------------------------------------- gate decisions (pure)


def test_gate_accepts_unchanged_topology() -> None:
    gate = evaluate_safety_gate(_report(), _report(), _report(faces=60))
    assert gate["decision"] == "accepted" and gate["reasons"] == []
    assert gate["new_boundary_edges"] == 0 and gate["new_nonmanifold_edges"] == 0


def test_gate_accepts_preexisting_defects_that_cleanup_does_not_worsen() -> None:
    gate = evaluate_safety_gate(_report(12, 5), _report(12, 5), _report(12, 5, faces=50))
    assert gate["decision"] == "accepted"
    # Floater removal deleted some open pieces; what remains is not worse.
    assert evaluate_safety_gate(_report(12, 5), _report(6, 2), _report(6, 2))["decision"] == "accepted"


def test_gate_rejects_new_boundary_edges() -> None:
    gate = evaluate_safety_gate(_report(0), _report(0), _report(9))
    assert gate["decision"] == "rejected" and gate["new_boundary_edges"] == 9
    assert "9 new boundary edges" in gate["reasons"][0]
    assert "new holes (boundary loops)" in gate["reasons"][1]


def test_gate_rejects_new_nonmanifold_edges() -> None:
    gate = evaluate_safety_gate(_report(0, 0), _report(0, 0), _report(0, 3))
    assert gate["decision"] == "rejected" and gate["new_nonmanifold_edges"] == 3
    assert "non-manifold" in gate["reasons"][0]


def test_gate_has_no_size_based_allowance() -> None:
    # Two folded edges in a 55k-face result are still a regression (the ship full-box case).
    gate = evaluate_safety_gate(_report(0, 0, 61_000), _report(0, 0, 60_500), _report(0, 2, 55_000))
    assert gate["decision"] == "rejected" and gate["new_nonmanifold_edges"] == 2


def test_gate_sees_new_holes_hidden_behind_removed_floaters() -> None:
    # Input 900 open edges, floater removal leaves 600, decimation ends at 753: the net count fell
    # below the input, but 153 open edges were added to the kept geometry.
    gate = evaluate_safety_gate(_report(900), _report(600), _report(753))
    assert gate["decision"] == "rejected" and gate["new_boundary_edges"] == 153


def test_gate_sees_a_new_hole_when_decimation_also_shortens_an_existing_rim() -> None:
    # A clipped mesh: one cut rim of 836 edges. Decimation simplifies the rim to 750 edges and opens
    # one 3-edge hole elsewhere: fewer open edges overall (753), but one more boundary loop.
    gate = evaluate_safety_gate(_report(900, loops=3), _report(836, loops=1), _report(753, loops=2))
    assert gate["new_boundary_edges"] == 0 and gate["new_boundary_loops"] == 1
    assert gate["decision"] == "rejected" and gate["reasons"] == [
        "cleanup opened 1 new holes (boundary loops): output has 2, input 3, after floater removal 1"
    ]
    # The same rim simplification without a new hole is accepted.
    assert evaluate_safety_gate(_report(900, loops=3), _report(836, loops=1), _report(750, loops=1))["decision"] == "accepted"


# ---------------------------------------------------------------- clean_mesh records the gate


def test_clean_mesh_accepts_a_normal_cleanup_and_records_the_reference() -> None:
    outcome = clean_mesh(_sphere(), DECIMATING)
    assert outcome.steps["decimation"]["applied"] is True
    assert outcome.reference_validation is not None and outcome.reference_validation.boundary_edges == 0
    assert outcome.safety_gate["decision"] == "accepted"


def test_clean_mesh_rejects_cleanup_that_opens_holes(monkeypatch) -> None:
    monkeypatch.setattr(processing, "decimate_mesh", _punch_holes(5))
    outcome = clean_mesh(_sphere(), DECIMATING)
    assert outcome.safety_gate["decision"] == "rejected"
    assert outcome.safety_gate["new_boundary_edges"] == 15
    assert outcome.output_validation.boundary_edges == 15


def test_clean_mesh_rejects_cleanup_that_adds_nonmanifold_edges(monkeypatch) -> None:
    monkeypatch.setattr(processing, "decimate_mesh", _attach_tetra_on_an_edge)
    outcome = clean_mesh(_sphere_and_piece(), DECIMATING)
    assert outcome.output_validation.boundary_edges == 0
    assert outcome.output_validation.nonmanifold_edges == 1
    assert outcome.safety_gate["decision"] == "rejected"
    assert outcome.safety_gate["new_nonmanifold_edges"] == 1 and outcome.safety_gate["new_boundary_edges"] == 0


def test_preexisting_holes_that_cleanup_keeps_are_accepted() -> None:
    mesh = _open_sphere(holes=4)  # 12 open edges before cleanup; no decimation (below the floor)
    outcome = clean_mesh(mesh, CleanupParameters())
    assert outcome.input_validation.boundary_edges == 12 == outcome.output_validation.boundary_edges
    assert outcome.input_validation.boundary_loops == 4 == outcome.output_validation.boundary_loops
    assert outcome.safety_gate["decision"] == "accepted"


def test_gate_does_not_change_the_cleaned_mesh() -> None:
    # The same cleanup with the gate measurement in place gives the same geometry as the steps alone.
    mesh = _sphere()
    outcome = clean_mesh(mesh, DECIMATING)
    again = clean_mesh(mesh, DECIMATING)
    assert np.array_equal(outcome.mesh.faces, again.mesh.faces)
    assert np.allclose(outcome.mesh.vertices, again.mesh.vertices)
    assert len(outcome.mesh.faces) == outcome.steps["decimation"]["faces_after"]


# ---------------------------------------------------------------- engine, service, export, stages


def _strict_loads(text: str):
    """json.loads that rejects NaN/Infinity (not valid JSON)."""

    def reject(token: str):
        raise ValueError(f"non-standard JSON constant {token}")

    return json.loads(text, parse_constant=reject)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def env(tmp_path: Path):
    settings = Settings(JOBS_ROOT=str(tmp_path / "jobs"))
    repository = JobRepository(settings=settings)
    repository.create_folder_structure(JOB_ID)
    root = repository.jobs_root / JOB_ID
    run_dir = root / "meshes" / RUN
    run_dir.mkdir(parents=True)
    mesh = _sphere_and_piece()
    for fmt in ("ply", "obj", "glb"):
        mesh.export(str(run_dir / f"mesh.{fmt}"), file_type=fmt)
    transforms = root / "camera" / "transforms" / "transforms.json"
    transforms.parent.mkdir(parents=True, exist_ok=True)
    transforms.write_text(json.dumps({"aabb_scale": 4, "frames": []}))
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=3, mesh_path=f"meshes/{RUN}/mesh.glb"))
    originals = {p.name: _sha(p) for p in run_dir.iterdir()}
    return settings, repository, run_dir, originals


def _service(settings: Settings, repository: JobRepository) -> MeshCleanupService:
    return MeshCleanupService(
        repository, TrimeshMeshCleanupEngine(settings=settings, repository=repository, params=DECIMATING)
    )


def test_accepted_cleanup_keeps_existing_outputs_and_adds_gate_and_clipping(env) -> None:
    settings, repository, run_dir, originals = env
    summary = asyncio.run(_service(settings, repository).clean(JOB_ID))
    assert summary["status"] == "succeeded"
    assert summary["safety_gate"]["decision"] == "accepted"
    assert summary["clipping"]["input"]["verdict"] == "clear"
    assert summary["clipping"]["output"]["verdict"] == "clear"
    assert "derived from transforms.json" in summary["clipping"]["box_note"]
    out_dir = repository.jobs_root / JOB_ID / summary["output"]["dir"]
    assert sorted(p.name for p in out_dir.iterdir()) == ["cleanup.json", "mesh.glb", "mesh.obj", "mesh.ply"]
    report = _strict_loads((out_dir / "cleanup.json").read_text())
    assert report["status"] == "succeeded" and "fallback" not in report
    assert report["validation"]["reference_after_floater_removal"]["boundary_edges"] == 0
    job = repository.get(JOB_ID)
    assert cleanup_is_current(job) and not cleanup_rejected_is_current(job)
    assert ExportService(repository).manifest(job)["preferred"] == "cleaned"
    assert {p.name: _sha(p) for p in run_dir.iterdir() if p.is_file()} == originals


def test_rejected_cleanup_falls_back_to_the_original_and_says_so(env, monkeypatch) -> None:
    settings, repository, run_dir, originals = env
    monkeypatch.setattr(processing, "decimate_mesh", _punch_holes(5))
    logs: list[tuple[str, str]] = []
    summary = asyncio.run(
        _service(settings, repository).clean(JOB_ID, log=lambda m, level="info": logs.append((m, level)))
    )

    # Decision, reason and before/after metrics are recorded.
    assert summary["status"] == "rejected"
    assert summary["safety_gate"]["decision"] == "rejected"
    assert summary["safety_gate"]["new_boundary_edges"] == 15
    assert summary["safety_gate"]["topology"]["input"]["boundary_edges"] == 0
    assert summary["safety_gate"]["topology"]["output"]["boundary_edges"] == 15
    assert summary["safety_gate"]["topology"]["output"]["boundary_loops"] == 5
    assert summary["fallback"] == {
        "variant": "original",
        "mesh": f"meshes/{RUN}/mesh.ply",
        "reason": "; ".join(summary["safety_gate"]["reasons"]),
    }
    assert any(level == "warn" and "REJECTED" in message for message, level in logs)

    # Only the report and the rejected PLY are written; nothing exportable.
    out_dir = repository.jobs_root / JOB_ID / summary["output"]["dir"]
    assert sorted(p.name for p in out_dir.iterdir()) == ["cleanup.json", "rejected_mesh.ply"]
    assert summary["output"]["files"] == {}
    report = _strict_loads((out_dir / "cleanup.json").read_text())
    assert report["status"] == "rejected" and report["output"]["rejected_files"]["ply"]["faces"] > 0

    # Exports use the untouched Stage 5 mesh and explain why.
    job = repository.get(JOB_ID)
    assert job.mesh_cleanup["status"] == "rejected"
    assert cleanup_rejected_is_current(job) and not cleanup_is_current(job)
    manifest = ExportService(repository).manifest(job)
    assert manifest["preferred"] == "original"
    assert manifest["variants"]["cleaned"]["formats"] == {}
    assert "rejected by the topology safety gate" in manifest["variants"]["cleaned"]["unavailable_reason"]
    assert {p.name: _sha(p) for p in run_dir.iterdir() if p.is_file()} == originals


def test_rejection_keeps_pointing_at_the_previous_accepted_cleanup(env, monkeypatch) -> None:
    settings, repository, _, _ = env
    first = asyncio.run(_service(settings, repository).clean(JOB_ID))
    monkeypatch.setattr(processing, "decimate_mesh", _punch_holes(5))
    rejected = asyncio.run(_service(settings, repository).clean(JOB_ID))
    assert rejected["status"] == "rejected"
    assert repository.get(JOB_ID).mesh_cleanup["previous_success"]["cleanup_id"] == first["cleanup_id"]
    # The earlier accepted outputs are not used for the current export (the latest run decides).
    assert ExportService(repository).manifest(repository.get(JOB_ID))["preferred"] == "original"


def _manager(settings: Settings, repository: JobRepository) -> tuple[PipelineManager, PipelineState]:
    state = PipelineState(PipelineRepository(settings))
    registry = StageRegistry(
        stages=[
            MeshCleanupStage(service=_service(settings, repository), pipeline_state=state),
            ExportStage(service=ExportService(repository), repository=repository, pipeline_state=state),
        ]
    )
    manager = PipelineManager(registry=registry, state=state, repository=repository)
    document = manager.initialize(JOB_ID)
    for stage in document["stages"]:
        if stage["id"] <= 5:
            stage.update(status="completed", progress=100)
    state.save(JOB_ID, document)
    return manager, state


def test_stage6_rejection_then_stage7_exports_the_original(env, monkeypatch) -> None:
    settings, repository, _, _ = env
    monkeypatch.setattr(processing, "decimate_mesh", _attach_tetra_on_an_edge)
    manager, state = _manager(settings, repository)
    assert asyncio.run(manager.run_stage(JOB_ID, 6)).stopped_reason == "completed"
    assert asyncio.run(manager.run_stage(JOB_ID, 7)).stopped_reason == "completed"
    statuses = {s["id"]: s for s in state.load(JOB_ID)["stages"]}
    assert statuses[6]["status"] == "completed" and statuses[7]["status"] == "completed"
    job = repository.get(JOB_ID)
    assert job.mesh_cleanup["status"] == "rejected"
    assert job.mesh_cleanup["safety_gate"]["new_nonmanifold_edges"] == 1
    assert job.exports["preferred"] == "original"
    assert job.exports["available"] == {"cleaned": [], "original": ["ply", "obj", "glb"]}


def test_stage7_still_fails_when_a_rejected_cleanup_has_no_usable_original(env, monkeypatch) -> None:
    settings, repository, run_dir, _ = env
    monkeypatch.setattr(processing, "decimate_mesh", _punch_holes(5))
    manager, state = _manager(settings, repository)
    asyncio.run(manager.run_stage(JOB_ID, 6))
    (run_dir / "mesh.glb").write_bytes(b"corrupted")
    result = asyncio.run(manager.run_stage(JOB_ID, 7))
    assert result.stopped_reason == "stage_failed"
    assert "glb" in state.load(JOB_ID)["execution"]["last_error"]


def test_stage7_still_fails_when_the_latest_cleanup_failed(env) -> None:
    settings, repository, _, _ = env
    manager, state = _manager(settings, repository)
    asyncio.run(manager.run_stage(JOB_ID, 6))
    repository.update(JOB_ID, mesh_cleanup={"status": "failed", "error": "boom"})
    result = asyncio.run(manager.run_stage(JOB_ID, 7))
    assert result.stopped_reason == "stage_failed"
    assert "cleanup failed: boom" in state.load(JOB_ID)["execution"]["last_error"]


def test_cleanup_report_is_strict_json_when_diagnostics_are_non_finite(env, monkeypatch) -> None:
    settings, repository, run_dir, originals = env
    real = mesh_diagnostics.safe_clipping_diagnostics

    def with_non_finite(vertices, faces, box):
        report = real(vertices, faces, box)
        report["main_component"]["min_clearance_cells"] = float("-inf")
        report["mesh_bounds"]["lo"][1] = float("nan")
        return report

    monkeypatch.setattr(mesh_diagnostics, "safe_clipping_diagnostics", with_non_finite)
    logs: list[tuple[str, str]] = []
    summary = asyncio.run(
        _service(settings, repository).clean(JOB_ID, log=lambda m, level="info": logs.append((m, level)))
    )
    out_dir = repository.jobs_root / JOB_ID / summary["output"]["dir"]
    report = _strict_loads((out_dir / "cleanup.json").read_text())
    assert report["non_finite_values_replaced"] == 4  # 2 values each in the input and output reports
    assert report["clipping"]["input"]["main_component"]["min_clearance_cells"] is None
    assert report["clipping"]["output"]["mesh_bounds"]["lo"][1] is None
    # Finite numbers and the decision are untouched; the stored summary is strict too.
    assert report["status"] == "succeeded" and report["safety_gate"]["decision"] == "accepted"
    assert report["clipping"]["output"]["verdict"] == "clear"
    json.dumps(repository.get(JOB_ID).mesh_cleanup, allow_nan=False)
    assert any(level == "warn" and "4 non-finite values" in m for m, level in logs)

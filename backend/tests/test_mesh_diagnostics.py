"""Tests for extraction-box clipping diagnostics (Stage 5 and Stage 6 reporting).

Synthetic meshes only; deterministic and CPU-only. A marching-cubes surface cut by the extraction
box ends in an open rim lying exactly on the box face, which is what ``_cut_cube`` builds.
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
from app.engines import mesh_diagnostics as md
from app.engines.instant_ngp.validation import InstantNGPValidationResult
from app.engines.mesh_generation import instant_ngp_mesh
from app.engines.mesh_generation.instant_ngp_mesh import InstantNGPMeshGenerationEngine
from app.jobs.repository import JobRepository
from app.models.job import Job
from app.services.mesh_generation_service import MeshGenerationService

BOX = md.ExtractionBox(lo=(-2.0, -2.0, -2.0), hi=(2.0, 2.0, 2.0), resolution=41, source="test")  # cell 0.1


def _cut_cube(subdivisions: int = 4, open_face_x: float = 0.5, size: float = 1.0) -> trimesh.Trimesh:
    """A subdivided cube centred so its +x side sits at ``open_face_x``, with that side removed:
    an open rim of 4 * 2**subdivisions edges lies exactly on the plane x = open_face_x."""
    cube = trimesh.creation.box(extents=(size, size, size))
    for _ in range(subdivisions):
        cube = cube.subdivide()
    cube.vertices = cube.vertices + [open_face_x - size / 2, 0, 0]
    centres = cube.triangles_center
    keep = ~np.isclose(centres[:, 0], open_face_x)
    return trimesh.Trimesh(vertices=cube.vertices, faces=cube.faces[keep], process=False)


def _sphere(radius: float = 1.0, centre=(0.0, 0.0, 0.0), subdivisions: int = 4) -> trimesh.Trimesh:
    s = trimesh.creation.icosphere(subdivisions=subdivisions, radius=radius)
    return trimesh.Trimesh(vertices=s.vertices + np.asarray(centre), faces=s.faces, process=False)


def _concat(*meshes: trimesh.Trimesh) -> trimesh.Trimesh:
    vertices, faces, offset = [], [], 0
    for m in meshes:
        vertices.append(np.asarray(m.vertices))
        faces.append(np.asarray(m.faces) + offset)
        offset += len(m.vertices)
    return trimesh.Trimesh(vertices=np.vstack(vertices), faces=np.vstack(faces), process=False)


# ---------------------------------------------------------------- classification


def test_closed_mesh_well_inside_the_box_is_clear() -> None:
    sphere = _sphere()  # 5120 faces, radius 1 inside +-2 (10 cells of clearance)
    report = md.clipping_diagnostics(sphere.vertices, sphere.faces, BOX)
    assert report["verdict"] == "clear"
    assert report["boundary_edges"] == 0 and report["nonmanifold_edges"] == 0
    assert report["open_edges_on_box"] == 0 and report["open_edges_elsewhere"] == 0
    assert report["main_component"]["affected"] is False
    assert report["main_component"]["min_clearance_cells"] >= 9.99
    assert all(not face["mesh_bounds_near"] for face in report["box_faces"].values())


def test_open_edges_on_a_box_face_are_reported_as_clipping() -> None:
    cut = _cut_cube(subdivisions=4, open_face_x=2.0)  # rim on the +x box face
    report = md.clipping_diagnostics(cut.vertices, cut.faces, BOX)
    assert report["verdict"] == "clipped"
    assert "+x" in report["reason"]
    assert report["boundary_edges"] == 4 * 2**4 == report["open_edges_on_box"]
    assert report["box_faces"]["+x"]["open_edges"] == 64
    assert report["box_faces"]["+x"]["open_edges_main"] == 64
    assert all(report["box_faces"][f]["open_edges"] == 0 for f in md.BOX_FACES if f != "+x")
    assert report["main_component"]["affected"] is True
    assert report["box_faces"]["+x"]["main_clearance_cells"] == pytest.approx(0.0, abs=1e-6)
    assert report["box_faces"]["+x"]["mesh_bounds_near"] is True
    assert report["pieces_cut_by_box"] == {"significant": 1, "floaters": 0, "floater_faces": 0}


def test_open_edges_away_from_the_box_are_not_clipping() -> None:
    hole = _cut_cube(subdivisions=4, open_face_x=0.5)  # same rim, but 15 cells inside the box
    report = md.clipping_diagnostics(hole.vertices, hole.faces, BOX)
    assert report["boundary_edges"] == 64
    assert report["open_edges_on_box"] == 0 and report["open_edges_elsewhere"] == 64
    assert report["verdict"] == "clear"


def test_floater_cut_at_the_box_does_not_make_the_main_object_clipped() -> None:
    main = _sphere()  # 5120 faces, clear of the box
    floater = _cut_cube(subdivisions=1, open_face_x=2.0, size=0.2)  # 40-face speck cut at +x
    mesh = _concat(main, floater)
    report = md.clipping_diagnostics(mesh.vertices, mesh.faces, BOX)
    assert report["verdict"] == "floaters_at_box"
    assert report["box_faces"]["+x"]["open_edges"] == 8
    assert report["box_faces"]["+x"]["open_edges_significant"] == 0
    assert report["box_faces"]["+x"]["open_edges_main"] == 0
    assert report["pieces_cut_by_box"] == {"significant": 0, "floaters": 1, "floater_faces": 40}
    assert report["main_component"]["affected"] is False
    assert report["main_component"]["min_clearance_cells"] >= 9.99
    assert report["box_faces"]["+x"]["mesh_bounds_near"] is True  # bounds reach the box, the object does not


def test_large_secondary_piece_cut_at_the_box_counts_as_clipping() -> None:
    main = _sphere(radius=0.8, centre=(-1.0, 0.0, 0.0))  # 5120 faces
    part = _cut_cube(subdivisions=4, open_face_x=2.0, size=0.6)  # 2560 faces: >= 1000 and >= 1%
    mesh = _concat(main, part)
    report = md.clipping_diagnostics(mesh.vertices, mesh.faces, BOX)
    assert report["verdict"] == "clipped"
    assert report["significant_components"] == 2
    assert report["box_faces"]["+x"]["open_edges_significant"] == 64
    assert report["box_faces"]["+x"]["open_edges_main"] == 0


def test_main_piece_within_one_cell_but_not_cut_is_near_box() -> None:
    sphere = _sphere(radius=1.0, centre=(0.95, 0.0, 0.0))  # +x extreme at 1.95: half a cell from the face
    report = md.clipping_diagnostics(sphere.vertices, sphere.faces, BOX)
    assert report["verdict"] == "near_box"
    assert report["boundary_edges"] == 0
    assert report["main_component"]["affected"] is True


def test_nonmanifold_edges_are_counted() -> None:
    sphere = _sphere(subdivisions=2)
    a, b = sphere.faces[0][:2]
    extra = np.array([[a, b, len(sphere.vertices)]])  # third face on an existing edge
    vertices = np.vstack([sphere.vertices, [[0.0, 0.0, 1.5]]])
    report = md.clipping_diagnostics(vertices, np.vstack([sphere.faces, extra]), BOX)
    assert report["nonmanifold_edges"] == 1


def test_diagnostics_never_modify_the_input() -> None:
    cut = _cut_cube(open_face_x=2.0)
    vertices, faces = np.asarray(cut.vertices).copy(), np.asarray(cut.faces).copy()
    md.clipping_diagnostics(cut.vertices, cut.faces, BOX)
    md.clipping_diagnostics(vertices, faces, None)
    assert np.array_equal(cut.vertices, vertices) and np.array_equal(cut.faces, faces)


def test_without_a_box_only_topology_is_reported() -> None:
    cut = _cut_cube()
    report = md.clipping_diagnostics(cut.vertices, cut.faces, None)
    assert report["verdict"] == "box_unknown"
    assert report["boundary_edges"] == 64 and "box_faces" not in report


def test_empty_mesh_and_errors_are_reported_not_raised() -> None:
    assert md.clipping_diagnostics(np.zeros((0, 3)), np.zeros((0, 3), int), BOX)["verdict"] == "empty"
    report = md.safe_clipping_diagnostics("not an array", None, BOX)
    assert report["verdict"] == "error" and report["error"]
    assert "unavailable" in md.log_line(report)


def test_summary_and_log_line_are_compact() -> None:
    cut = _cut_cube(open_face_x=2.0)
    report = md.clipping_diagnostics(cut.vertices, cut.faces, BOX)
    summary = md.summarize(report)
    assert summary["verdict"] == "clipped" and summary["open_edges_per_face"]["+x"] == 64
    assert "box_faces" not in summary
    json.dumps(summary)
    assert md.log_line(report).startswith("Clipping check: clipped")


# ---------------------------------------------------------------- box derivation


def test_training_box_matches_instant_ngp_for_aabb_scale_4() -> None:
    box = md.training_box_from_transforms({"aabb_scale": 4}, 256)
    assert box.lo == pytest.approx((-2 / 0.33,) * 3) and box.hi == pytest.approx((2 / 0.33,) * 3)
    assert box.cell == pytest.approx(np.full(3, (4 / 0.33) / 255))  # extent / (resolution - 1)
    assert box.notes == ()


def test_training_box_defaults_render_aabb_and_limits() -> None:
    assert md.training_box_from_transforms({}, 128).hi == pytest.approx((0.5 / 0.33,) * 3)  # aabb_scale 1
    custom = md.training_box_from_transforms({"aabb_scale": 2, "scale": 0.5, "offset": [0.5, 0.5, 0.5]}, 64)
    assert custom.lo == pytest.approx((-2.0,) * 3) and custom.hi == pytest.approx((2.0,) * 3)  # ngp [-0.5, 1.5]
    clipped = md.training_box_from_transforms({"aabb_scale": 4, "render_aabb": [[0, 0, 0], [1, 1, 1]]}, 64)
    assert clipped.lo == pytest.approx((-0.5 / 0.33,) * 3) and clipped.hi == pytest.approx((0.5 / 0.33,) * 3)
    assert any("render_aabb" in note for note in clipped.notes)
    big = md.training_box_from_transforms({"aabb_scale": 256}, 64)
    assert big.hi == pytest.approx(((0.5 + 64) - 0.5) / 0.33 * np.ones(3))
    for bad in ({"aabb_scale": 0}, {"aabb_scale": "x"}, {"scale": 0}):
        with pytest.raises(ValueError):
            md.training_box_from_transforms(bad, 64)


def test_box_round_trips_through_json() -> None:
    box = md.training_box_from_transforms({"aabb_scale": 4}, 256)
    again = md.ExtractionBox.from_dict(json.loads(json.dumps(box.to_dict())))
    assert again.lo == pytest.approx(box.lo) and again.resolution == 256


def test_resolve_box_prefers_the_stage5_record(tmp_path: Path) -> None:
    transforms = tmp_path / "transforms.json"
    transforms.write_text(json.dumps({"aabb_scale": 4}))
    box, note = md.resolve_extraction_box(tmp_path, transforms, 256)
    assert box is not None and "derived from transforms.json" in note
    (tmp_path / "diagnostics.json").write_text(json.dumps({"box": BOX.to_dict()}))
    stored, note = md.resolve_extraction_box(tmp_path, transforms, 256)
    assert stored.hi == pytest.approx(BOX.hi) and "recorded by Stage 5" in note
    missing, note = md.resolve_extraction_box(tmp_path / "nope", tmp_path / "missing.json", 256)
    assert missing is None and "not found" in note


# ---------------------------------------------------------------- box mismatch


FLOATER_OUTSIDE = dict(radius=0.2, centre=(3.0, 0.0, 0.0), subdivisions=0)  # 20 faces, 8-12 cells beyond +x


def test_mesh_contained_by_its_box_has_nothing_outside() -> None:
    sphere = _sphere()
    report = md.clipping_diagnostics(sphere.vertices, sphere.faces, BOX)
    assert report["verdict"] == "clear"
    assert report["outside_box"]["vertices"] == 0 and report["outside_box"]["faces"] == 0
    assert report["outside_box"]["max_distance_cells"] == 0.0
    assert report["tolerance"]["outside_box_cells"] == md.OUTSIDE_TOLERANCE_CELLS == 1.0
    assert report["tolerance"]["box_mismatch_min_share"] == md.BOX_MISMATCH_MIN_SHARE == 0.01


def test_small_floater_outside_the_box_is_not_a_box_mismatch() -> None:
    mesh = _concat(_sphere(), _sphere(**FLOATER_OUTSIDE))
    report = md.clipping_diagnostics(mesh.vertices, mesh.faces, BOX)
    assert report["verdict"] == "floaters_at_box"
    assert report["outside_box"]["faces_floaters"] == 20 and report["outside_box"]["faces_significant"] == 0
    assert "20 floater faces lie outside the box" in report["reason"]
    assert report["main_component"]["affected"] is False


def test_main_component_outside_the_box_is_a_box_mismatch() -> None:
    sphere = _sphere(centre=(5.0, 0.0, 0.0))  # entirely beyond +x (box hi is 2)
    report = md.clipping_diagnostics(sphere.vertices, sphere.faces, BOX)
    assert report["verdict"] == "box_mismatch"
    assert "does not match this mesh" in report["reason"]
    assert report["outside_box"]["faces_main"] == len(sphere.faces)
    assert report["outside_box"]["significant_share_pct"] == 100.0
    assert report["outside_box"]["max_distance_cells"] == pytest.approx(40.0)
    # Clearance is signed (negative = outside): the worst vertex is 4 units (40 cells) past +x.
    assert report["box_faces"]["+x"]["main_clearance_cells"] == pytest.approx(-40.0)
    assert report["box_faces"]["+x"]["mesh_bounds_gap_cells"] == pytest.approx(-40.0)
    assert report["main_component"]["min_clearance_cells"] == pytest.approx(-40.0)
    assert report["main_component"]["affected"] is True
    assert md.summarize(report)["outside_box"]["faces_main"] == len(sphere.faces)


def test_main_component_partly_outside_is_a_box_mismatch() -> None:
    sphere = _sphere(centre=(2.5, 0.0, 0.0))  # a closed surface crossing +x: impossible for a correct box
    report = md.clipping_diagnostics(sphere.vertices, sphere.faces, BOX)
    assert report["verdict"] == "box_mismatch"
    assert report["outside_box"]["significant_share_pct"] > 50


def test_slight_overshoot_reports_negative_clearance_without_a_mismatch() -> None:
    # 0.5 cell past +x: within the 1-cell tolerance, so nothing counts as outside.
    slight = _sphere(centre=(1.05, 0.0, 0.0))
    report = md.clipping_diagnostics(slight.vertices, slight.faces, BOX)
    assert report["verdict"] == "near_box"
    assert report["box_faces"]["+x"]["main_clearance_cells"] == pytest.approx(-0.5)
    assert "extends up to 0.5 cells outside the box" in report["reason"]
    assert report["outside_box"]["faces"] == 0
    # A tip 1.15 cells past +x is outside, but 0.47% of faces is below the 1% mismatch share.
    tip = _sphere(centre=(1.115, 0.0, 0.0))
    report = md.clipping_diagnostics(tip.vertices, tip.faces, BOX)
    assert report["verdict"] == "near_box"
    assert 0 < report["outside_box"]["faces_significant"] < 0.01 * len(tip.faces)


def test_genuinely_clipped_mesh_is_still_clipped() -> None:
    cut = _concat(_cut_cube(subdivisions=4, open_face_x=2.0), _sphere(**FLOATER_OUTSIDE))
    report = md.clipping_diagnostics(cut.vertices, cut.faces, BOX)
    assert report["verdict"] == "clipped"
    assert report["outside_box"]["faces_significant"] == 0
    assert report["outside_box"]["faces_floaters"] == 20
    assert report["box_faces"]["+x"]["main_clearance_cells"] == pytest.approx(0.0, abs=1e-6)


def test_touching_clearance_is_never_negative_zero() -> None:
    # A vertex a hair past the face rounds to 0.0 cells; it must not print as "-0.0".
    cut = _cut_cube(subdivisions=2, open_face_x=2.0 + 1e-9)
    report = md.clipping_diagnostics(cut.vertices, cut.faces, BOX)
    value = report["box_faces"]["+x"]["main_clearance_cells"]
    assert value == 0.0 and str(value) == "0.0"
    assert str(report["main_component"]["min_clearance_cells"]) == "0.0"


def test_unknown_box_reports_no_outside_measurement() -> None:
    sphere = _sphere(centre=(5.0, 0.0, 0.0))
    report = md.clipping_diagnostics(sphere.vertices, sphere.faces, None)
    assert report["verdict"] == "box_unknown"
    assert "outside_box" not in report and "box_faces" not in report


# ---------------------------------------------------------------- strict JSON


def _strict_loads(text: str):
    def reject(token: str):
        raise ValueError(f"non-standard JSON constant {token}")

    return json.loads(text, parse_constant=reject)


def test_json_safe_replaces_only_non_finite_floats() -> None:
    value = {
        "nan": float("nan"),
        "inf": float("inf"),
        "nested": [np.float64("-inf"), 0.1 + 0.2, (1, 2.5)],
        "np": {"i": np.int64(7), "f": np.float32(1.5), "b": np.bool_(True), "a": np.array([1.0, np.nan])},
        "keep": {"s": "text", "t": True, "f": False, "n": None, "i": 3, "zero": 0.0, "neg": -1e-300},
    }
    clean, replaced = md.json_safe(value)
    assert replaced == 4
    assert clean["nan"] is None and clean["inf"] is None and clean["nested"][0] is None
    assert clean["nested"][1] == 0.1 + 0.2 and clean["nested"][2] == [1, 2.5]
    assert clean["np"] == {"i": 7, "f": 1.5, "b": True, "a": [1.0, None]}
    assert type(clean["np"]["i"]) is int and type(clean["np"]["b"]) is bool
    assert clean["keep"] == value["keep"]
    assert type(clean["keep"]["t"]) is bool and type(clean["keep"]["i"]) is int


def test_strict_json_document_records_replacements_and_parses_strictly() -> None:
    document, text = md.strict_json_document({"report": {"bounds": [float("nan"), 1.0]}})
    assert _strict_loads(text) == document
    assert document["non_finite_values_replaced"] == 1 and document["report"]["bounds"] == [None, 1.0]
    clean_doc, clean_text = md.strict_json_document({"a": 1.0})
    assert "non_finite_values_replaced" not in clean_doc and _strict_loads(clean_text) == {"a": 1.0}


def test_non_finite_vertices_are_reported_and_serialise_strictly() -> None:
    sphere = _sphere(subdivisions=2)
    vertices = np.vstack([sphere.vertices, [np.nan, 0.0, 0.0]])
    faces = np.vstack([sphere.faces, [[0, 1, len(sphere.vertices)]]])
    report = md.clipping_diagnostics(vertices, faces, BOX)
    assert report["non_finite_vertices"] == 1  # surfaced, not hidden
    document, text = md.strict_json_document({"report": report})
    parsed = _strict_loads(text)
    assert document["non_finite_values_replaced"] > 0
    assert parsed["report"]["mesh_bounds"]["lo"][0] is None


# ---------------------------------------------------------------- Stage 5 integration


JOB_ID = "job_000601"


class _FakeLauncher:
    """Writes a fixed PLY instead of running Instant-NGP (no GPU)."""

    def __init__(self, mesh: trimesh.Trimesh) -> None:
        self._mesh = mesh

    def extract_mesh(self, *, job_id, snapshot_path, mesh_path, on_line=None, check_control=None) -> int:
        self._mesh.export(str(mesh_path), file_type="ply")
        if on_line:
            on_line(f"#vertices={len(self._mesh.vertices)} #triangles={len(self._mesh.faces)}")
        return 0

    def cancel(self, job_id: str) -> bool:
        return False


@pytest.fixture
def stage5_env(tmp_path: Path, monkeypatch):
    settings = Settings(JOBS_ROOT=str(tmp_path / "jobs"), MESH_RESOLUTION=64)
    repository = JobRepository(settings=settings)
    repository.create_folder_structure(JOB_ID)
    root = repository.jobs_root / JOB_ID
    (root / "instant_ngp").mkdir(parents=True, exist_ok=True)
    (root / "instant_ngp" / "snapshot.msgpack").write_bytes(b"snapshot")
    transforms = root / "camera" / "transforms" / "transforms.json"
    transforms.parent.mkdir(parents=True, exist_ok=True)
    transforms.write_text(json.dumps({"aabb_scale": 1, "frames": []}))
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP"))
    monkeypatch.setattr(
        instant_ngp_mesh, "validate_instant_ngp", lambda _settings: InstantNGPValidationResult(ready=True)
    )
    return settings, repository, root


def test_stage5_writes_diagnostics_beside_the_mesh_and_records_a_summary(stage5_env) -> None:
    settings, repository, root = stage5_env
    hi = 0.5 / 0.33  # aabb_scale 1 training box in mesh units: +-1.515
    cut = _cut_cube(subdivisions=4, open_face_x=hi)  # reconstruction cut on +x
    engine = InstantNGPMeshGenerationEngine(settings, repository, launcher=_FakeLauncher(cut))
    logs: list[tuple[str, str]] = []
    service = MeshGenerationService(repository, engine)
    result = asyncio.run(service.generate_mesh(JOB_ID, log=lambda m, level="info": logs.append((m, level))))

    run_dir = root / "meshes" / result["mesh_dir"]
    ply_sha = hashlib.sha256((run_dir / "mesh.ply").read_bytes()).hexdigest()
    document = json.loads((run_dir / "diagnostics.json").read_text())
    assert document["box"]["resolution"] == 64
    assert document["box"]["hi"] == pytest.approx([hi] * 3, abs=1e-5)
    assert document["report"]["verdict"] == "clipped"
    assert document["report"]["box_faces"]["+x"]["open_edges"] == 64

    stored = repository.get(JOB_ID).mesh_diagnostics
    assert stored["verdict"] == "clipped" and stored["open_edges_per_face"]["+x"] == 64
    assert stored["file"] == f"meshes/{result['mesh_dir']}/diagnostics.json"
    assert any(level == "warn" and "Clipping check: clipped" in m for m, level in logs)
    # Exports are unchanged and the Stage 5 PLY is not rewritten by the diagnostics.
    assert {p.name for p in run_dir.iterdir()} == {"mesh.ply", "mesh.obj", "mesh.glb", "diagnostics.json"}
    assert hashlib.sha256((run_dir / "mesh.ply").read_bytes()).hexdigest() == ply_sha
    assert repository.get(JOB_ID).triangle_count == len(cut.faces)


def test_stage5_diagnostics_never_fail_the_stage(stage5_env) -> None:
    settings, repository, root = stage5_env
    (root / "camera" / "transforms" / "transforms.json").write_text("{not json")
    engine = InstantNGPMeshGenerationEngine(settings, repository, launcher=_FakeLauncher(_sphere(subdivisions=2)))
    result = asyncio.run(MeshGenerationService(repository, engine).generate_mesh(JOB_ID))
    stored = repository.get(JOB_ID).mesh_diagnostics
    assert result["mesh_path"].endswith("mesh.glb")
    assert stored["verdict"] == "box_unknown" and stored["boundary_edges"] == 0


def test_stage5_diagnostics_file_is_strict_json_when_values_are_non_finite(stage5_env, monkeypatch) -> None:
    settings, repository, root = stage5_env
    real = md.safe_clipping_diagnostics

    def with_non_finite(vertices, faces, box):
        report = real(vertices, faces, box)
        report["main_component"]["min_clearance_cells"] = float("nan")
        report["mesh_bounds"]["hi"][0] = float("inf")
        return report

    monkeypatch.setattr(md, "safe_clipping_diagnostics", with_non_finite)
    engine = InstantNGPMeshGenerationEngine(settings, repository, launcher=_FakeLauncher(_sphere(subdivisions=2)))
    logs: list[tuple[str, str]] = []
    result = asyncio.run(
        MeshGenerationService(repository, engine).generate_mesh(
            JOB_ID, log=lambda m, level="info": logs.append((m, level))
        )
    )
    text = (root / "meshes" / result["mesh_dir"] / "diagnostics.json").read_text()
    document = _strict_loads(text)
    assert document["non_finite_values_replaced"] == 2
    assert document["report"]["main_component"]["min_clearance_cells"] is None
    assert document["report"]["mesh_bounds"]["hi"][0] is None
    assert document["report"]["verdict"] == "clear"  # the real verdict is kept
    assert repository.get(JOB_ID).mesh_diagnostics["main_component"]["min_clearance_cells"] is None
    assert any(level == "warn" and "2 non-finite values" in m for m, level in logs)

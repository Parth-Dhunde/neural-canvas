"""Extraction-box clipping diagnostics for marching-cubes meshes (read-only).

Stage 5 extracts the mesh by marching cubes inside an axis-aligned box (today always Instant-NGP's
training box). A surface that continues past the box is cut open exactly at the box face, so open
(boundary) edges lying on a box face are the signature of clipping. Instant-NGP's marching cubes
produces closed surfaces everywhere else: on every mesh measured during the bounds investigation
(``nc-mesh-experiments/design_adaptive_bounds``), all open edges lay on the extraction box.

Not every open edge on a box face means the object is clipped: a speck of floating density at the
edge of the training box is cut too. Pieces are therefore classified by size, and only *significant*
pieces (the largest piece, plus any piece with at least ``SIGNIFICANT_MIN_FACES`` faces and
``SIGNIFICANT_MIN_SHARE`` of all faces) count as clipped reconstruction.

Tolerances are in units of the marching-cubes grid spacing, ``cell = extent / (resolution - 1)``
per axis (Instant-NGP ``marching_cubes.cu``): vertices on a cut lie on the box face up to float
error, so an open edge counts as "on" a face when both endpoints are within
``OPEN_EDGE_TOLERANCE_CELLS`` (half a cell) of it, and geometry "approaches" a face within
``NEAR_FACE_TOLERANCE_CELLS`` (one cell).

Box mismatch: marching cubes only places vertices on grid edges inside the box, so with a correctly
derived box every vertex lies inside it up to float error. A vertex further than
``OUTSIDE_TOLERANCE_CELLS`` (one cell, which also absorbs rounding in the scale/offset used to derive
the box) outside any face means the box does not describe this mesh. The verdict is
``box_mismatch`` when faces lying entirely outside the box and belonging to *significant* pieces
make up at least ``BOX_MISMATCH_MIN_SHARE`` (1%) of all faces; floaters can never trigger it on
their own, they are only counted.

Nothing here modifies the mesh: inputs are read as arrays and never written.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from trimesh import graph

from app.jobs.structure import MESH_DIAGNOSTICS_FILE

BOX_FACES: tuple[str, ...] = ("-x", "+x", "-y", "+y", "-z", "+z")
OPEN_EDGE_TOLERANCE_CELLS = 0.5
NEAR_FACE_TOLERANCE_CELLS = 1.0
SIGNIFICANT_MIN_FACES = 1000
SIGNIFICANT_MIN_SHARE = 0.01
OUTSIDE_TOLERANCE_CELLS = 1.0
BOX_MISMATCH_MIN_SHARE = 0.01

# Instant-NGP dataset defaults (nerf_loader.cu: NERF_SCALE, offset 0.5) and the cascade limit on
# aabb_scale (testbed_nerf.cu: inflate(0.5 * min(1 << (NERF_CASCADES - 1), aabb_scale)), NERF_CASCADES = 8).
NGP_DEFAULT_SCALE = 0.33
NGP_DEFAULT_OFFSET = (0.5, 0.5, 0.5)
NGP_MAX_AABB_SCALE = 128


@dataclass(frozen=True)
class ExtractionBox:
    """Axis-aligned extraction box in the saved mesh's coordinates, with its grid resolution."""

    lo: tuple[float, float, float]
    hi: tuple[float, float, float]
    resolution: int
    source: str
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def cell(self) -> np.ndarray:
        """Grid spacing per axis (marching cubes samples ``resolution`` points per axis)."""
        steps = max(int(self.resolution) - 1, 1)
        return (np.asarray(self.hi, float) - np.asarray(self.lo, float)) / steps

    def to_dict(self) -> dict[str, Any]:
        return {
            "lo": [round(float(v), 6) for v in self.lo],
            "hi": [round(float(v), 6) for v in self.hi],
            "resolution": int(self.resolution),
            "cell": [round(float(v), 6) for v in self.cell],
            "source": self.source,
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExtractionBox":
        lo, hi = data["lo"], data["hi"]
        return cls(
            lo=tuple(float(v) for v in lo),  # type: ignore[arg-type]
            hi=tuple(float(v) for v in hi),  # type: ignore[arg-type]
            resolution=int(data["resolution"]),
            source=str(data.get("source", "stored")),
            notes=tuple(data.get("notes") or ()),
        )


def training_box_from_transforms(transforms: dict[str, Any], resolution: int) -> ExtractionBox:
    """The box ``run.py --save_mesh`` extracts in, in saved-mesh coordinates.

    Instant-NGP extracts inside ``render_aabb`` = the training box ``0.5 +- 0.5 * min(aabb_scale, 128)``
    (NGP space), intersected with ``render_aabb`` from transforms.json when given; the saved mesh is
    ``(ngp - offset) / scale`` per component (marching_cubes.cu ``save_mesh``).
    """
    notes: list[str] = []
    aabb_scale = transforms.get("aabb_scale", 1)
    try:
        aabb_scale = int(aabb_scale)
    except (TypeError, ValueError):
        raise ValueError(f"invalid aabb_scale in transforms.json: {aabb_scale!r}") from None
    if aabb_scale < 1:
        raise ValueError(f"invalid aabb_scale in transforms.json: {aabb_scale}")
    if aabb_scale > NGP_MAX_AABB_SCALE:
        notes.append(f"aabb_scale {aabb_scale} is limited to {NGP_MAX_AABB_SCALE} by Instant-NGP")
    half = 0.5 * min(aabb_scale, NGP_MAX_AABB_SCALE)
    lo_ngp = np.full(3, 0.5 - half)
    hi_ngp = np.full(3, 0.5 + half)

    render = transforms.get("render_aabb")
    if render is not None:
        r_lo = np.asarray(render[0], float)
        r_hi = np.asarray(render[1], float)
        lo_ngp, hi_ngp = np.maximum(lo_ngp, r_lo), np.minimum(hi_ngp, r_hi)
        notes.append("render_aabb from transforms.json applied")

    scale = float(transforms.get("scale", NGP_DEFAULT_SCALE))
    offset_raw = transforms.get("offset", NGP_DEFAULT_OFFSET)
    offset = np.full(3, float(offset_raw)) if np.isscalar(offset_raw) else np.asarray(offset_raw, float)
    if transforms.get("from_mitsuba"):
        notes.append("from_mitsuba datasets use other scale/offset rules; box is unverified")
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError(f"invalid scale in transforms.json: {scale}")

    lo = (lo_ngp - offset) / scale
    hi = (hi_ngp - offset) / scale
    return ExtractionBox(
        lo=tuple(float(v) for v in lo),  # type: ignore[arg-type]
        hi=tuple(float(v) for v in hi),  # type: ignore[arg-type]
        resolution=int(resolution),
        source="instant-ngp training box (transforms.json)",
        notes=tuple(notes),
    )


def json_safe(value: Any) -> tuple[Any, int]:
    """``value`` as strict-JSON data, and how many non-finite floats were replaced by ``None``.

    NaN and +/-Infinity become ``None`` (JSON null); finite numbers, strings, booleans, integers and
    ``None`` are kept; dicts, lists, tuples and numpy arrays/scalars become plain Python containers
    and numbers. Other objects are returned unchanged so serialisation still fails loudly on them.
    """
    replaced = 0

    def walk(item: Any) -> Any:
        nonlocal replaced
        if isinstance(item, (bool, np.bool_)):
            return bool(item)
        if isinstance(item, (int, np.integer)):
            return int(item)
        if isinstance(item, (float, np.floating)):
            if math.isfinite(item):
                return float(item)
            replaced += 1
            return None
        if isinstance(item, dict):
            return {key: walk(val) for key, val in item.items()}
        if isinstance(item, (list, tuple)):
            return [walk(val) for val in item]
        if isinstance(item, np.ndarray):
            return [walk(val) for val in item.tolist()]
        return item

    return walk(value), replaced


def strict_json_document(document: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Sanitise ``document`` (see ``json_safe``) and serialise it as strict JSON.

    When values were replaced, ``non_finite_values_replaced`` records how many, so the substitution
    is visible in the file rather than silent. Returns (sanitised document, JSON text).
    """
    clean, replaced = json_safe(document)
    if replaced:
        clean["non_finite_values_replaced"] = replaced
    return clean, json.dumps(clean, indent=2, allow_nan=False)


def _round(values: np.ndarray | list[float], digits: int = 4) -> list[float]:
    return [round(float(v), digits) for v in values]


def clipping_diagnostics(
    vertices: Any,
    faces: Any,
    box: ExtractionBox | None,
    *,
    significant_min_faces: int = SIGNIFICANT_MIN_FACES,
    significant_min_share: float = SIGNIFICANT_MIN_SHARE,
) -> dict[str, Any]:
    """Measure open/non-manifold edges and how geometry meets each face of ``box``.

    Returns a JSON-ready dict. ``verdict`` is one of:

    - ``box_mismatch``: a substantial part of the significant geometry lies outside the box, so the
      box does not describe this mesh and the clipping verdicts below would be meaningless;
    - ``clipped``: a significant piece has open edges on a box face (cut by the box);
    - ``near_box``: no significant piece is cut, but the main piece comes within one cell of a face
      (or extends past it by less than the mismatch rule; clearances are then negative);
    - ``floaters_at_box``: only small disconnected pieces are cut by or touch the box;
    - ``clear``: nothing is within one cell of the box;
    - ``box_unknown``: no box was available, so only topology is reported.
    """
    V = np.asarray(vertices, dtype=np.float64)
    F = np.asarray(faces, dtype=np.int64)
    report: dict[str, Any] = {
        "vertices": int(len(V)),
        "faces": int(len(F)),
        "tolerance": {
            "unit": "marching-cubes cell = box extent / (resolution - 1), per axis",
            "open_edge_on_face_cells": OPEN_EDGE_TOLERANCE_CELLS,
            "near_face_cells": NEAR_FACE_TOLERANCE_CELLS,
            "outside_box_cells": OUTSIDE_TOLERANCE_CELLS,
            "box_mismatch_min_share": BOX_MISMATCH_MIN_SHARE,
            "significant_piece": f">= max({significant_min_faces} faces, {significant_min_share:.0%} of faces), "
            "or the largest piece",
        },
    }
    if len(V) == 0 or len(F) == 0:
        report.update(verdict="empty", reason="mesh has no vertices or no faces")
        return report

    in_range = ((F >= 0) & (F < len(V))).all(axis=1)
    repeated = (F[:, 0] == F[:, 1]) | (F[:, 1] == F[:, 2]) | (F[:, 0] == F[:, 2])
    usable = in_range & ~repeated
    report["faces_ignored_invalid_or_repeated_index"] = int((~usable).sum())
    # Reported, not hidden: non-finite coordinates make bounds/clearances undefined (null in JSON).
    report["non_finite_vertices"] = int((~np.isfinite(V)).any(axis=1).sum())
    face_ids = np.nonzero(usable)[0]
    T = F[usable]
    if len(T) == 0:
        report.update(verdict="empty", reason="no faces with valid, distinct vertex indices")
        return report

    # Edge use counts (same rule as processing.validate_mesh): 1 = open/boundary, >2 = non-manifold.
    raw = np.sort(T[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    edges, inverse, counts = np.unique(raw, axis=0, return_inverse=True, return_counts=True)
    inverse = inverse.reshape(-1)
    edge_face = np.empty(len(edges), dtype=np.int64)
    edge_face[inverse] = np.repeat(np.arange(len(T)), 3)  # one face using each edge
    open_idx = np.nonzero(counts == 1)[0]
    report["boundary_edges"] = int(len(open_idx))
    report["nonmanifold_edges"] = int((counts > 2).sum())

    # Pieces = face-adjacency components (as in processing.validate_mesh), sized by face count.
    adjacency = trimesh.Trimesh(vertices=V, faces=T, process=False).face_adjacency
    labels = graph.connected_component_labels(adjacency, node_count=len(T))
    sizes = np.bincount(labels)
    main = int(np.argmax(sizes))
    threshold = max(significant_min_faces, significant_min_share * len(T))
    significant = sizes >= threshold
    significant[main] = True
    report["components"] = int(len(sizes))
    report["main_component"] = {
        "faces": int(sizes[main]),
        "share_pct": round(100.0 * float(sizes[main]) / len(T), 2),
    }
    report["significant_components"] = int(significant.sum())

    used = np.unique(T)
    lo_mesh, hi_mesh = V[used].min(axis=0), V[used].max(axis=0)
    report["mesh_bounds"] = {"lo": _round(lo_mesh), "hi": _round(hi_mesh)}

    if box is None:
        report.update(verdict="box_unknown", reason="extraction box not available; topology only")
        return report

    lo, hi = np.asarray(box.lo, float), np.asarray(box.hi, float)
    cell = box.cell
    report["box"] = box.to_dict()
    edge_tol = OPEN_EDGE_TOLERANCE_CELLS * cell
    near_tol = NEAR_FACE_TOLERANCE_CELLS * cell

    open_edges = edges[open_idx]
    open_label = labels[edge_face[open_idx]]
    open_significant = significant[open_label]
    main_vertices = np.unique(T[labels == main])
    face_label = labels

    per_face: dict[str, Any] = {}
    on_any_face = np.zeros(len(open_idx), dtype=bool)
    significant_cut_faces: list[str] = []
    main_near_faces: list[str] = []
    floater_touch_faces: list[str] = []
    for k, name in enumerate(BOX_FACES):
        axis, upper = k // 2, k % 2 == 1
        # Distance inside the box from this face (negative = outside the box).
        inside = (hi[axis] - V[:, axis]) if upper else (V[:, axis] - lo[axis])
        on_face = inside <= edge_tol[axis]
        near = inside <= near_tol[axis]
        edge_hits = on_face[open_edges[:, 0]] & on_face[open_edges[:, 1]]
        on_any_face |= edge_hits
        face_near = near[T].any(axis=1)
        sig_edges = int((edge_hits & open_significant).sum())
        main_edges = int((edge_hits & (open_label == main)).sum())
        main_clear = float(inside[main_vertices].min())
        main_near = bool(main_clear <= near_tol[axis])
        floater_faces_near = int((face_near & ~significant[face_label]).sum())
        bounds_gap = float(hi[axis] - hi_mesh[axis]) if upper else float(lo_mesh[axis] - lo[axis])
        per_face[name] = {
            "open_edges": int(edge_hits.sum()),
            "open_edges_significant": sig_edges,
            "open_edges_main": main_edges,
            "vertices_near": int(near.sum()),
            "faces_near": int(face_near.sum()),
            "floater_faces_near": floater_faces_near,
            # Signed: negative = beyond the face (outside the box). "+ 0.0" turns a rounded -0.0 into 0.0.
            "main_clearance": round(main_clear, 6) + 0.0,
            "main_clearance_cells": round(main_clear / float(cell[axis]), 2) + 0.0 if cell[axis] > 0 else None,
            "mesh_bounds_gap_cells": round(bounds_gap / float(cell[axis]), 2) + 0.0 if cell[axis] > 0 else None,
            "mesh_bounds_near": bool(bounds_gap <= near_tol[axis]),
        }
        if sig_edges:
            significant_cut_faces.append(name)
        elif main_near:
            main_near_faces.append(name)
        if (edge_hits & ~open_significant).any() or floater_faces_near:
            floater_touch_faces.append(name)

    report["box_faces"] = per_face
    report["open_edges_on_box"] = int(on_any_face.sum())
    report["open_edges_elsewhere"] = int((~on_any_face).sum())
    clearances = [per_face[n]["main_clearance_cells"] for n in BOX_FACES if per_face[n]["main_clearance_cells"] is not None]
    report["main_component"]["min_clearance_cells"] = min(clearances) if clearances else None
    report["main_component"]["open_edges_on_box"] = int(
        sum(per_face[n]["open_edges_main"] for n in BOX_FACES)
    )
    cut_pieces = np.unique(open_label[on_any_face])
    report["pieces_cut_by_box"] = {
        "significant": int(significant[cut_pieces].sum()) if len(cut_pieces) else 0,
        "floaters": int((~significant[cut_pieces]).sum()) if len(cut_pieces) else 0,
        "floater_faces": int(sizes[cut_pieces][~significant[cut_pieces]].sum()) if len(cut_pieces) else 0,
    }

    # Geometry outside the box, in cells beyond the nearest violated face (0 inside the box).
    safe_cell = np.where(cell > 0, cell, np.inf)
    beyond = np.maximum((lo - V) / safe_cell, (V - hi) / safe_cell).max(axis=1)
    outside_vertex = beyond > OUTSIDE_TOLERANCE_CELLS
    face_outside = outside_vertex[T].all(axis=1)
    outside_significant = face_outside & significant[face_label]
    outside_main = face_outside & (face_label == main)
    worst = float(np.nanmax(beyond[used])) if np.isfinite(beyond[used]).any() else float("nan")
    report["outside_box"] = {
        "vertices": int(outside_vertex[used].sum()),
        "faces": int(face_outside.sum()),
        "faces_significant": int(outside_significant.sum()),
        "faces_main": int(outside_main.sum()),
        "faces_floaters": int((face_outside & ~significant[face_label]).sum()),
        "significant_share_pct": round(100.0 * float(outside_significant.sum()) / len(T), 2),
        "max_distance_cells": round(max(worst, 0.0), 2) if math.isfinite(worst) else worst,
    }
    mismatch = bool(outside_significant.any()) and outside_significant.sum() >= BOX_MISMATCH_MIN_SHARE * len(T)
    min_clearance = report["main_component"]["min_clearance_cells"]

    if mismatch:
        verdict = "box_mismatch"
        reason = (
            f"{report['outside_box']['significant_share_pct']}% of faces (significant pieces) lie more than "
            f"{OUTSIDE_TOLERANCE_CELLS:g} cell outside the derived extraction box (up to "
            f"{report['outside_box']['max_distance_cells']} cells); the box does not match this mesh, so "
            "clipping cannot be judged"
        )
    elif significant_cut_faces:
        verdict = "clipped"
        reason = (
            f"reconstruction cut open by the extraction box on {', '.join(significant_cut_faces)} "
            f"({sum(per_face[n]['open_edges_significant'] for n in significant_cut_faces)} open edges in "
            "significant pieces)"
        )
    elif main_near_faces:
        verdict = "near_box"
        if min_clearance is not None and min_clearance < 0:
            reason = (
                f"main piece reaches {', '.join(main_near_faces)} and extends up to {-min_clearance:g} cells "
                "outside the box (below the mismatch threshold) but is not cut open"
            )
        else:
            reason = (
                f"main piece within {NEAR_FACE_TOLERANCE_CELLS:g} cell of {', '.join(main_near_faces)} "
                "but not cut open"
            )
    elif floater_touch_faces:
        verdict = "floaters_at_box"
        reason = f"only small disconnected pieces reach {', '.join(floater_touch_faces)}; main piece is clear"
        if report["outside_box"]["faces_floaters"]:
            reason += f" ({report['outside_box']['faces_floaters']} floater faces lie outside the box)"
    else:
        verdict = "clear"
        reason = "no geometry within one cell of the extraction box"
    report["main_component"]["affected"] = verdict in ("clipped", "near_box") or (
        verdict == "box_mismatch" and bool(outside_main.any())
    )
    report["verdict"] = verdict
    report["reason"] = reason
    return report


def summarize(report: dict[str, Any]) -> dict[str, Any]:
    """Compact view of a diagnostics report for job metadata and logs."""
    keys = (
        "verdict",
        "reason",
        "boundary_edges",
        "nonmanifold_edges",
        "open_edges_on_box",
        "open_edges_elsewhere",
        "components",
        "pieces_cut_by_box",
        "outside_box",
        "non_finite_vertices",
    )
    out = {key: report[key] for key in keys if key in report}
    main = report.get("main_component") or {}
    out["main_component"] = {
        k: main.get(k) for k in ("faces", "share_pct", "min_clearance_cells", "open_edges_on_box", "affected") if k in main
    }
    faces = report.get("box_faces") or {}
    out["open_edges_per_face"] = {name: faces[name]["open_edges"] for name in faces}
    if "box" in report:
        out["box_source"] = report["box"].get("source")
    if "error" in report:
        out["error"] = report["error"]
    return out


def log_line(report: dict[str, Any]) -> str:
    """One human-readable line for job logs."""
    if report.get("verdict") == "error":
        return f"Clipping diagnostics unavailable: {report.get('error')}"
    parts = [f"Clipping check: {report.get('verdict')} - {report.get('reason')}"]
    if "boundary_edges" in report:
        parts.append(
            f"open edges {report['boundary_edges']} (on box {report.get('open_edges_on_box', 'n/a')}), "
            f"non-manifold edges {report.get('nonmanifold_edges', 0)}"
        )
    main = report.get("main_component") or {}
    if main.get("min_clearance_cells") is not None:
        parts.append(f"main piece {main.get('share_pct')}% of faces, min clearance {main['min_clearance_cells']} cells")
    return "; ".join(parts)


def resolve_extraction_box(
    run_dir: Path, transforms_file: Path, resolution: int
) -> tuple[ExtractionBox | None, str]:
    """The box a Stage 5 run extracted in: the one Stage 5 recorded beside its mesh, else derived
    from transforms.json and the configured resolution. Returns (box or None, explanation)."""
    stored = run_dir / MESH_DIAGNOSTICS_FILE
    if stored.is_file():
        try:
            data = json.loads(stored.read_text(encoding="utf-8"))
            if isinstance(data.get("box"), dict):
                return ExtractionBox.from_dict(data["box"]), f"recorded by Stage 5 in {stored.name}"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            reason = f"stored Stage 5 box unreadable ({exc}); "
        else:
            reason = "Stage 5 recorded no box; "
    else:
        reason = "no Stage 5 diagnostics for this run; "
    if not transforms_file.is_file():
        return None, reason + "transforms.json not found"
    try:
        transforms = json.loads(transforms_file.read_text(encoding="utf-8"))
        box = training_box_from_transforms(transforms, resolution)
    except (OSError, ValueError, TypeError, IndexError, KeyError) as exc:
        return None, reason + f"transforms.json unusable ({exc})"
    return box, reason + f"derived from transforms.json at the configured resolution {resolution}"


def safe_clipping_diagnostics(vertices: Any, faces: Any, box: ExtractionBox | None) -> dict[str, Any]:
    """``clipping_diagnostics`` that never raises: diagnostics must not fail a pipeline stage."""
    try:
        return clipping_diagnostics(vertices, faces, box)
    except Exception as exc:  # noqa: BLE001 - reported, never fatal
        return {"verdict": "error", "error": f"{type(exc).__name__}: {exc}"}

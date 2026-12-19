"""Read-only statistics of a COLMAP sparse model in text form (``cameras.txt``, ``images.txt``,
``points3D.txt``).

Stage 3 records these when it finishes; older jobs are read back from the same files, which
the pipeline keeps in ``camera/model_text``. Values come straight from COLMAP's output:

- ``sparse_points``: 3D points in the model (the ``points3D.txt`` header count);
- ``mean_track_length``: photos that observe each point, on average (header value);
- ``mean_observations_per_image``: 2D feature points per registered photo, on average;
- ``mean_reprojection_error_px``: mean of COLMAP's per-point reprojection ``ERROR`` column, in
  pixels: how far, on average, a 3D point lands from the features it was triangulated from;
- ``cameras``: the camera model and image size COLMAP estimated intrinsics for.

Nothing is written; results are cached by file size and modification time.
"""

from __future__ import annotations

import math
import re
import threading
from pathlib import Path
from typing import Any

_POINTS_HEADER = re.compile(
    r"#\s*Number of points:\s*(\d+)(?:,\s*mean track length:\s*([0-9.eE+-]+))?"
)
_IMAGES_HEADER = re.compile(
    r"#\s*Number of images:\s*(\d+)(?:,\s*mean observations per image:\s*([0-9.eE+-]+))?"
)
MAX_CAMERAS = 8

_cache: dict[str, tuple[tuple, dict[str, Any] | None]] = {}
_cache_lock = threading.Lock()


def _finite(text: str | None) -> float | None:
    try:
        value = float(text) if text is not None else None
    except ValueError:
        return None
    return value if value is not None and math.isfinite(value) else None


def _header(path: Path, pattern: re.Pattern[str]) -> re.Match[str] | None:
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.startswith("#"):
                return None
            match = pattern.search(line)
            if match:
                return match
    return None


def _cameras(path: Path) -> list[dict[str, Any]]:
    cameras: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            parts = line.split()
            if not parts or line.startswith("#") or len(parts) < 4:
                continue
            try:
                cameras.append({"model": parts[1], "width": int(parts[2]), "height": int(parts[3])})
            except ValueError:
                continue
            if len(cameras) >= MAX_CAMERAS:
                break
    return cameras


def _points(path: Path) -> tuple[int | None, float | None, float | None]:
    """(count, mean track length, mean reprojection error) from ``points3D.txt``."""
    header = _header(path, _POINTS_HEADER)
    total = 0.0
    count = 0
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if line.startswith("#"):
                continue
            parts = line.split(maxsplit=8)
            if len(parts) < 8:
                continue
            error = _finite(parts[7])
            if error is not None and error >= 0:
                total += error
                count += 1
    points = int(header.group(1)) if header else (count or None)
    track = _finite(header.group(2)) if header else None
    return points, track, (total / count if count else None)


def colmap_model_stats(model_dir: Path) -> dict[str, Any] | None:
    """Statistics of the text model in ``model_dir``; ``None`` when it has no model files."""
    cameras_txt = model_dir / "cameras.txt"
    images_txt = model_dir / "images.txt"
    points_txt = model_dir / "points3D.txt"
    if not cameras_txt.is_file() or not images_txt.is_file():
        return None
    try:
        signature = tuple(
            (path.stat().st_size, path.stat().st_mtime_ns) if path.is_file() else None
            for path in (cameras_txt, images_txt, points_txt)
        )
    except OSError:
        return None
    key = str(model_dir)
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]

    try:
        images = _header(images_txt, _IMAGES_HEADER)
        stats: dict[str, Any] = {
            "cameras": _cameras(cameras_txt),
            "registered_images": int(images.group(1)) if images else None,
            "mean_observations_per_image": (
                round(value, 3) if images and (value := _finite(images.group(2))) is not None else None
            ),
            "sparse_points": None,
            "mean_track_length": None,
            "mean_reprojection_error_px": None,
        }
        if points_txt.is_file():
            points, track, error = _points(points_txt)
            stats["sparse_points"] = points
            stats["mean_track_length"] = round(track, 3) if track is not None else None
            stats["mean_reprojection_error_px"] = round(error, 4) if error is not None else None
    except OSError:
        stats = None

    with _cache_lock:
        _cache[key] = (signature, stats)
    return stats


def selected_model_stats(job_root: Path, model_text_dir: Path, sparse_path: str | None = None) -> dict[str, Any] | None:
    """Stats of the model Stage 3 selected: its text copy, else a sparse model that is text already."""
    stats = colmap_model_stats(model_text_dir)
    if stats is None and sparse_path:
        candidate = (job_root / sparse_path).resolve()
        if candidate.is_relative_to(job_root.resolve()):
            stats = colmap_model_stats(candidate)
    return stats

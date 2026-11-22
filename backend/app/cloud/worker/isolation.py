"""Keep cloud worker data strictly separate from the local backend's jobs directory.

The worker refuses to start unless its root:
- resolves to ``<workspace>/cloud-worker/jobs`` with no symlink anywhere on the way;
- is not the local jobs directory, inside it, or containing it;
- carries the marker file ``.neuralcanvas-cloud-worker-root``;
- can be locked exclusively (``flock``), so two workers can never share it.

Every job folder the worker creates carries a ``.cloud-job`` marker naming its job id, and
cleanup refuses any folder without a matching marker.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path

from app.core.paths import get_workspace_root

ROOT_MARKER = ".neuralcanvas-cloud-worker-root"
JOB_MARKER = ".cloud-job"
LOCK_FILE = ".worker.lock"
CLOUD_WORKER_RELATIVE = Path("cloud-worker") / "jobs"


class IsolationError(RuntimeError):
    """The worker root is unsafe; the worker must not start or touch it."""


def expected_root(workspace: Path | None = None) -> Path:
    return (workspace or get_workspace_root()) / CLOUD_WORKER_RELATIVE


def _read_env_file_value(path: Path, key: str) -> str | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    value = None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, raw = stripped.partition("=")
        if name.strip() == key:
            value = raw.strip().strip('"').strip("'")
    return value


def local_jobs_roots(workspace: Path | None = None, backend_dir: Path | None = None) -> list[Path]:
    """Every directory the local backend could be using as its jobs root."""
    workspace = workspace or get_workspace_root()
    backend_dir = backend_dir or workspace / "website" / "backend"
    candidates = [workspace / "jobs"]
    for value in (_read_env_file_value(backend_dir / ".env", "JOBS_ROOT"), os.environ.get("NC_LOCAL_JOBS_ROOT")):
        if value:
            path = Path(value)
            candidates.append(path if path.is_absolute() else workspace / path)
    resolved: list[Path] = []
    for candidate in candidates:
        try:
            resolved.append(candidate.resolve())
        except OSError:
            resolved.append(candidate.absolute())
    return resolved


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _has_symlink(path: Path, stop: Path) -> bool:
    current = path
    while True:
        if current.is_symlink():
            return True
        if current == stop or current.parent == current:
            return False
        current = current.parent


@dataclass
class WorkerRoot:
    path: Path
    _lock_fd: int | None = None

    def release(self) -> None:
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(self._lock_fd)
                self._lock_fd = None


def prepare_root(
    root: Path | None = None,
    *,
    workspace: Path | None = None,
    backend_dir: Path | None = None,
    create: bool = True,
) -> WorkerRoot:
    """Validate (and on first use create) the worker root, then lock it exclusively."""
    workspace = (workspace or get_workspace_root()).resolve()
    wanted = expected_root(workspace)
    root = Path(root) if root is not None else wanted
    if not root.is_absolute():
        root = workspace / root
    if _has_symlink(root, workspace) or _has_symlink(wanted, workspace):
        raise IsolationError(f"Cloud worker root must not involve symlinks: {root}")
    if root.absolute() != wanted:
        raise IsolationError(f"Cloud worker root must be {wanted}, got {root}")
    for local in local_jobs_roots(workspace, backend_dir):
        if _overlaps(wanted, local):
            raise IsolationError("Cloud worker root overlaps the local jobs directory; refusing to start")
    if not wanted.exists():
        if not create:
            raise IsolationError(f"Cloud worker root does not exist: {wanted}")
        wanted.mkdir(parents=True)
        (wanted / ROOT_MARKER).write_text("NeuralCanvas cloud worker root. Do not point JOBS_ROOT here.\n")
    if not wanted.is_dir() or wanted.is_symlink():
        raise IsolationError(f"Cloud worker root is not a directory: {wanted}")
    if not (wanted / ROOT_MARKER).is_file():
        raise IsolationError(f"Cloud worker root is missing its marker file {ROOT_MARKER}")
    fd = os.open(wanted / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(fd)
        raise IsolationError("Another cloud worker is already using this root") from exc
    return WorkerRoot(path=wanted, _lock_fd=fd)


def write_job_marker(job_dir: Path, job_id: str) -> None:
    (job_dir / JOB_MARKER).write_text(json.dumps({"job_id": job_id}), encoding="utf-8")


def job_marker_matches(job_dir: Path, job_id: str) -> bool:
    marker = job_dir / JOB_MARKER
    if marker.is_symlink() or not marker.is_file():
        return False
    try:
        return json.loads(marker.read_text(encoding="utf-8")).get("job_id") == job_id
    except (OSError, ValueError):
        return False

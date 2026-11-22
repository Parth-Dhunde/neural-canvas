"""Receiving relayed uploads on Render within fixed resource limits (Revision 7 §5).

- at most ``max_concurrent_transfers`` bodies at once; the next gets 503 before its token is used;
- temp disk: free space must cover the body plus a reserve, and the app's own temp use stays
  within ``temp_disk_budget_bytes``;
- bodies stream to ``<tmp>/<boot_id>/<receive_id>.part`` in 1 MiB chunks while SHA-256 is
  computed; the file is always deleted afterwards; a restart deletes the whole temp folder.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

IDLE_TIMEOUT_SECONDS = 30.0
MIN_RATE_BYTES_PER_SECOND = 128 * 1024
MAX_RECEIVE_SECONDS = 600.0
CHUNK = 1024 * 1024

MAGIC = {
    "image/jpeg": lambda head: head.startswith(b"\xff\xd8\xff"),
    "image/png": lambda head: head.startswith(b"\x89PNG\r\n\x1a\n"),
    "model/gltf-binary": lambda head: head.startswith(b"glTF"),
    "application/octet-stream": lambda head: head.startswith(b"ply\n") or head.startswith(b"ply\r\n"),
    "model/obj": lambda head: b"\x00" not in head,
    "text/plain": lambda head: b"\x00" not in head,
    "application/json": lambda head: head.lstrip()[:1] in (b"{", b"["),
}


def total_receive_timeout(size: int) -> float:
    return min(MAX_RECEIVE_SECONDS, 60.0 + size / MIN_RATE_BYTES_PER_SECOND)


class CapacityError(Exception):
    def __init__(self, status: int, message: str, retry_after: int = 5) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after


class ReceiveFailed(Exception):
    """The body did not arrive completely (timeout, disconnect, disk full)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class ReceiveRejected(Exception):
    """The body arrived but is not the declared file."""


@dataclass
class TransferGate:
    root: Path
    max_concurrent: int
    disk_budget: int
    disk_reserve: int
    boot_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    _active: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def boot_dir(self) -> Path:
        return self.root / self.boot_id

    def reset(self) -> None:
        """At startup: no transfer survives a restart, so the whole temp folder goes."""
        shutil.rmtree(self.root, ignore_errors=True)
        self.boot_dir.mkdir(parents=True, exist_ok=True)

    def acquire(self, size: int) -> str:
        with self._lock:
            if len(self._active) >= self.max_concurrent:
                raise CapacityError(503, "The server is busy with other uploads. Retrying shortly.")
            if sum(self._active.values()) + size > self.disk_budget - self.disk_reserve:
                raise CapacityError(503, "The server is busy with other uploads. Retrying shortly.")
            self.boot_dir.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.boot_dir).free
            if free < size + self.disk_reserve:
                raise CapacityError(503, "Server storage is temporarily full. Retrying shortly.", 30)
            receive_id = uuid.uuid4().hex
            self._active[receive_id] = size
            return receive_id

    def release(self, receive_id: str) -> None:
        with self._lock:
            self._active.pop(receive_id, None)
        self.path_for(receive_id).unlink(missing_ok=True)

    def path_for(self, receive_id: str) -> Path:
        return self.boot_dir / f"{receive_id}.part"

    def janitor(self, max_age_seconds: float = 1200.0) -> int:
        """Delete temp files that no active transfer owns and that are older than 20 minutes."""
        removed = 0
        now = time.time()
        with self._lock:
            active = set(self._active)
        for path in self.root.glob("*/*.part"):
            if path.stem in active:
                continue
            try:
                if now - path.stat().st_mtime > max_age_seconds:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
        for directory in self.root.iterdir() if self.root.exists() else []:
            if directory.is_dir() and directory.name != self.boot_id and not any(directory.iterdir()):
                directory.rmdir()
        return removed


async def receive_body(chunks, path: Path, declared_size: int, declared_sha256: str,
                       content_type: str) -> None:
    """Stream the request body to ``path`` and verify size, hash and file type."""
    digest = hashlib.sha256()
    received = 0
    head = b""
    deadline = time.monotonic() + total_receive_timeout(declared_size)
    iterator = chunks.__aiter__()
    try:
        with path.open("wb") as handle:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ReceiveFailed(408, "The upload took too long and was stopped.")
                try:
                    chunk = await asyncio.wait_for(iterator.__anext__(), min(IDLE_TIMEOUT_SECONDS, remaining))
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError as exc:
                    raise ReceiveFailed(408, "The upload stalled and was stopped.") from exc
                if not chunk:
                    continue
                received += len(chunk)
                if received > declared_size:
                    raise ReceiveRejected("The file is larger than declared.")
                if len(head) < 4096:
                    head += chunk[: 4096 - len(head)]
                await asyncio.to_thread(_write_and_hash, handle, digest, chunk)
    except OSError as exc:
        raise ReceiveFailed(507, "Server storage is temporarily full. Retry shortly.") from exc
    except ReceiveFailed:
        raise
    except ReceiveRejected:
        raise
    except Exception as exc:  # client disconnect surfaces as various Starlette errors
        raise ReceiveFailed(400, "The upload was interrupted.") from exc
    if received < declared_size:
        raise ReceiveFailed(400, "The upload was interrupted before the whole file arrived.")
    if digest.hexdigest() != declared_sha256:
        raise ReceiveRejected("The file's SHA-256 does not match the declared value.")
    check = MAGIC.get(content_type)
    if check is None or not check(head):
        raise ReceiveRejected("The file content does not match its declared type.")


def _write_and_hash(handle, digest, chunk: bytes) -> None:
    handle.write(chunk)
    digest.update(chunk)


def free_bytes(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def ensure_dir(path: Path) -> Path:
    os.makedirs(path, exist_ok=True)
    return path

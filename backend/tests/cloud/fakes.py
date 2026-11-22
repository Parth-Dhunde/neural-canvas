"""In-memory object store with fault injection (versions, late landings, definite failures)."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.cloud.storage import AmbiguousWriteFailure, DefiniteWriteFailure, VersionInfo


@dataclass
class StoredVersion:
    key: str
    version_id: str
    data: bytes
    metadata: dict[str, str]
    last_modified: datetime


@dataclass
class FakeObjectStore:
    versions: list[StoredVersion] = field(default_factory=list)
    # Fault injection for the next put_object call(s)
    fail_next: str | None = None          # "definite" | "ambiguous_before" | "ambiguous_after"
    held: list[StoredVersion] = field(default_factory=list)  # landed later via land_held()
    presigned: list[tuple[str, str]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def total_bytes(self) -> int:
        return sum(len(v.data) for v in self.versions)

    def put_object(self, key, path: Path, size, content_type, metadata, deadline_seconds) -> str:
        data = Path(path).read_bytes()
        assert len(data) == size
        mode, self.fail_next = self.fail_next, None
        version = StoredVersion(key, uuid.uuid4().hex, data, dict(metadata), datetime.now(timezone.utc))
        if mode == "definite":
            raise DefiniteWriteFailure(403, "storage_cap_exceeded")
        if mode == "ambiguous_before":
            raise AmbiguousWriteFailure("connection reset before the body was stored")
        if mode == "ambiguous_after":  # B2 stored it, but the response never arrived
            with self._lock:
                self.versions.append(version)
            raise AmbiguousWriteFailure("read timeout after the body was sent")
        if mode == "late":  # B2 will finish storing it later (land_held)
            self.held.append(version)
            raise AmbiguousWriteFailure("read timeout; the write is still in flight")
        with self._lock:
            self.versions.append(version)
        return version.version_id

    def land_held(self, when: datetime | None = None) -> list[StoredVersion]:
        landed, self.held = self.held, []
        with self._lock:
            for version in landed:
                version.last_modified = when or datetime.now(timezone.utc)
                self.versions.append(version)
        return landed

    def add_external(self, key: str, data: bytes, when: datetime | None = None) -> StoredVersion:
        version = StoredVersion(key, uuid.uuid4().hex, data, {}, when or datetime.now(timezone.utc))
        with self._lock:
            self.versions.append(version)
        return version

    def list_versions(self, key: str) -> list[VersionInfo]:
        with self._lock:
            return [VersionInfo(v.key, v.version_id, len(v.data), v.last_modified)
                    for v in self.versions if v.key == key]

    def head_version(self, key, version_id):
        with self._lock:
            for v in self.versions:
                if v.key == key and v.version_id == version_id:
                    return {**v.metadata, "__size": str(len(v.data))}
        return None

    def delete_version(self, key, version_id) -> None:
        with self._lock:
            self.versions = [v for v in self.versions if not (v.key == key and v.version_id == version_id)]

    def presign_get(self, key, version_id, ttl_seconds, filename, content_type) -> str:
        if not version_id:
            raise ValueError("presigned reads must be version-pinned")
        self.presigned.append((key, version_id))
        return f"https://fake-b2.example/{key}?versionId={version_id}&ttl={ttl_seconds}"

    def scan(self) -> list[VersionInfo]:
        with self._lock:
            return [VersionInfo(v.key, v.version_id, len(v.data), v.last_modified) for v in self.versions]

    def read(self, key: str, version_id: str) -> bytes:
        for v in self.versions:
            if v.key == key and v.version_id == version_id:
                return v.data
        raise KeyError(key)

"""The single B2 write path: one PutObject per attempt, tracked through durable states.

    begin_attempt  → reserved  (reservation moved to the attempt; nothing sent)
    mark_sending   → writing   (committed before the first byte; bandwidth charged)
    PutObject
    commit_attempt → committed | superseded

The handler never releases a reservation. An ambiguous outcome leaves the attempt in
``writing`` for the reconciler, which adopts the version or deletes it after ``safe_after``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import psycopg

from app.cloud.db import CloudError, Database
from app.cloud.storage import AmbiguousWriteFailure, DefiniteWriteFailure, ObjectStore

LOCAL_SEND_DEADLINE_SECONDS = 600.0
COMMIT_RETRIES = 3


@dataclass(frozen=True)
class WriteResult:
    outcome: str  # committed | superseded | pending | refused
    object_id: int
    attempt_id: str | None
    detail: str | None = None


def execute_write(
    db: Database,
    store: ObjectStore,
    token_hash: bytes,
    temp_file: Path,
    *,
    size: int,
    content_type: str,
    sha256: str,
    object_id: int,
    send_deadline: float = LOCAL_SEND_DEADLINE_SECONDS,
) -> WriteResult:
    try:
        row = db.call("begin_attempt", token_hash)[0]
    except CloudError:
        db.call("receive_failed", token_hash)
        raise
    attempt_id = str(row["attempt_id"])
    key = row["object_key"]
    try:
        db.call("mark_sending", attempt_id)
    except Exception:
        # Nothing was sent. mark_unsent is a no-op if the reconciler already moved it.
        db.call("mark_unsent", attempt_id)
        raise
    try:
        version = store.put_object(
            key, temp_file, size, content_type,
            {"nc-attempt": attempt_id, "nc-object": str(object_id), "nc-sha256": sha256},
            send_deadline,
        )
    except DefiniteWriteFailure as exc:
        db.call("fail_definite", attempt_id)
        detail = "storage_cap" if exc.code.lower().find("cap") >= 0 else exc.code
        return WriteResult("refused", object_id, attempt_id, detail)
    except AmbiguousWriteFailure as exc:
        return WriteResult("pending", object_id, attempt_id, str(exc))
    last_error: Exception | None = None
    for attempt in range(COMMIT_RETRIES):
        try:
            outcome = db.scalar("commit_attempt", attempt_id, version, size)
            return WriteResult(outcome, object_id, attempt_id)
        except CloudError:
            raise
        except psycopg.Error as exc:  # database unreachable: retry, then leave it to recovery
            last_error = exc
            time.sleep(0.5 * (attempt + 1))
    return WriteResult("pending", object_id, attempt_id, f"commit deferred: {type(last_error).__name__}")

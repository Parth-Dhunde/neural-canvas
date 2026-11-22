"""Shared helpers for cloud ledger tests."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

from app.cloud.db import Database
from app.cloud.tokens import new_transfer_token
from app.cloud.writer import execute_write

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60


def jpeg(size: int, seed: int = 0) -> bytes:
    body = bytes((seed + i) % 251 for i in range(max(0, size - len(JPEG))))
    return (JPEG + body)[:size]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def bw(size: int, overhead: float = 1.10) -> int:
    return math.ceil(size * overhead)


def ledger(db_owner) -> dict:
    row = db_owner.execute(
        "SELECT accounted_bytes, unexplained_bytes FROM neuralcanvas.storage_usage"
    ).fetchone()
    return {"accounted": row[0], "unexplained": row[1], "L": row[0] + row[1]}


def bandwidth(db_owner) -> dict:
    row = db_owner.execute(
        "SELECT held_bytes, charged_bytes FROM neuralcanvas.bandwidth_months "
        "WHERE month = date_trunc('month', now() AT TIME ZONE 'UTC')::date"
    ).fetchone()
    return {"held": row[0], "charged": row[1]} if row else {"held": 0, "charged": 0}


def age_attempts(db_owner, minutes: int, attempt_id=None) -> None:
    """Move attempt clocks into the past (tests cannot wait 26 minutes for safe_after)."""
    where = "WHERE id = %s" if attempt_id else ""
    params = (attempt_id,) if attempt_id else None
    db_owner.execute(
        f"""UPDATE neuralcanvas.attempts SET
              created_at = created_at - make_interval(mins => {minutes}),
              write_deadline = write_deadline - make_interval(mins => {minutes}),
              safe_after = safe_after - make_interval(mins => {minutes}),
              deleting_since = deleting_since - make_interval(mins => {minutes})
            {where}""",
        params,
    )


def request_upload(db: Database, job_id: str, name: str, data: bytes, content_type="image/jpeg"):
    raw, digest = new_transfer_token()
    row = db.call("request_upload", job_id, name, content_type, len(data), sha(data), digest)[0]
    return raw, digest, row["object_id"]


def upload(db: Database, store, tmp_path: Path, job_id: str, name: str, data: bytes):
    """Owner upload through the real write path (token → consume → attempt → PutObject)."""
    raw, digest, object_id = request_upload(db, job_id, name, data)
    info = db.call("consume_token", digest, "owner", None)[0]
    path = tmp_path / f"{name}.part"
    path.write_bytes(data)
    result = execute_write(
        db, store, digest, path, size=len(data), content_type=info["content_type"],
        sha256=info["declared_sha256"], object_id=object_id,
    )
    return result, object_id, digest

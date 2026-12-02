"""GPU queue status for one job: position, what is ahead, and an approximate wait.

Positions come from the same rules ``claim_job`` uses: eligible jobs are queued, not being
deleted and not cancelled, ordered by ``queued_at`` and then ``id``; only one job runs on the GPU
at a time. A short-lived snapshot is shared by every request, so all clients see the same numbers
and frequent polling costs at most one set of queries per ``ttl`` seconds. Responses carry only
the caller's own position and counts, never another job's id, name or files.
"""

from __future__ import annotations

import statistics
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.cloud.db import Database

SNAPSHOT_TTL_SECONDS = 5.0
# The worker contacts the API at least every 30 s: claim polls while idle (runner.POLL_SECONDS),
# heartbeats while running (runner.HEARTBEAT_SECONDS) and hello refreshes while waiting
# (runner.HELLO_REFRESH_SECONDS). Four missed contacts mean it is offline.
WORKER_CONTACT_INTERVAL_SECONDS = 30
WORKER_ONLINE_WINDOW_SECONDS = 4 * WORKER_CONTACT_INTERVAL_SECONDS
# Estimates need this many recent completed runs, and use at most HISTORY_LIMIT of them.
MIN_HISTORY = 3
HISTORY_LIMIT = 20
# Suggested client polling intervals (the client adds jitter).
POLL_QUEUED_SECONDS = 10
POLL_RUNNING_SECONDS = 30
POLL_IDLE_SECONDS = 60


@dataclass(frozen=True)
class QueueSnapshot:
    order: tuple[str, ...]  # eligible queued job ids, in claim order
    running: int
    worker_online: bool
    worker_last_seen: datetime | None
    durations: tuple[float, ...]  # recent completed pipeline durations (seconds)
    taken_at: datetime

    def position(self, job_id: str) -> int | None:
        try:
            return self.order.index(job_id) + 1
        except ValueError:
            return None


def take_snapshot(db: Database) -> QueueSnapshot:
    order = db.all(
        """SELECT id FROM neuralcanvas.jobs
            WHERE status = 'queued' AND delete_requested_at IS NULL AND cancel_requested_at IS NULL
            ORDER BY queued_at, id"""
    )
    running = db.one("SELECT count(*) AS n FROM neuralcanvas.jobs WHERE status = 'running'")
    worker = db.one(
        f"""SELECT max(last_seen) AS last_seen,
                   count(*) FILTER (WHERE last_seen > now() - interval '{WORKER_ONLINE_WINDOW_SECONDS} seconds') AS online
              FROM neuralcanvas.worker_status"""
    )
    history = db.all(
        f"""SELECT (job_view->>'pipeline_duration_seconds')::float8 AS seconds
              FROM neuralcanvas.jobs
             WHERE status = 'completed' AND jsonb_typeof(job_view->'pipeline_duration_seconds') = 'number'
               AND (job_view->>'pipeline_duration_seconds')::float8 > 0
             ORDER BY completed_at DESC NULLS LAST LIMIT {HISTORY_LIMIT}"""
    )
    return QueueSnapshot(
        order=tuple(r["id"] for r in order),
        running=int(running["n"]),
        worker_online=bool(worker["online"]),
        worker_last_seen=worker["last_seen"],
        durations=tuple(float(r["seconds"]) for r in history),
        taken_at=datetime.now(timezone.utc),
    )


class QueueCache:
    """One snapshot per ``ttl`` seconds for the whole process; invalidated on queue changes."""

    def __init__(self, ttl: float = SNAPSHOT_TTL_SECONDS, clock=time.monotonic) -> None:
        self.ttl = ttl
        self.clock = clock
        self._lock = threading.Lock()
        self._snapshot: QueueSnapshot | None = None
        self._expires = 0.0
        self.refreshes = 0

    def get(self, db: Database) -> QueueSnapshot:
        with self._lock:
            now = self.clock()
            if self._snapshot is None or now >= self._expires:
                self._snapshot = take_snapshot(db)
                self._expires = now + self.ttl
                self.refreshes += 1
            return self._snapshot

    def invalidate(self) -> None:
        with self._lock:
            self._snapshot = None


def estimate_wait(ahead: int, running: int, durations: tuple[float, ...], worker_online: bool) -> dict[str, Any]:
    """An approximate wait range, or the honest reason there is none.

    Each job ahead is assumed to take the median recent duration; a running job has, on
    average, about half of one left. The range is deliberately wide (0.6× to 1.5×).
    """
    if not worker_online:
        return {"available": False, "reason": "worker_offline"}
    if len(durations) < MIN_HISTORY:
        return {"available": False, "reason": "not_enough_history", "based_on": len(durations)}
    median = statistics.median(durations)
    center = (ahead + 0.5 * min(running, 1)) * median
    if center <= 0:
        return {"available": True, "starting_soon": True, "low_seconds": 0, "high_seconds": 0,
                "based_on": len(durations), "approximate": True}
    return {
        "available": True,
        "starting_soon": False,
        "low_seconds": int(center * 0.6),
        "high_seconds": int(center * 1.5),
        "based_on": len(durations),
        "approximate": True,
    }


def job_queue_view(snapshot: QueueSnapshot, job: dict) -> dict[str, Any]:
    """The queue as seen by one job's owner (counts only; no other job is identified)."""
    status = job["status"]
    position = snapshot.position(job["id"]) if status == "queued" else None
    in_queue = position is not None
    ahead = position - 1 if in_queue else None
    if in_queue:
        poll = POLL_QUEUED_SECONDS
    elif status == "running":
        poll = POLL_RUNNING_SECONDS
    else:
        poll = POLL_IDLE_SECONDS
    return {
        "job_id": job["id"],
        "status": status,
        "in_queue": in_queue,
        "position": position,
        "ahead": ahead,
        "waiting": len(snapshot.order),
        "gpu_busy": snapshot.running > 0,
        "running_is_this_job": status == "running",
        "worker_online": snapshot.worker_online,
        "worker_last_seen": snapshot.worker_last_seen.isoformat() if snapshot.worker_last_seen else None,
        "estimate": estimate_wait(ahead, snapshot.running, snapshot.durations, snapshot.worker_online)
        if in_queue else None,
        "checked_at": snapshot.taken_at.isoformat(),
        "poll_after_seconds": poll,
    }

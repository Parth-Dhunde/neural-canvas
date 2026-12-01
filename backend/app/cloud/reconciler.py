"""Reconciliation: resolve unclear writes, delete and release attempts, scan storage.

Runs inside the Render process under a maintenance lease (one instance at a time). Every
release needs a confirming listing that started after the deletes (and after ``safe_after``
for attempts that may have sent bytes); the database enforces those conditions.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from app.cloud.db import Database
from app.cloud.storage import ObjectStore, VersionInfo

logger = logging.getLogger("neuralcanvas.cloud.reconciler")

SCAN_EVERY = timedelta(hours=6)
# After this API instance starts, expired leases are left alone for this long. While the API
# was unreachable, workers could not renew their leases; this gives a worker that kept running
# time to reconnect and renew (an expired lease is still its holder's until it is requeued).
LEASE_RECONNECT_GRACE_SECONDS = 300.0


@dataclass
class ReconcileReport:
    expired: int = 0
    requeued: int = 0
    adopted: int = 0
    unsent: int = 0
    to_deleting: int = 0
    released: int = 0
    purged: list[str] = field(default_factory=list)
    scanned: bool = False
    orphans_deleted: int = 0


class Reconciler:
    def __init__(self, db: Database, store: ObjectStore, *, holder: uuid.UUID | None = None,
                 lease_grace_seconds: float = 0.0) -> None:
        self.db = db
        self.store = store
        self.holder = holder or uuid.uuid4()
        self.lease_grace_until = time.monotonic() + lease_grace_seconds

    def _db_now(self):
        return self.db.one("SELECT now() AS now")["now"]

    def run_once(self, *, force_scan: bool = False) -> ReconcileReport:
        report = ReconcileReport()
        if not self.db.scalar("claim_maintenance", self.holder, 300):
            return report
        report.expired = int(self.db.scalar("expire_stale") or 0)
        if time.monotonic() >= self.lease_grace_until:
            report.requeued = int(self.db.scalar("requeue_expired_leases") or 0)
        for attempt in self.db.call("due_attempts", 200):
            try:
                # Follow an attempt through several states in one pass (e.g. unsent →
                # deleting → released), re-reading it after every change.
                for _ in range(4):
                    before = attempt["state"]
                    self._handle_attempt(attempt, report)
                    fresh = self.db.one(
                        """SELECT a.id AS attempt_id, a.state, a.object_key, a.object_id,
                                  o.declared_size, a.sent, a.write_deadline, a.safe_after,
                                  a.deleting_since
                             FROM neuralcanvas.attempts a JOIN neuralcanvas.objects o ON o.id = a.object_id
                            WHERE a.id = %s""",
                        (attempt["attempt_id"],),
                    )
                    if fresh is None or fresh["state"] == before or fresh["state"] in ("released", "committed"):
                        break
                    attempt = fresh
            except Exception:  # one bad attempt must not stop the others
                logger.exception("reconcile failed for attempt %s", attempt["attempt_id"])
        report.purged = [row["purge_deleted_jobs"] for row in self.db.call("purge_deleted_jobs")]
        if force_scan or self._scan_due():
            self.scan(report)
        return report

    # ------------------------------------------------------------------ attempts
    def _handle_attempt(self, attempt: dict, report: ReconcileReport) -> None:
        attempt_id = attempt["attempt_id"]
        state = attempt["state"]
        key = attempt["object_key"]
        if state == "reserved":
            if self.db.scalar("reconcile_unsent", attempt_id):
                report.unsent += 1
            return
        if state == "writing":
            started = self._db_now()
            match = self._matching_version(key, str(attempt_id), int(attempt["declared_size"]))
            if match is not None:
                outcome = self.db.scalar("commit_attempt", attempt_id, match.version_id, match.size)
                report.adopted += 1
                logger.info("adopted attempt %s as %s", attempt_id, outcome)
                return
            if self.db.scalar("attempt_to_deleting", attempt_id, started, False):
                report.to_deleting += 1
            return
        if state in ("failed_unsent", "failed_definite", "superseded"):
            if self.db.scalar("attempt_to_deleting", attempt_id, self._db_now(), True):
                report.to_deleting += 1
            return
        if state == "deleting":
            for version in self.store.list_versions(key):
                self.store.delete_version(key, version.version_id)
            confirm_started = self._db_now()
            if not self.store.list_versions(key):
                if self.db.scalar("release_attempt", attempt_id, confirm_started):
                    report.released += 1

    def _matching_version(self, key: str, attempt_id: str, size: int) -> VersionInfo | None:
        candidates = []
        for version in self.store.list_versions(key):
            if version.is_delete_marker or version.size != size:
                continue
            meta = self.store.head_version(key, version.version_id) or {}
            if meta.get("nc-attempt") == attempt_id:
                candidates.append(version)
        if not candidates:
            return None
        return min(candidates, key=lambda v: v.last_modified)

    # ------------------------------------------------------------------ scans
    def _scan_due(self) -> bool:
        row = self.db.one("SELECT changes_since_scan, scanned_at, now() AS now FROM neuralcanvas.storage_usage")
        return bool(row["changes_since_scan"]) or row["scanned_at"] is None or row["now"] - row["scanned_at"] > SCAN_EVERY

    def scan(self, report: ReconcileReport | None = None) -> list[dict]:
        report = report or ReconcileReport()
        scan_id = self.db.scalar("begin_scan")
        versions = [
            {"key": v.key, "version_id": v.version_id, "size": v.size,
             "last_modified": v.last_modified.isoformat()}
            for v in self.store.scan()
        ]
        orphans = self.db.call("commit_scan", scan_id, json.dumps(versions))
        report.scanned = True
        for orphan in orphans:
            key, version_id = orphan["object_key"], orphan["version_id"]
            self.store.delete_version(key, version_id)
            if all(v.version_id != version_id for v in self.store.list_versions(key)):
                self.db.call("apply_orphan_deletion", scan_id, key, version_id)
                report.orphans_deleted += 1
        return orphans

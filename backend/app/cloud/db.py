"""Database access for the cloud API (restricted app role, Neon pooled endpoint).

Every ledger change goes through a SECURITY DEFINER function; this module only calls them and
maps their SQLSTATE codes (``NCxxx``) to HTTP errors with user-facing messages.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# SQLSTATE → (HTTP status, message shown to the user)
ERRORS: dict[str, tuple[int, str]] = {
    "NC000": (400, "The request was invalid."),
    "NC001": (409, "This job already has the maximum number of photos allowed per job."),
    "NC002": (413, "This job's uploads would exceed the per-job size limit."),
    "NC004": (507, "The cloud storage quota is full. Delete jobs to free space."),
    "NC011": (429, "The monthly cloud transfer budget is used up. Uploads and processing resume next month."),
    "NC012": (503, "Cloud transfers are stopped: Render's bandwidth meter is close to its free limit."),
    "NC013": (409, "A meter reading cannot be lower than the previous one this month."),
    "NC014": (422, "That limit is outside the allowed range."),
    "NC020": (404, "Not found."),
    "NC021": (409, "This file was already uploaded."),
    "NC022": (409, "A different file with the same name is already being uploaded."),
    "NC023": (409, "This file is still being checked from a previous attempt. Try again in a few minutes."),
    "NC024": (429, "Too many upload attempts for this file."),
    "NC025": (423, "Uploads for this job are locked after repeated rejected files."),
    "NC030": (409, "The worker no longer holds this job's lease."),
    "NC032": (409, "This job no longer accepts uploads."),
    "NC033": (409, "Upload at least one image before starting."),
    "NC034": (409, "Some uploads have not finished. Retry those files (upload the same files again), "
                   "or wait for them to expire, before starting reconstruction."),
    "NC035": (409, "Not every output has been uploaded yet."),
    "NC036": (409, "Add more photos before starting: a reconstruction needs at least the minimum number of photos from different directions."),
    "NC037": (409, "Only a failed or cancelled job can be retried."),
    "NC040": (401, "The transfer token is invalid, used or expired."),
    "NC041": (409, "This file can no longer be uploaded."),
    "NC050": (409, "The upload attempt is not in the expected state."),
    "NC052": (409, "The upload could not be committed."),
    "NC053": (409, "The stored size does not match the declared size."),
    "NC060": (409, "This job is running. Cancel the run and wait for it to stop before deleting."),
    "NC061": (409, "This job is being deleted."),
    "NC070": (409, "The storage scan is no longer current."),
}


class CloudError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def to_cloud_error(exc: psycopg.Error) -> CloudError | None:
    state = getattr(exc.diag, "sqlstate", None) if hasattr(exc, "diag") else None
    if state and state in ERRORS:
        status, message = ERRORS[state]
        return CloudError(status, state, message)
    return None


class Database:
    """A small connection pool; transaction-pooler safe (no server-side prepared statements)."""

    # Rough bytes Render sends to Neon per call, for the bandwidth estimate (not a measurement).
    NEON_BYTES_PER_CALL = 2048

    def __init__(self, url: str, *, max_size: int = 3) -> None:
        self._pool = ConnectionPool(
            url,
            min_size=0,
            max_size=max_size,
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            open=False,
            timeout=10,
            max_idle=60,
        )
        self._calls = 0
        self._calls_lock = threading.Lock()

    def open(self) -> None:
        self._pool.open(wait=False)

    def close(self) -> None:
        self._pool.close()

    def take_call_count(self) -> int:
        with self._calls_lock:
            calls, self._calls = self._calls, 0
        return calls

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        with self._calls_lock:
            self._calls += 1
        with self._pool.connection() as conn:
            yield conn

    def _run(self, query: str, params: tuple | dict | None, fetch: str) -> Any:
        try:
            with self.connection() as conn:
                cur = conn.execute(query, params)
                if fetch == "one":
                    return cur.fetchone()
                if fetch == "all":
                    return cur.fetchall()
                return None
        except psycopg.Error as exc:
            mapped = to_cloud_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

    def one(self, query: str, params: tuple | dict | None = None) -> dict | None:
        return self._run(query, params, "one")

    def all(self, query: str, params: tuple | dict | None = None) -> list[dict]:
        return self._run(query, params, "all")

    def call(self, function: str, *args: Any) -> list[dict]:
        """Call a neuralcanvas_private function that returns rows."""
        placeholders = ", ".join(["%s"] * len(args))
        return self.all(f"SELECT * FROM neuralcanvas_private.{function}({placeholders})", args)

    def scalar(self, function: str, *args: Any) -> Any:
        placeholders = ", ".join(["%s"] * len(args))
        row = self.one(f"SELECT neuralcanvas_private.{function}({placeholders}) AS value", args)
        return None if row is None else row["value"]

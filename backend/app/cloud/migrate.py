"""Migration runner for the cloud schema (expand-and-contract, one transaction per migration).

Usage (as the database owner, over the *direct* connection, never the pooler):

    DATABASE_OWNER_URL=... python -m app.cloud.migrate status
    DATABASE_OWNER_URL=... python -m app.cloud.migrate plan
    DATABASE_OWNER_URL=... python -m app.cloud.migrate apply

Rules:
- each file declares ``-- version: NNNN`` and ``-- kind: expand|contract``;
- applied files must keep their checksum (no editing history);
- a contract migration also declares ``-- requires_code_min: X.Y.Z`` and is refused unless every
  API instance seen in the last 15 minutes runs at least that version, and one has run it for
  7 days;
- after every migration the privilege postconditions run; any failure rolls it back.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
HEADER = re.compile(r"^--\s*(version|kind|requires_code_min):\s*(\S+)\s*$", re.MULTILINE)
LOCK_KEY = 0x4E43_4D49  # "NCMI"

# Functions the app role may execute once 0002 is applied (checked after every migration).
EXPECTED_APP_FUNCTIONS = frozenset(
    {
        "create_job", "submit_job", "cancel_job", "request_delete", "request_upload",
        "request_output_upload", "consume_token", "receive_failed", "reject_upload",
        "begin_attempt", "mark_sending", "mark_unsent", "commit_attempt", "fail_definite",
        "claim_maintenance", "due_attempts", "reconcile_unsent", "attempt_to_deleting",
        "release_attempt", "expire_stale", "requeue_expired_leases", "purge_deleted_jobs",
        "begin_scan", "commit_scan", "apply_orphan_deletion", "worker_seen", "claim_job",
        "heartbeat", "append_logs", "job_inputs", "finish_job", "download_target",
        "budget_status", "record_meter", "set_bandwidth_limit", "add_api_bytes",
        "register_instance",
    }
)
# Functions added by later migrations: the app role must be able to execute each one once its
# migration has created it (and only then, so the check also holds while older ones apply).
LATER_APP_FUNCTIONS = {"retry_job": "0003"}


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    version: str
    kind: str
    path: Path
    sql: str
    checksum: str
    requires_code_min: str | None
    down_path: Path | None


def _parse(path: Path) -> Migration:
    sql = path.read_text(encoding="utf-8")
    headers = {key: value for key, value in HEADER.findall(sql)}
    version = headers.get("version")
    kind = headers.get("kind")
    if not version or not re.fullmatch(r"\d{4}", version) or not path.name.startswith(version + "_"):
        raise MigrationError(f"{path.name}: missing or mismatched '-- version:' header")
    if kind not in ("expand", "contract"):
        raise MigrationError(f"{path.name}: '-- kind:' must be expand or contract")
    requires = headers.get("requires_code_min")
    if kind == "contract" and not requires:
        raise MigrationError(f"{path.name}: contract migrations need '-- requires_code_min:'")
    down = path.with_name(path.name.replace(".sql", ".down.sql"))
    return Migration(
        version=version,
        kind=kind,
        path=path,
        sql=sql,
        checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
        requires_code_min=requires,
        down_path=down if down.is_file() else None,
    )


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    files = sorted(
        p for p in directory.glob("[0-9][0-9][0-9][0-9]_*.sql") if not p.name.endswith(".down.sql")
    )
    migrations = [_parse(p) for p in files]
    versions = [m.version for m in migrations]
    if len(set(versions)) != len(versions):
        raise MigrationError("duplicate migration versions")
    return migrations


def refuse_pooler(url: str) -> None:
    host = urlparse(url).hostname or ""
    if "-pooler" in host:
        raise MigrationError("Use the direct (non-pooled) connection string for migrations")


def ensure_meta(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute("CREATE SCHEMA IF NOT EXISTS neuralcanvas_meta")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS neuralcanvas_meta.schema_migrations (
                 version text PRIMARY KEY CHECK (version ~ '^[0-9]{4}$'),
                 kind text NOT NULL CHECK (kind IN ('expand', 'contract')),
                 checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
                 applied_at timestamptz NOT NULL DEFAULT now())"""
        )


def applied(conn: psycopg.Connection) -> dict[str, tuple[str, str]]:
    rows = conn.execute("SELECT version, kind, checksum FROM neuralcanvas_meta.schema_migrations").fetchall()
    return {version: (kind, checksum) for version, kind, checksum in rows}


def plan(conn: psycopg.Connection, migrations: list[Migration]) -> list[Migration]:
    done = applied(conn)
    known = {m.version: m for m in migrations}
    for version, (_, checksum) in done.items():
        if version not in known:
            raise MigrationError(f"database has migration {version} that this code does not know")
        if known[version].checksum != checksum:
            raise MigrationError(f"migration {version} was edited after being applied")
    return [m for m in migrations if m.version not in done]


def _check_contract(conn: psycopg.Connection, migration: Migration) -> None:
    required = migration.requires_code_min
    older = conn.execute(
        """SELECT code_version FROM neuralcanvas.app_instances
            WHERE last_seen > now() - interval '15 minutes'
              AND string_to_array(code_version, '.')::int[] < string_to_array(%s, '.')::int[]
            LIMIT 1""",
        (required,),
    ).fetchone()
    if older:
        raise MigrationError(
            f"contract {migration.version} refused: an API instance running {older[0]} "
            f"(older than {required}) was seen in the last 15 minutes"
        )
    soaked = conn.execute(
        """SELECT 1 FROM neuralcanvas.app_instances
            WHERE string_to_array(code_version, '.')::int[] >= string_to_array(%s, '.')::int[]
              AND started_at < now() - interval '7 days'
              AND last_seen > now() - interval '15 minutes'
            LIMIT 1""",
        (required,),
    ).fetchone()
    if not soaked:
        raise MigrationError(
            f"contract {migration.version} refused: code {required} has not been running for 7 days"
        )


def postconditions(conn: psycopg.Connection) -> None:
    """Privilege invariants; raise to roll the current migration back."""
    if not conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = 'neuralcanvas'").fetchone():
        return
    public_exec = conn.execute(
        """SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private', 'neuralcanvas_meta')
              AND has_function_privilege('public', p.oid, 'EXECUTE')"""
    ).fetchall()
    if public_exec:
        raise MigrationError(f"postcondition: PUBLIC can execute {public_exec[0][0]}")
    wrong_owner = conn.execute(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private')
              AND c.relowner <> 'neuralcanvas_migrator'::regrole
           UNION ALL
           SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private')
              AND p.proowner <> 'neuralcanvas_migrator'::regrole"""
    ).fetchall()
    if wrong_owner:
        raise MigrationError(f"postcondition: {wrong_owner[0][0]} is not owned by neuralcanvas_migrator")
    writable = conn.execute(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private', 'neuralcanvas_meta')
              AND c.relkind IN ('r', 'p')
              AND (has_table_privilege('neuralcanvas_app', c.oid, 'INSERT')
                   OR has_table_privilege('neuralcanvas_app', c.oid, 'UPDATE')
                   OR has_table_privilege('neuralcanvas_app', c.oid, 'DELETE')
                   OR has_table_privilege('neuralcanvas_app', c.oid, 'TRUNCATE'))"""
    ).fetchall()
    if writable:
        raise MigrationError(f"postcondition: the app role can write {writable[0][0]}")
    sequences = conn.execute(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'neuralcanvas' AND c.relkind = 'S'
              AND (has_sequence_privilege('neuralcanvas_app', c.oid, 'USAGE')
                   OR has_sequence_privilege('neuralcanvas_app', c.oid, 'UPDATE'))"""
    ).fetchall()
    if sequences:
        raise MigrationError(f"postcondition: the app role can use sequence {sequences[0][0]}")
    tokens = conn.execute(
        "SELECT has_table_privilege('neuralcanvas_app', 'neuralcanvas.transfer_tokens', 'SELECT')"
    ).fetchone()[0]
    if tokens:
        raise MigrationError("postcondition: the app role can read transfer_tokens")
    executable = {
        row[0]
        for row in conn.execute(
            """SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private')
                  AND has_function_privilege('neuralcanvas_app', p.oid, 'EXECUTE')"""
        ).fetchall()
    }
    present = {
        row[0]
        for row in conn.execute(
            """SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'neuralcanvas_private' AND p.proname = ANY(%s)""",
            (list(LATER_APP_FUNCTIONS),),
        ).fetchall()
    }
    expected = EXPECTED_APP_FUNCTIONS | present
    if executable and executable != expected:
        extra = sorted(executable - expected)
        missing = sorted(expected - executable)
        raise MigrationError(f"postcondition: app function grants differ (extra={extra}, missing={missing})")


def apply_one(conn: psycopg.Connection, migration: Migration) -> None:
    with conn.transaction():
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '120s'")
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        if migration.version in applied(conn):
            return
        if migration.kind == "contract":
            _check_contract(conn, migration)
        conn.execute(migration.sql)
        postconditions(conn)
        conn.execute(
            "INSERT INTO neuralcanvas_meta.schema_migrations (version, kind, checksum) VALUES (%s, %s, %s)",
            (migration.version, migration.kind, migration.checksum),
        )


def rollback_one(conn: psycopg.Connection, migration: Migration) -> None:
    """Development and test only: run the down file of the latest applied migration."""
    if migration.down_path is None:
        raise MigrationError(f"migration {migration.version} has no down file")
    if migration.kind == "contract":
        raise MigrationError("contract migrations are never rolled back")
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        conn.execute(migration.down_path.read_text(encoding="utf-8"))
        postconditions(conn)
        conn.execute("DELETE FROM neuralcanvas_meta.schema_migrations WHERE version = %s", (migration.version,))


def migrate(url: str, *, directory: Path = MIGRATIONS_DIR, dry_run: bool = False) -> list[str]:
    refuse_pooler(url)
    migrations = load_migrations(directory)
    with psycopg.connect(url, autocommit=True) as conn:
        ensure_meta(conn)
        pending = plan(conn, migrations)
        if dry_run:
            return [f"{m.version} ({m.kind})" for m in pending]
        for migration in pending:
            apply_one(conn, migration)
        return [m.version for m in pending]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cloud.migrate")
    parser.add_argument("command", choices=["status", "plan", "apply", "down"])
    parser.add_argument("--url-env", default="DATABASE_OWNER_URL", help="environment variable holding the URL")
    args = parser.parse_args(argv)
    url = os.environ.get(args.url_env, "")
    if not url:
        print(f"{args.url_env} is not set", file=sys.stderr)
        return 2
    try:
        if args.command == "status":
            refuse_pooler(url)
            with psycopg.connect(url, autocommit=True) as conn:
                ensure_meta(conn)
                for version, (kind, _) in sorted(applied(conn).items()):
                    print(f"applied {version} ({kind})")
                for m in plan(conn, load_migrations()):
                    print(f"pending {m.version} ({m.kind})")
        elif args.command == "plan":
            pending = migrate(url, dry_run=True)
            print("\n".join(f"pending {p}" for p in pending) or "up to date")
        elif args.command == "apply":
            done = migrate(url)
            print("\n".join(f"applied {v}" for v in done) or "up to date")
        else:
            if os.environ.get("NC_MIGRATE_ALLOW_DOWN") != "1":
                print("down is for development databases; set NC_MIGRATE_ALLOW_DOWN=1", file=sys.stderr)
                return 2
            refuse_pooler(url)
            with psycopg.connect(url, autocommit=True) as conn:
                done = applied(conn)
                if not done:
                    print("nothing applied")
                    return 0
                latest = max(done)
                rollback_one(conn, {m.version: m for m in load_migrations()}[latest])
                print(f"rolled back {latest}")
    except (MigrationError, psycopg.Error) as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

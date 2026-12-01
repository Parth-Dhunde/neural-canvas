"""Migration runner, rollback exactness and the restricted app role's privileges."""

from __future__ import annotations

import shutil
import uuid

import psycopg
import pytest

from app.cloud.migrate import (
    MIGRATIONS_DIR,
    MigrationError,
    load_migrations,
    migrate,
    refuse_pooler,
    rollback_one,
)

SNAPSHOT = """
SELECT 'db' AS k, a.privilege_type || ':' || a.grantee::regrole::text || ':' || a.grantor::regrole::text
  FROM pg_database d, aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a
 WHERE d.datname = current_database() AND a.grantee <> 0
UNION ALL
SELECT 'db_public', a.privilege_type || ':' || a.grantor::regrole::text
  FROM pg_database d, aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a
 WHERE d.datname = current_database() AND a.grantee = 0
UNION ALL
SELECT 'schema_public', a.privilege_type || ':' || a.grantee::text || ':' || a.grantor::regrole::text
  FROM pg_namespace n, aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) a
 WHERE n.nspname = 'public'
UNION ALL
SELECT 'default_acl', d.defaclrole::regrole::text || ':' || d.defaclobjtype::text || ':' || COALESCE(d.defaclacl::text, '')
  FROM pg_default_acl d
UNION ALL
SELECT 'schemas', nspname FROM pg_namespace WHERE nspname LIKE 'neuralcanvas%'
ORDER BY 1, 2
"""


def snapshot(conn) -> list[tuple[str, str]]:
    return conn.execute(SNAPSHOT).fetchall()


def test_rollback_restores_exact_privileges_and_cycles(blank_db):
    """Up then down (newest first: 0003, 0002, 0001) restores every privilege entry, grantors
    included, and the default-privilege rows; repeated twice. The runner's bookkeeping schema
    stays."""
    with blank_db.owner() as conn:
        before = [r for r in snapshot(conn) if r != ("schemas", "neuralcanvas_meta")]
        migrations = {m.version: m for m in load_migrations()}
        for cycle in range(2):
            migrate(blank_db.owner_url)
            after_up = snapshot(conn)
            assert ("schemas", "neuralcanvas") in after_up and after_up != before
            rollback_one(conn, migrations["0003"])
            rollback_one(conn, migrations["0002"])
            rollback_one(conn, migrations["0001"])
            after_down = [r for r in snapshot(conn) if r != ("schemas", "neuralcanvas_meta")]
            assert after_down == before, f"cycle {cycle}: rollback is not exact"


def test_rollback_of_0001_refuses_when_data_exists(migrated_db):
    with migrated_db.owner() as conn:
        conn.execute("INSERT INTO neuralcanvas.jobs (id, name, engine, max_attempts) VALUES ('job_000001','x','Instant-NGP',2)")
        migrations = {m.version: m for m in load_migrations()}
        rollback_one(conn, migrations["0003"])
        rollback_one(conn, migrations["0002"])
        with pytest.raises(psycopg.Error, match="still holds data"):
            rollback_one(conn, migrations["0001"])


def test_public_privileges_are_unchanged_by_migrations(blank_db):
    with blank_db.owner() as conn:
        public_before = [r for r in snapshot(conn) if r[0] in ("db_public", "schema_public")]
        migrate(blank_db.owner_url)
        public_after = [r for r in snapshot(conn) if r[0] in ("db_public", "schema_public")]
    assert public_after == public_before


def test_app_role_is_restricted(migrated_db):
    with migrated_db.app() as app:
        for statement in (
            "INSERT INTO neuralcanvas.jobs (id, name, engine, max_attempts) VALUES ('job_999999','x','Instant-NGP',2)",
            "UPDATE neuralcanvas.storage_usage SET accounted_bytes = 0",
            "DELETE FROM neuralcanvas.objects",
            "UPDATE neuralcanvas.limits SET storage_budget_bytes = 1",
            "SELECT * FROM neuralcanvas.transfer_tokens",
            "SELECT nextval('neuralcanvas.job_number_seq')",
            "SELECT neuralcanvas_private._recharge(1)",
            "SELECT neuralcanvas_private._storage_add(1, false)",
            "SELECT neuralcanvas_private._bw_reserve(current_date, 1)",
            "CREATE TABLE public.nc_probe (x int)",
            "CREATE SCHEMA nc_probe",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(statement)
        assert app.execute("SELECT count(*) FROM neuralcanvas.jobs").fetchone()[0] == 0


def test_public_cannot_execute_any_cloud_function(migrated_db):
    with migrated_db.owner() as conn:
        rows = conn.execute(
            """SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname LIKE 'neuralcanvas%' AND has_function_privilege('public', p.oid, 'EXECUTE')"""
        ).fetchall()
    assert rows == []


def test_triggers_reject_illegal_transitions(migrated_db):
    with migrated_db.owner() as conn:
        conn.execute("INSERT INTO neuralcanvas.jobs (id, name, engine, max_attempts) VALUES ('job_000500','t','Instant-NGP',2)")
        conn.execute(
            """INSERT INTO neuralcanvas.objects (id, job_id, kind, role, display_name, content_type,
                 declared_size, declared_sha256, expires_at)
               VALUES (900, 'job_000500', 'original', 'original', 'a.jpg', 'image/jpeg', 10, %s, now())""",
            ("0" * 64,),
        )
        attempt = uuid.uuid4()
        conn.execute("INSERT INTO neuralcanvas.attempts (id, object_id, object_key) VALUES (%s, 900, 'k')", (attempt,))
        with pytest.raises(psycopg.Error, match="illegal attempt transition"):
            conn.execute("UPDATE neuralcanvas.attempts SET state = 'committed', version_id = 'v' WHERE id = %s", (attempt,))
        with pytest.raises(psycopg.Error, match="immutable"):
            conn.execute("UPDATE neuralcanvas.attempts SET object_key = 'other' WHERE id = %s", (attempt,))
        with pytest.raises(psycopg.Error, match="only released attempts"):
            conn.execute("DELETE FROM neuralcanvas.attempts WHERE id = %s", (attempt,))
        with pytest.raises(psycopg.Error, match="illegal object transition"):
            conn.execute("UPDATE neuralcanvas.objects SET state = 'deleting' WHERE id = 900")
        with pytest.raises(psycopg.Error, match="immutable"):
            conn.execute("UPDATE neuralcanvas.objects SET declared_size = 11 WHERE id = 900")


def test_preflight_refuses_when_public_can_create(blank_db):
    with blank_db.owner() as conn:
        conn.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
        with pytest.raises(psycopg.Error, match="preflight"):
            migrate(blank_db.owner_url)
        # Nothing from 0002 was recorded (0001 applied in its own transaction is fine)
        versions = [r[0] for r in conn.execute("SELECT version FROM neuralcanvas_meta.schema_migrations")]
        assert "0002" not in versions
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        migrate(blank_db.owner_url)


def test_edited_migration_is_refused(blank_db, tmp_path):
    migrate(blank_db.owner_url)
    copy = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, copy)
    target = copy / "0002_app_role_grants.sql"
    target.write_text(target.read_text() + "\n-- edited\n")
    with pytest.raises(MigrationError, match="edited"):
        migrate(blank_db.owner_url, directory=copy)


def test_contract_migration_needs_soaked_code(migrated_db, tmp_path):
    copy = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, copy)
    (copy / "0004_drop_something.sql").write_text(
        "-- version: 0004\n-- kind: contract\n-- requires_code_min: 2.0.0\nSELECT 1;\n"
    )
    with migrated_db.owner() as conn:
        conn.execute("INSERT INTO neuralcanvas.app_instances (instance_id, code_version) VALUES ('old', '1.0.0')")
        with pytest.raises(MigrationError, match="older than 2.0.0"):
            migrate(migrated_db.owner_url, directory=copy)
        conn.execute("DELETE FROM neuralcanvas.app_instances")
        conn.execute("INSERT INTO neuralcanvas.app_instances (instance_id, code_version) VALUES ('new', '2.0.0')")
        with pytest.raises(MigrationError, match="7 days"):
            migrate(migrated_db.owner_url, directory=copy)
        conn.execute("UPDATE neuralcanvas.app_instances SET started_at = now() - interval '8 days'")
        assert migrate(migrated_db.owner_url, directory=copy) == ["0004"]


def test_pooled_url_is_refused():
    with pytest.raises(MigrationError):
        refuse_pooler("postgresql://u:p@ep-abc-123-pooler.eu-central-1.aws.neon.tech/db")
    refuse_pooler("postgresql://u:p@ep-abc-123.eu-central-1.aws.neon.tech/db")


def test_migrations_are_expand_only_so_far():
    assert [(m.version, m.kind) for m in load_migrations()] == [
        ("0001", "expand"), ("0002", "expand"), ("0003", "expand")]


def test_0003_upgrades_an_existing_0002_database_with_jobs(blank_db, tmp_path):
    """Production path: a database at 0002 that already holds jobs gets 0003 applied."""
    old = tmp_path / "old"
    old.mkdir()
    for path in MIGRATIONS_DIR.glob("000[12]_*.sql"):
        shutil.copy(path, old / path.name)
    assert migrate(blank_db.owner_url, directory=old) == ["0001", "0002"]
    with blank_db.owner() as conn:
        conn.execute("INSERT INTO neuralcanvas.jobs (id, name, engine, max_attempts, status, queued_at) "
                     "VALUES ('job_000001', 'kept', 'Instant-NGP', 2, 'queued', now())")
        assert conn.execute("SELECT max_files_per_job FROM neuralcanvas.limits").fetchone() == (100,)
    assert migrate(blank_db.owner_url) == ["0003"]
    with blank_db.owner() as conn:
        assert conn.execute("SELECT name, status, lease_expiries FROM neuralcanvas.jobs").fetchone() == ("kept", "queued", 0)
        assert conn.execute("SELECT min_files_per_job, max_files_per_job, max_lease_expiries "
                            "FROM neuralcanvas.limits").fetchone() == (6, 2000, 10)
    with blank_db.app() as conn:
        assert conn.execute("SELECT has_function_privilege('neuralcanvas_private.retry_job(text)', 'EXECUTE')").fetchone() == (True,)
    assert migrate(blank_db.owner_url) == []  # idempotent

"""Fixtures for cloud tests: an embedded PostgreSQL (pgserver, inside the venv) and fakes.

No test here touches Neon, B2, Render or Vercel, or the local ``jobs/`` directory.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from urllib.parse import quote

import psycopg
import pytest

pgserver = pytest.importorskip("pgserver")

from app.cloud.bootstrap import run_bootstrap  # noqa: E402
from app.cloud.migrate import migrate  # noqa: E402


@pytest.fixture(scope="session")
def pg_server(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    yield server
    server.cleanup()


def _socket_url(server, database: str, user: str = "postgres") -> str:
    base = server.get_uri()  # postgresql://postgres:@/postgres?host=<socket dir>
    host = base.split("host=", 1)[1]
    return f"postgresql://{quote(user)}@/{database}?host={quote(host, safe='/')}"


class TestDatabase:
    def __init__(self, server, name: str) -> None:
        self.server = server
        self.name = name
        self.owner_url = _socket_url(server, name)
        self.app_url = _socket_url(server, name, "neuralcanvas_app")

    def owner(self) -> psycopg.Connection:
        return psycopg.connect(self.owner_url, autocommit=True)

    def app(self) -> psycopg.Connection:
        return psycopg.connect(self.app_url, autocommit=True)


@pytest.fixture
def blank_db(pg_server) -> Iterator[TestDatabase]:
    """A fresh database with the bootstrap roles, but no migrations applied."""
    name = f"nc_test_{secrets.token_hex(4)}"
    admin = _socket_url(pg_server, "postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    db = TestDatabase(pg_server, name)
    run_bootstrap(db.owner_url, secrets.token_urlsafe(16))
    yield db
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (name,)
        )
        conn.execute(f'DROP DATABASE IF EXISTS "{name}"')


@pytest.fixture
def migrated_db(blank_db) -> TestDatabase:
    migrate(blank_db.owner_url)
    return blank_db

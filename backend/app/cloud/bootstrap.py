"""One-time creation of the cloud database roles (run by the database owner, with approval).

    DATABASE_OWNER_URL=... python -m app.cloud.bootstrap --app-url-file <path>

Creates ``neuralcanvas_migrator`` (NOLOGIN, owns every cloud object) and ``neuralcanvas_app``
(LOGIN, restricted), generates the app role's password, and writes the app connection string
(pooled host) to ``--app-url-file`` with mode 0600. The password is never printed.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import quote, urlparse, urlunparse

import psycopg
from psycopg import sql

from app.cloud.migrate import MIGRATIONS_DIR, MigrationError, refuse_pooler

BOOTSTRAP_FILE = MIGRATIONS_DIR / "bootstrap_roles.sql"


def render_bootstrap_sql(password: str) -> sql.Composed:
    template = BOOTSTRAP_FILE.read_text(encoding="utf-8")
    before, after = template.split("{app_password_literal}", 1)
    if "{app_password_literal}" in after:
        raise MigrationError("bootstrap template has more than one password placeholder")
    return sql.SQL(before) + sql.Literal(password) + sql.SQL(after)


def run_bootstrap(owner_url: str, password: str) -> None:
    refuse_pooler(owner_url)
    with psycopg.connect(owner_url, autocommit=True) as conn:
        with conn.transaction():
            conn.execute(render_bootstrap_sql(password))


def pooled_app_url(owner_url: str, password: str) -> str:
    """The owner URL with the app role's credentials and the -pooler host (Neon naming)."""
    parsed = urlparse(owner_url)
    host = parsed.hostname or ""
    if host and "-pooler" not in host and host.endswith(".neon.tech"):
        first, _, rest = host.partition(".")
        host = f"{first}-pooler.{rest}"
    netloc = f"neuralcanvas_app:{quote(password, safe='')}@{host}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cloud.bootstrap")
    parser.add_argument("--app-url-file", required=True, type=Path)
    parser.add_argument("--url-env", default="DATABASE_OWNER_URL")
    args = parser.parse_args(argv)
    owner_url = os.environ.get(args.url_env, "")
    if not owner_url:
        print(f"{args.url_env} is not set", file=sys.stderr)
        return 2
    target: Path = args.app_url_file
    if target.exists():
        print(f"{target} already exists; refusing to overwrite it", file=sys.stderr)
        return 2
    password = secrets.token_urlsafe(32)
    try:
        run_bootstrap(owner_url, password)
    except (MigrationError, psycopg.Error) as exc:
        print(f"bootstrap failed: {exc}", file=sys.stderr)
        return 1
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(pooled_app_url(owner_url, password) + "\n")
    print(f"Roles created. The app DATABASE_URL was written to {target} (mode 0600).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

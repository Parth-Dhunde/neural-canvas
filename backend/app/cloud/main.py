"""Cloud API entry point: ``uvicorn app.cloud.main:app`` (Render).

Refuses to start unless ``CLOUD_MODE=1``, the configuration validates, and the database
schema is within the range this code supports. Local mode never imports this module.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.cloud import CODE_VERSION
from app.cloud.api import owner, transfer, worker
from app.cloud.db import Database
from app.cloud.queue import QueueCache
from app.cloud.reconciler import LEASE_RECONNECT_GRACE_SECONDS, Reconciler
from app.cloud.settings import CloudConfigError, CloudSettings, get_cloud_settings, require_valid
from app.cloud.storage import B2ObjectStore, ObjectStore
from app.cloud.transfer import TransferGate

logger = logging.getLogger("neuralcanvas.cloud")

# Schema compatibility (expand/contract): this code needs at least SCHEMA_MIN and understands
# contract migrations up to SCHEMA_MAX_CONTRACT. Expand migrations newer than this are fine.
SCHEMA_MIN = "0003"
SCHEMA_MAX_CONTRACT = "0002"
HEADER_ESTIMATE = 200  # bytes of status line and headers per response, for the estimate


class SchemaMismatch(RuntimeError):
    pass


def check_schema(db: Database) -> None:
    rows = db.all("SELECT version, kind FROM neuralcanvas_meta.schema_migrations ORDER BY version")
    versions = [r["version"] for r in rows]
    if not versions or versions[-1] < SCHEMA_MIN:
        raise SchemaMismatch(f"database schema {versions[-1] if versions else 'none'} is older than {SCHEMA_MIN}; "
                             "apply the expand migrations before deploying this code")
    newer_contract = [r["version"] for r in rows if r["kind"] == "contract" and r["version"] > SCHEMA_MAX_CONTRACT]
    if newer_contract:
        raise SchemaMismatch(f"contract migration {newer_contract[0]} is newer than this code supports")


class ByteCounter:
    """Pure ASGI middleware counting response bytes (an estimate of Render's outbound meter)."""

    def __init__(self, app) -> None:
        self.app = app
        self.total = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def counting_send(message):
            if message["type"] == "http.response.start":
                self.total += HEADER_ESTIMATE
            elif message["type"] == "http.response.body":
                self.total += len(message.get("body", b""))
            await send(message)

        return await self.app(scope, receive, counting_send)

    def take(self) -> int:
        total, self.total = self.total, 0
        return total


def create_cloud_app(
    settings: CloudSettings | None = None,
    *,
    db: Database | None = None,
    store: ObjectStore | None = None,
    background: bool = True,
) -> FastAPI:
    settings = require_valid(settings or get_cloud_settings())
    instance_id = f"{socket.gethostname()[:40]}-{uuid.uuid4().hex[:8]}".replace(".", "-")
    counter_holder: dict[str, ByteCounter] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(level=settings.log_level.upper())
        app.state.db.open()
        await asyncio.to_thread(check_schema, app.state.db)
        await asyncio.to_thread(app.state.db.call, "register_instance", instance_id, CODE_VERSION)
        app.state.gate.reset()
        task = asyncio.create_task(maintenance_loop(app)) if background else None
        logger.info("NeuralCanvas cloud API %s started", CODE_VERSION)
        try:
            yield
        finally:
            if task:
                task.cancel()
            app.state.db.close()

    async def maintenance_loop(app: FastAPI) -> None:
        reconciler = Reconciler(app.state.db, app.state.store, lease_grace_seconds=LEASE_RECONNECT_GRACE_SECONDS)
        while True:
            await asyncio.sleep(settings.reconcile_interval_seconds)
            try:
                report = await asyncio.to_thread(reconciler.run_once)
                if report.requeued:
                    app.state.queue.invalidate()  # lost workers' jobs are back in the queue
                app.state.gate.janitor()
                counter = counter_holder.get("counter")
                api_bytes = counter.take() if counter else 0
                neon = app.state.db.take_call_count() * Database.NEON_BYTES_PER_CALL
                await asyncio.to_thread(app.state.db.call, "add_api_bytes", api_bytes, neon)
                await asyncio.to_thread(app.state.db.call, "register_instance", instance_id, CODE_VERSION)
            except Exception:
                logger.exception("maintenance pass failed")

    app = FastAPI(title="NeuralCanvas cloud API", version=CODE_VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.db = db or Database(settings.database_url.get_secret_value(), max_size=settings.db_pool_max)
    app.state.store = store or B2ObjectStore(settings)
    app.state.queue = QueueCache()
    app.state.gate = TransferGate(
        root=settings.transfer_tmp_dir, max_concurrent=settings.max_concurrent_transfers,
        disk_budget=settings.temp_disk_budget_bytes, disk_reserve=settings.temp_disk_reserve_bytes,
    )
    allowed_origin = settings.transfer_allowed_origin.strip()

    @app.middleware("http")
    async def headers(request: Request, call_next):
        path = request.url.path
        is_transfer = path == "/api/transfer/upload"
        if is_transfer and request.method == "OPTIONS":
            if request.headers.get("origin") != allowed_origin:
                return Response(status_code=403)
            return Response(status_code=204, headers={
                "Access-Control-Allow-Origin": allowed_origin,
                "Access-Control-Allow-Methods": "POST",
                "Access-Control-Allow-Headers": "authorization, content-type",
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            })
        if request.method == "POST" and path != "/api/transfer/upload":
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > 1024 * 1024:
                return JSONResponse({"detail": "Request body too large."}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        if is_transfer and request.headers.get("origin") == allowed_origin:
            response.headers["Access-Control-Allow-Origin"] = allowed_origin
            response.headers["Vary"] = "Origin"
        return response

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/version")
    async def version() -> dict:
        return {"version": CODE_VERSION, "app": "NeuralCanvas cloud"}

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    app.include_router(transfer)
    app.include_router(worker)
    app.include_router(owner)
    wrapped = ByteCounter(app)
    counter_holder["counter"] = wrapped
    app.state.byte_counter = wrapped
    return app


def _build() -> object:
    try:
        return create_cloud_app().state.byte_counter
    except CloudConfigError as exc:
        raise SystemExit(str(exc)) from exc


def __getattr__(name: str):
    # ``app`` is built lazily (uvicorn's getattr), so importing this module never needs secrets.
    if name == "app":
        return _build()
    raise AttributeError(name)

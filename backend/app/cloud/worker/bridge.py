"""In-process bridge to the unchanged local API, rooted at the cloud worker directory.

The worker sets ``JOBS_ROOT`` to the isolated cloud root *before* importing the local app, so
every local component (repository, PipelineManager, engines, export service) works inside
``cloud-worker/jobs`` exactly as it does in local mode. Calls go through the local HTTP API in
process (httpx ASGI transport), so the pipeline and its responses are the local ones.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

ABSOLUTE_PATH_KEYS = ("path",)


def configure_environment(root: Path) -> None:
    os.environ["JOBS_ROOT"] = str(root)
    from app.core.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    if settings.jobs_path != root.resolve():
        raise RuntimeError("JOBS_ROOT override did not take effect; refusing to run")


def strip_paths(value: Any) -> Any:
    """Drop absolute filesystem paths from views before they leave the workstation."""
    if isinstance(value, dict):
        return {k: (None if isinstance(v, str) and v.startswith("/") else strip_paths(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [strip_paths(v) for v in value]
    return value


class LocalBridge:
    def __init__(self, root: Path) -> None:
        configure_environment(root)
        from app.main import create_app  # imported only after JOBS_ROOT points at the cloud root

        self.root = root
        self._app = create_app()
        self._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self._app),
                                         base_url="http://local-pipeline", timeout=None)

    async def close(self) -> None:
        await self._client.aclose()

    async def _json(self, method: str, path: str, **kwargs) -> Any:
        response = await self._client.request(method, path, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(f"local {method} {path} failed: {response.status_code} {response.text[:300]}")
        return response.json() if response.content else None

    def create_job_folder(self, job_id: str, name: str) -> Path:
        """Same steps as the local JobManagerImpl.create_job, with the cloud job id."""
        from app.jobs.repository import JobRepository
        from app.models.job import Job
        from app.pipeline.pipeline_manager import PipelineManager

        repository = JobRepository()
        repository.create_folder_structure(job_id)
        repository.save(Job(id=job_id, name=name, engine="Instant-NGP", status="waiting", progress=0))
        PipelineManager().initialize(job_id)
        return self.root / job_id

    async def ingest(self, job_id: str, files: list[Path]) -> dict:
        """Upload the verified originals through the local upload route (validation, previews)."""
        result: dict = {}
        for start in range(0, len(files), 20):
            batch = files[start : start + 20]
            handles = [path.open("rb") for path in batch]
            try:
                multipart = [("files", (path.name, handle, "image/jpeg")) for path, handle in zip(batch, handles)]
                result = await self._json("POST", f"/api/jobs/{job_id}/upload", files=multipart)
            finally:
                for handle in handles:
                    handle.close()
        return result

    async def run_pipeline(self, job_id: str) -> dict:
        return await self._json("POST", f"/api/jobs/{job_id}/pipeline/start")

    async def cancel(self, job_id: str) -> None:
        response = await self._client.post(f"/api/jobs/{job_id}/pipeline/cancel")
        if response.status_code not in (200, 409):
            raise RuntimeError(f"local cancel failed: {response.status_code}")

    async def job_view(self, job_id: str) -> dict:
        return strip_paths(await self._json("GET", f"/api/jobs/{job_id}"))

    async def pipeline_view(self, job_id: str) -> dict:
        return strip_paths(await self._json("GET", f"/api/jobs/{job_id}/pipeline"))

    async def exports_view(self, job_id: str) -> dict:
        manifest = await self._json("GET", f"/api/jobs/{job_id}/exports")
        for variant in (manifest.get("variants") or {}).values():
            for entry in (variant.get("formats") or {}).values():
                entry["path"] = None
        return strip_paths(manifest)

    async def logs(self, job_id: str, after: int) -> dict:
        return await self._json("GET", f"/api/jobs/{job_id}/logs", params={"after": after, "limit": 500})

    async def system_view(self) -> dict:
        view = {
            "engines": await self._json("GET", "/api/system/engines"),
            "config": await self._json("GET", "/api/system/config"),
        }
        try:  # GPU, driver, CUDA and memory as the local API reports them (no paths)
            view["hardware"] = strip_paths(await self._json("GET", "/api/hardware"))
        except RuntimeError:
            view["hardware"] = None
        return view

    async def download_export(self, job_id: str, variant: str, fmt: str, destination: Path) -> None:
        async with self._client.stream("GET", f"/api/jobs/{job_id}/exports/{variant}/{fmt}") as response:
            if response.status_code != 200:
                raise RuntimeError(f"local export {variant}/{fmt} unavailable: {response.status_code}")
            with destination.open("wb") as handle:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    handle.write(chunk)

    async def delete_job_folder(self, job_id: str) -> None:
        """Safe deletion through the existing helper (validated id, no symlinks, root-checked)."""
        from app.services.job_deletion import JobDeletionService

        await JobDeletionService().delete(job_id)

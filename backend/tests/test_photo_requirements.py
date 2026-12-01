"""Local mode: the six-photo minimum, and no cap on the number of photos per job."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import Settings, get_settings
from app.jobs.job_logs import JobLogStore
from app.jobs.pipeline_repository import PipelineRepository
from app.jobs.repository import JobRepository
from app.models.job import Job
from app.pipeline.constants import PIPELINE_STAGE_DEFINITIONS
from app.pipeline.photo_requirements import TooFewPhotosError, too_few_photos_message
from app.pipeline.pipeline_manager import PipelineManager
from app.pipeline.pipeline_state import PipelineState
from app.pipeline.stage import PipelineStage, StageContext, StageResult
from app.pipeline.stage_registry import StageRegistry

JOB_ID = "job_000401"


class _Stage(PipelineStage):
    def __init__(self, stage_id: int, state: PipelineState) -> None:
        self._stage_id = stage_id
        self._state = state
        self.runs = 0

    @property
    def stage_id(self) -> int:
        return self._stage_id

    def name(self) -> str:
        return PIPELINE_STAGE_DEFINITIONS[self._stage_id - 1][1]

    def status(self, job: Job) -> str:
        return self._state.stage_status(job.id, self._stage_id)

    async def run(self, job: Job, ctx: StageContext) -> StageResult:
        self.runs += 1
        return StageResult(success=True, message="ok")

    async def rollback(self, job: Job, ctx: StageContext) -> StageResult:
        return StageResult(success=True, message="ok")


def _manager(tmp_path: Path, image_count: int):
    settings = Settings(JOBS_ROOT=str(tmp_path / "jobs"))
    repository = JobRepository(settings=settings)
    state = PipelineState(PipelineRepository(settings))
    stages = [_Stage(i, state) for i, _ in PIPELINE_STAGE_DEFINITIONS]
    manager = PipelineManager(registry=StageRegistry(stages=stages), state=state,
                              repository=repository, log_store=JobLogStore(repository.jobs_root))
    repository.create_folder_structure(JOB_ID)
    repository.save(Job(id=JOB_ID, name=JOB_ID, engine="Instant-NGP", image_count=image_count))
    manager.initialize(JOB_ID)
    state.mark_upload_complete(JOB_ID)
    return manager, state, stages


def test_fewer_than_six_photos_cannot_start(tmp_path):
    manager, _state, stages = _manager(tmp_path, image_count=5)
    with pytest.raises(TooFewPhotosError) as exc:
        asyncio.run(manager.run_pipeline(JOB_ID))
    assert "5 photos; at least 6 are needed" in str(exc.value)
    assert "different directions" in str(exc.value)
    with pytest.raises(TooFewPhotosError):
        asyncio.run(manager.run_stage(JOB_ID, 2))
    assert all(stage.runs == 0 for stage in stages)  # nothing ran


def test_six_photos_start_the_pipeline(tmp_path):
    manager, _state, stages = _manager(tmp_path, image_count=6)
    result = asyncio.run(manager.run_pipeline(JOB_ID))
    assert result.stopped_reason == "completed"
    assert [s.runs for s in stages[1:]] == [1, 1, 1, 1, 1, 1]


def test_existing_job_past_camera_estimation_keeps_working(tmp_path):
    """The gate applies only until camera estimation has completed (older jobs had fewer)."""
    manager, state, stages = _manager(tmp_path, image_count=3)
    for stage_id in (2, 3):
        state.mark_stage_completed(JOB_ID, stage_id)
    result = asyncio.run(manager.run_pipeline(JOB_ID))
    assert result.stopped_reason == "completed"
    assert stages[1].runs == 0 and stages[2].runs == 0  # completed stages are not repeated
    assert stages[3].runs == 1


def test_minimum_is_configurable(tmp_path, monkeypatch):
    monkeypatch.setenv("MIN_RECONSTRUCTION_PHOTOS", "3")
    get_settings.cache_clear()
    try:
        manager, _state, _stages = _manager(tmp_path, image_count=3)
        assert asyncio.run(manager.run_pipeline(JOB_ID)).stopped_reason == "completed"
    finally:
        monkeypatch.delenv("MIN_RECONSTRUCTION_PHOTOS")
        get_settings.cache_clear()


def test_message_wording():
    assert too_few_photos_message(1, 6).startswith("This job has 1 photo; at least 6 are needed.")


# ----------------------------------------------------------------------------- through the API
def _png(seed: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (seed % 256, (seed * 7) % 256, (seed * 13) % 256)).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def local_api(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBS_ROOT", str(tmp_path / "jobs"))
    get_settings.cache_clear()
    from app.main import create_app

    with TestClient(create_app()) as client:
        yield client
    monkeypatch.delenv("JOBS_ROOT")
    get_settings.cache_clear()


def _upload(client, job_id: str, start: int, count: int):
    files = [("files", (f"img_{i:04d}.png", _png(i), "image/png")) for i in range(start, start + count)]
    return client.post(f"/api/jobs/{job_id}/upload", files=files)


def test_more_than_100_photos_per_job_in_batches(local_api):
    job_id = local_api.post("/api/jobs", json={"name": "Many", "engine": "Instant-NGP"}).json()["id"]
    for start in (0, 60, 120):
        response = _upload(local_api, job_id, start, 60)
        assert response.status_code == 200, response.text
    job = local_api.get(f"/api/jobs/{job_id}").json()
    assert job["image_count"] == 180


def test_one_request_is_still_size_limited(local_api):
    job_id = local_api.post("/api/jobs", json={"name": "Big", "engine": "Instant-NGP"}).json()["id"]
    response = _upload(local_api, job_id, 0, 101)
    assert response.status_code == 400
    assert "smaller batches" in response.json()["detail"]
    assert "no limit on the number of photos per job" in response.json()["detail"]


def test_api_refuses_to_start_with_five_photos(local_api):
    job_id = local_api.post("/api/jobs", json={"name": "Few", "engine": "Instant-NGP"}).json()["id"]
    assert _upload(local_api, job_id, 0, 5).status_code == 200
    response = local_api.post(f"/api/jobs/{job_id}/pipeline/start")
    assert response.status_code == 409
    assert "at least 6 are needed" in response.json()["detail"]
    assert local_api.post(f"/api/jobs/{job_id}/pipeline/stages/3/run").status_code == 409
    assert local_api.post(f"/api/jobs/{job_id}/background-removal").status_code == 409
    assert local_api.post(f"/api/jobs/{job_id}/pipeline/resume").status_code == 409


def test_system_config_reports_the_photo_rules(local_api):
    photos = local_api.get("/api/system/config").json()["photos"]
    assert photos == {"min_per_job": 6, "max_files_per_request": 100}

"""Central orchestrator for reconstruction pipeline execution."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, ClassVar

from app.core.logging import get_logger
from app.core.text import infer_log_level
from app.jobs.job_logs import MAX_PAGE_SIZE, JobLogStore, get_job_log_store
from app.jobs.lifecycle import derive_lifecycle
from app.jobs.repository import JobRepository
from app.models.job import Job, utc_now_iso
from app.pipeline.constants import BACKGROUND_REMOVAL_STAGE_ID
from app.pipeline.photo_requirements import CAMERA_ESTIMATION_STAGE_ID, check_photo_count
from app.pipeline.pipeline_state import PipelineState
from app.pipeline.runnable import stage_is_runnable
from app.pipeline.stage import PipelineStage, StageResult
from app.pipeline.stage_registry import StageRegistry

logger = get_logger(__name__)


class PipelineControlError(Exception):
    """Raised when pipeline execution is interrupted by pause or cancel."""


class PipelineNotFoundError(Exception):
    """Raised when a job does not exist."""


class PipelineBusyError(Exception):
    """Raised when a job pipeline is already running."""


class PipelineNotRunningError(Exception):
    """Raised when pause or cancel is requested but no run is in progress."""


@dataclass
class _JobRunControl:
    paused: bool = False
    cancelled: bool = False


@dataclass
class _StageContext:
    manager: "PipelineManager"
    job_id: str
    stage_id: int

    def log(self, message: str, level: str = "info") -> None:
        self.manager.log(self.job_id, message, level=level, stage_id=self.stage_id)

    def update_progress(self, progress: int) -> None:
        self.manager._state.mark_stage_running(self.job_id, self.stage_id, progress=progress)

    def check_control(self) -> None:
        self.manager._check_control(self.job_id)


@dataclass
class PipelineRunResult:
    """Summary returned after pipeline execution."""

    job_id: str
    stages_run: list[int] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    stopped_reason: str = "completed"
    last_result: StageResult | None = None


class PipelineManager:
    """Owns pipeline execution, logging, and persistence."""

    # Shared across instances: the API builds a new manager per request, so a pause or cancel
    # request must reach the control flags of the instance that is executing the run.
    _locks: ClassVar[dict[str, asyncio.Lock]] = {}
    _controls: ClassVar[dict[str, _JobRunControl]] = {}

    def __init__(
        self,
        registry: StageRegistry | None = None,
        state: PipelineState | None = None,
        repository: JobRepository | None = None,
        log_store: JobLogStore | None = None,
    ) -> None:
        self._registry = registry or StageRegistry()
        self._state = state or PipelineState()
        self._repository = repository or JobRepository()
        self._log_store = log_store or get_job_log_store(self._repository.jobs_root)
        self._run_start_seq: dict[str, int] = {}

    def initialize(self, job_id: str) -> dict[str, Any]:
        """Create the initial ``pipeline.json`` for a new job."""
        document = {
            "execution": {
                "status": "idle",
                "current_stage_id": None,
                "paused_at": None,
                "cancelled_at": None,
                "last_error": None,
            },
            "stages": self._registry.create_initial_stages(),
        }
        return self._state.save(job_id, document)

    def log(
        self,
        job_id: str,
        message: str,
        *,
        level: str = "info",
        stage_id: int | None = None,
    ) -> None:
        """Record a pipeline log line in the job log store and the application logger."""
        if level == "info":
            # Subprocess output arrives as plain info; honour its own severity markers.
            level = infer_log_level(message)
        entry = self._log_store.append(job_id, message, level=level, stage_id=stage_id)
        log_fn = {"warn": logger.warning, "error": logger.error}.get(entry.level, logger.info)
        log_fn("[%s] %s", job_id, entry.message)

    def get_logs(self, job_id: str) -> list[str]:
        """Return buffered log lines recorded since the current run started."""
        after = self._run_start_seq.get(job_id, self._log_store.last_seq(job_id))
        lines: list[str] = []
        while True:
            page = self._log_store.read(job_id, after=after, limit=MAX_PAGE_SIZE)
            lines.extend(f"[{job_id}] {entry.message}" for entry in page.entries)
            if not page.has_more:
                return lines
            after = page.next_after

    def _mark_run_start(self, job_id: str) -> None:
        """Scope ``get_logs`` to the run that starts now; persisted history is kept."""
        self._run_start_seq[job_id] = self._log_store.last_seq(job_id)

    def get_pipeline_document(self, job_id: str) -> dict[str, Any]:
        return self._state.load(job_id)

    def reconcile_with_job(
        self,
        job_id: str,
        *,
        image_count: int,
        uploaded_at: str | None,
        masked_image_count: int,
        has_transforms: bool = False,
        camera_estimated_at: str | None = None,
        has_snapshot: bool = False,
        reconstruction_completed_at: str | None = None,
    ) -> dict[str, Any]:
        return self._state.reconcile_with_job(
            job_id,
            image_count=image_count,
            uploaded_at=uploaded_at,
            masked_image_count=masked_image_count,
            has_transforms=has_transforms,
            camera_estimated_at=camera_estimated_at,
            has_snapshot=has_snapshot,
            reconstruction_completed_at=reconstruction_completed_at,
        )

    async def on_upload_complete(self, job_id: str, *, completed_at: str | None = None) -> None:
        """Mark the upload stage complete after files are saved."""
        self._state.mark_upload_complete(job_id, completed_at=completed_at)
        self.log(job_id, "Upload saved and stage marked complete.")

    def check_photos(self, job_id: str, stage_id: int | None = None) -> None:
        """Raise TooFewPhotosError if a run (or ``stage_id``) needs more photos than the job has.

        Only stages that use the photo set are gated, and only until camera estimation has
        completed, so later stages of existing jobs can always run again.
        """
        job = self._require_job(job_id)
        if stage_id is not None and stage_id < BACKGROUND_REMOVAL_STAGE_ID:
            return
        check_photo_count(job.image_count, self._is_stage_complete(job_id, CAMERA_ESTIMATION_STAGE_ID))

    async def run_next_stage(self, job_id: str) -> PipelineRunResult:
        """Execute the next incomplete stage for a job."""
        job = self._require_job(job_id)
        self.check_photos(job_id)
        self._mark_run_start(job_id)
        next_stage = self._next_runnable_stage(job_id)
        if next_stage is None:
            return PipelineRunResult(
                job_id=job_id,
                logs=self.get_logs(job_id),
                stopped_reason="no_pending_stage",
            )
        return await self._run_single_stage(job, next_stage)

    async def run_stage(self, job_id: str, stage_id: int) -> PipelineRunResult:
        """Execute a specific stage by identifier."""
        job = self._require_job(job_id)
        stage = self._registry.get(stage_id)
        if stage is None:
            raise ValueError(f"Unknown stage id: {stage_id}")
        self.check_photos(job_id, stage_id)

        self._mark_run_start(job_id)
        document = self._state.load(job_id)
        runnable, reason = stage_is_runnable(document, stage_id)
        if not runnable:
            result = PipelineRunResult(job_id=job_id, stopped_reason="stage_not_runnable")
            self.log(job_id, reason, level="error")
            result.logs = self.get_logs(job_id)
            result.last_result = StageResult(success=False, message=reason)
            return result

        return await self._run_single_stage(job, stage)

    async def run_pipeline(self, job_id: str) -> PipelineRunResult:
        """Run implemented stages sequentially until completion or a blocker."""
        job = self._require_job(job_id)
        self.check_photos(job_id)
        result = PipelineRunResult(job_id=job_id)

        async with self._acquire_job_lock(job_id):
            self._ensure_recovered(job_id)
            self._set_running(job_id)
            self._mark_run_start(job_id)
            self.log(job_id, "Pipeline started.")

            try:
                for stage in self._registry.all():
                    if not stage.is_implemented:
                        placeholder = await self._execute_stage(job, stage)
                        result.last_result = placeholder
                        result.stopped_reason = "not_implemented"
                        break

                    if self._is_stage_complete(job_id, stage.stage_id):
                        continue

                    document = self._state.load(job_id)
                    runnable, reason = stage_is_runnable(document, stage.stage_id)
                    if not runnable:
                        self.log(job_id, reason, level="error")
                        result.stopped_reason = "stage_not_runnable"
                        result.last_result = StageResult(success=False, message=reason)
                        break

                    stage_result = await self._execute_stage(job, stage)
                    result.stages_run.append(stage.stage_id)
                    result.last_result = stage_result

                    if not stage_result.success:
                        result.stopped_reason = "stage_failed"
                        break
                else:
                    result.stopped_reason = "completed"
            except PipelineControlError as exc:
                result.stopped_reason = str(exc)
            finally:
                self._finish_execution(job_id)
                result.logs = self.get_logs(job_id)

        return result

    def pause(self, job_id: str) -> dict[str, Any]:
        """Pause an in-flight pipeline; the current stage stops and returns to waiting."""
        if not self.is_running(job_id):
            raise PipelineNotRunningError(f"No run is in progress for {job_id}.")
        control = self._controls.setdefault(job_id, _JobRunControl())
        control.paused = True
        document = self._state.set_execution(
            job_id,
            status="paused",
            paused_at=utc_now_iso(),
        )
        self.log(job_id, "Pipeline paused.")
        return document

    def resume(self, job_id: str) -> dict[str, Any]:
        """Resume a paused pipeline."""
        control = self._controls.setdefault(job_id, _JobRunControl())
        control.paused = False
        document = self._state.set_execution(job_id, status="running", paused_at=None)
        self.log(job_id, "Pipeline resumed.")
        return document

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Cancel an in-flight pipeline; the current stage stops and returns to waiting."""
        if not self.is_running(job_id):
            raise PipelineNotRunningError(f"No run is in progress for {job_id}.")
        control = self._controls.setdefault(job_id, _JobRunControl())
        control.cancelled = True
        control.paused = False
        document = self._state.set_execution(
            job_id,
            status="cancelled",
            clear_current_stage=True,
            cancelled_at=utc_now_iso(),
        )
        self.log(job_id, "Pipeline cancelled.")
        return document

    async def reset_from_stage(self, job_id: str, stage_id: int) -> dict[str, Any]:
        """Reset ``stage_id`` and all dependent stages to ``waiting`` without running them."""
        self._require_job(job_id)
        if stage_id < BACKGROUND_REMOVAL_STAGE_ID or self._registry.get(stage_id) is None:
            raise ValueError(
                f"Cannot reset from stage {stage_id}; "
                f"choose a stage id from {BACKGROUND_REMOVAL_STAGE_ID} onwards."
            )

        async with self._acquire_job_lock(job_id):
            self._ensure_recovered(job_id)
            document = self._state.reset_stages_from(job_id, stage_id)
            self._sync_job_lifecycle(job_id)
            self.log(job_id, f"Pipeline reset: stage {stage_id} and later stages set to waiting.")
            return document

    def recover(self, job_id: str) -> dict[str, Any]:
        """Recover pipeline state after a process restart."""
        self._controls.pop(job_id, None)
        document = self._state.recover_after_restart(job_id)
        self.log(job_id, "Pipeline state recovered after restart.")
        return document

    def _require_job(self, job_id: str) -> Job:
        job = self._repository.get(job_id)
        if job is None:
            raise PipelineNotFoundError(f"Job not found: {job_id}")
        return job

    @classmethod
    def job_lock(cls, job_id: str) -> asyncio.Lock:
        """The per-job lock held while a run, reset or deletion is in progress."""
        if job_id not in cls._locks:
            cls._locks[job_id] = asyncio.Lock()
        return cls._locks[job_id]

    def _job_lock(self, job_id: str) -> asyncio.Lock:
        return self.job_lock(job_id)

    @classmethod
    def forget(cls, job_id: str) -> None:
        """Drop per-job state for a deleted job (only when nothing holds its lock)."""
        lock = cls._locks.get(job_id)
        if lock is not None and not lock.locked():
            cls._locks.pop(job_id, None)
        cls._controls.pop(job_id, None)

    def _acquire_job_lock(self, job_id: str) -> asyncio.Lock:
        """Return the job lock for ``async with``, rejecting concurrent runs and resets."""
        lock = self._job_lock(job_id)
        if lock.locked():
            raise PipelineBusyError(f"Pipeline for {job_id} is already running.")
        return lock

    def _ensure_recovered(self, job_id: str) -> None:
        status = self._state.execution_status(job_id)
        if status in {"running", "paused"}:
            self.recover(job_id)

    def _set_running(self, job_id: str) -> None:
        self._controls[job_id] = _JobRunControl()
        self._state.set_execution(job_id, status="running", clear_last_error=True)
        self._sync_job_lifecycle(job_id, run_started=True)

    def _finish_execution(self, job_id: str) -> None:
        control = self._controls.get(job_id)
        if control and control.cancelled:
            status = "cancelled"
        elif control and control.paused:
            status = "paused"
        else:
            status = "idle"
        self._state.set_execution(job_id, status=status, clear_current_stage=True)
        self._controls.pop(job_id, None)
        self._sync_job_lifecycle(job_id)

    def _sync_job_lifecycle(self, job_id: str, *, run_started: bool = False) -> None:
        """Persist the job-level status/progress derived from ``pipeline.json``.

        ``pipeline.json`` stays authoritative; this keeps ``metadata.json`` consistent for
        readers of the job record and makes the final status survive restarts.
        """
        job = self._repository.get(job_id)
        if job is None:
            return
        lifecycle = derive_lifecycle(self._state.load(job_id))
        fields: dict[str, Any] = {
            "status": lifecycle.status,
            "progress": lifecycle.progress,
            "completed_at": lifecycle.completed_at,
        }
        if run_started and job.started_at is None:
            fields["started_at"] = utc_now_iso()
        self._repository.update(job_id, **fields)

    @classmethod
    def is_running(cls, job_id: str) -> bool:
        """Return whether this process is executing a pipeline run for ``job_id``."""
        lock = cls._locks.get(job_id)
        return lock is not None and lock.locked()

    def _check_control(self, job_id: str) -> None:
        control = self._controls.get(job_id)
        if control is None:
            return
        if control.cancelled:
            raise PipelineControlError("cancelled")
        if control.paused:
            raise PipelineControlError("paused")

    def _is_stage_complete(self, job_id: str, stage_id: int) -> bool:
        stage = self._state.get_stage(job_id, stage_id)
        return stage is not None and stage.get("status") == "completed"

    def _next_runnable_stage(self, job_id: str) -> PipelineStage | None:
        for stage in self._registry.all():
            if self._is_stage_complete(job_id, stage.stage_id):
                continue
            return stage
        return None

    async def _run_single_stage(self, job: Job, stage: PipelineStage) -> PipelineRunResult:
        result = PipelineRunResult(job_id=job.id)

        async with self._acquire_job_lock(job.id):
            self._ensure_recovered(job.id)
            self._set_running(job.id)
            self.log(job.id, f"Running stage {stage.stage_id}: {stage.name()}")

            try:
                stage_result = await self._execute_stage(job, stage)
                result.stages_run.append(stage.stage_id)
                result.last_result = stage_result
                result.stopped_reason = "completed" if stage_result.success else "stage_failed"
            except PipelineControlError as exc:
                result.stopped_reason = str(exc)
            finally:
                self._finish_execution(job.id)
                result.logs = self.get_logs(job.id)

        return result

    async def _execute_stage(self, job: Job, stage: PipelineStage) -> StageResult:
        ctx = _StageContext(manager=self, job_id=job.id, stage_id=stage.stage_id)

        if not stage.is_implemented:
            return await stage.run(job, ctx)

        self._state.mark_stage_before(job.id, stage.stage_id)
        self._state.set_execution(job.id, current_stage_id=stage.stage_id)
        self.log(job.id, f"Stage {stage.stage_id} ({stage.name()}) starting.", stage_id=stage.stage_id)

        try:
            stage_result = await stage.run(job, ctx)
        except PipelineControlError as exc:
            # The interrupted stage did not finish: return it to waiting so it can run again.
            self._state.mark_stage_waiting(job.id, stage.stage_id)
            self.log(
                job.id,
                f"Stage {stage.stage_id} ({stage.name()}) stopped: run {exc}.",
                level="warn",
                stage_id=stage.stage_id,
            )
            raise
        except Exception as exc:
            self._state.mark_stage_failed(job.id, stage.stage_id, message=str(exc))
            self.log(
                job.id, f"Stage {stage.stage_id} failed: {exc}", level="error", stage_id=stage.stage_id
            )
            return StageResult(success=False, message=str(exc))

        if stage_result.implemented and stage_result.success:
            self._state.mark_stage_completed(job.id, stage.stage_id)
            self._sync_job_lifecycle(job.id)
            self.log(
                job.id,
                f"Stage {stage.stage_id} ({stage.name()}) completed.",
                level="ok",
                stage_id=stage.stage_id,
            )
        elif stage_result.implemented and not stage_result.success:
            self._state.mark_stage_failed(job.id, stage.stage_id, message=stage_result.message)
            self.log(
                job.id,
                f"Stage {stage.stage_id} failed: {stage_result.message}",
                level="error",
                stage_id=stage.stage_id,
            )

        return stage_result


def get_pipeline_manager() -> PipelineManager:
    """FastAPI dependency that returns a pipeline manager instance."""
    return PipelineManager()

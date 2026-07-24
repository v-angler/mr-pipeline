"""Serial execution helpers for full-pipeline orchestration."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from typing import Any, Callable

from .database import (
    create_pipeline_stage_run,
    finish_pipeline_run,
    finish_pipeline_stage_run,
    load_pipeline_run,
    start_pipeline_run,
)
from .models import (
    PipelineExecutionContext,
    PipelineRun,
    PipelineRunStatus,
    PipelineStage,
    PipelineStageRun,
    PipelineStageStatus,
)

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]


def run_serial_pipeline(
    *,
    pipeline_run_id: int,
    config: dict,
    stages: list[PipelineStage],
    connection_factory: ConnectionFactory,
    should_cancel: Callable[[], bool] | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> PipelineRun:
    """Run configured stages one-by-one and persist every stage outcome."""
    context = PipelineExecutionContext(
        pipeline_run_id=pipeline_run_id,
        config=config,
    )
    with connection_factory() as connection:
        start_pipeline_run(connection, pipeline_run_id)

    for index, stage in enumerate(stages, start=1):
        if should_cancel is not None and should_cancel():
            with connection_factory() as connection:
                finish_pipeline_run(
                    connection,
                    pipeline_run_id,
                    status=PipelineRunStatus.CANCELLED,
                    summary=_summary_from_context(context),
                    failure_message=f"Cancelled before stage: {stage.name}",
                )
                run = load_pipeline_run(connection, pipeline_run_id)
            assert run is not None
            return run
        if progress_callback is not None:
            progress_callback(
                {
                    "stage": stage.name,
                    "stage_index": index,
                    "stage_count": len(stages),
                }
            )
        with connection_factory() as connection:
            stage_run_id = create_pipeline_stage_run(
                connection,
                PipelineStageRun(
                    pipeline_run_id=pipeline_run_id,
                    stage_name=stage.name,
                    stage_order=index,
                    status=PipelineStageStatus.RUNNING,
                    input=stage.input,
                ),
            )
        try:
            output = stage.runner(context) or {}
        except Exception as error:
            failure_message = str(error)
            with connection_factory() as connection:
                finish_pipeline_stage_run(
                    connection,
                    stage_run_id,
                    status=PipelineStageStatus.FAILED,
                    failure_message=failure_message,
                )
                finish_pipeline_run(
                    connection,
                    pipeline_run_id,
                    status=PipelineRunStatus.FAILED,
                    summary=_summary_from_context(context),
                    failure_message=f"{stage.name}: {failure_message}",
                )
                run = load_pipeline_run(connection, pipeline_run_id)
            assert run is not None
            return run

        context.values[stage.name] = output
        with connection_factory() as connection:
            finish_pipeline_stage_run(
                connection,
                stage_run_id,
                status=PipelineStageStatus.COMPLETED,
                output=output,
            )

    with connection_factory() as connection:
        finish_pipeline_run(
            connection,
            pipeline_run_id,
            status=PipelineRunStatus.COMPLETED,
            summary=_summary_from_context(context),
        )
        run = load_pipeline_run(connection, pipeline_run_id)
    assert run is not None
    return run


def _summary_from_context(context: PipelineExecutionContext) -> dict:
    extraction = context.values.get("extraction", {})
    mr_batch = context.values.get("mr_batch", {})
    evidence_context = context.values.get("evidence_context_batch", {})
    return {
        "literature_records": context.values.get("literature_retrieval", {}).get(
            "record_count", 0
        ),
        "extraction_run_id": extraction.get("run_id"),
        "relations": extraction.get("relation_count", 0),
        "normalizations": context.values.get("normalization", {}).get(
            "normalization_count", 0
        ),
        "mr_ready": context.values.get("mr_ready_filtering", {}).get(
            "ready_count", 0
        ),
        "mr_success": _mr_batch_completed_count(mr_batch),
        "mr_failed": _mr_batch_failed_count(mr_batch),
        "evidence_context_queued": evidence_context.get("queued_count", 0),
        "evidence_context_completed": evidence_context.get("completed_count", 0),
        "evidence_context_failed": evidence_context.get("failed_count", 0),
    }


def _mr_batch_completed_count(mr_batch: dict) -> int:
    if "workflow_completed_count" in mr_batch:
        return int(mr_batch.get("workflow_completed_count") or 0)
    return sum(
        1
        for item in mr_batch.get("items", [])
        if item.get("workflow_status") == "completed"
    )


def _mr_batch_failed_count(mr_batch: dict) -> int:
    if "workflow_failed_count" in mr_batch:
        return int(mr_batch.get("workflow_failed_count") or 0)
    return sum(
        1
        for item in mr_batch.get("items", [])
        if item.get("status") == "failed" or item.get("workflow_status") == "failed"
    )

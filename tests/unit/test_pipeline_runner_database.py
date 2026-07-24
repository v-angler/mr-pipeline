from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from pipeline_runner import (
    PipelineStage,
    PipelineStageRun,
    PipelineStageStatus,
    create_pipeline_run,
    create_pipeline_stage_run,
    finish_pipeline_stage_run,
    initialize_pipeline_schema,
    list_pipeline_stage_runs,
    load_pipeline_run,
    run_serial_pipeline,
)


def test_pipeline_database_records_run_and_stage_history(tmp_path):
    database_path = tmp_path / "pipeline.db"
    connection = sqlite3.connect(database_path)
    initialize_pipeline_schema(connection)

    run_id = create_pipeline_run(
        connection,
        config={"literature": {"query": "phosphorus BMD"}},
    )
    stage_id = create_pipeline_stage_run(
        connection,
        PipelineStageRun(
            pipeline_run_id=run_id,
            stage_name="literature_retrieval",
            stage_order=1,
            status=PipelineStageStatus.RUNNING,
            input={"query": "phosphorus BMD"},
        ),
    )
    finish_pipeline_stage_run(
        connection,
        stage_id,
        status=PipelineStageStatus.COMPLETED,
        output={"record_count": 3},
    )

    run = load_pipeline_run(connection, run_id)
    stages = list_pipeline_stage_runs(connection, pipeline_run_id=run_id)
    connection.close()

    assert run is not None
    assert run.config["literature"]["query"] == "phosphorus BMD"
    assert len(stages) == 1
    assert stages[0].stage_name == "literature_retrieval"
    assert stages[0].output == {"record_count": 3}


def test_serial_pipeline_records_successful_stages(tmp_path):
    database_path = tmp_path / "pipeline.db"
    connection = sqlite3.connect(database_path)
    initialize_pipeline_schema(connection)
    run_id = create_pipeline_run(connection, config={"pipeline": "test"})
    connection.close()

    @contextmanager
    def connection_factory():
        connection = sqlite3.connect(database_path)
        try:
            yield connection
        finally:
            connection.close()

    stages = [
        PipelineStage(
            name="literature_retrieval",
            input={"query": "A"},
            runner=lambda context: {"record_count": 2},
        ),
        PipelineStage(
            name="extraction",
            input={},
            runner=lambda context: {
                "run_id": 9,
                "relation_count": context.values["literature_retrieval"][
                    "record_count"
                ],
            },
        ),
    ]

    run = run_serial_pipeline(
        pipeline_run_id=run_id,
        config={"pipeline": "test"},
        stages=stages,
        connection_factory=connection_factory,
    )

    connection = sqlite3.connect(database_path)
    persisted_stages = list_pipeline_stage_runs(connection, pipeline_run_id=run_id)
    connection.close()

    assert run.status.value == "completed"
    assert run.summary["literature_records"] == 2
    assert run.summary["relations"] == 2
    assert [stage.status.value for stage in persisted_stages] == [
        "completed",
        "completed",
    ]


def test_serial_pipeline_marks_failed_stage_and_stops(tmp_path):
    database_path = tmp_path / "pipeline.db"
    connection = sqlite3.connect(database_path)
    initialize_pipeline_schema(connection)
    run_id = create_pipeline_run(connection, config={"pipeline": "test"})
    connection.close()

    @contextmanager
    def connection_factory():
        connection = sqlite3.connect(database_path)
        try:
            yield connection
        finally:
            connection.close()

    def fail_stage(context):
        raise RuntimeError("provider unavailable")

    stages = [
        PipelineStage(
            name="literature_retrieval",
            input={},
            runner=lambda context: {"record_count": 1},
        ),
        PipelineStage(name="mr_batch", input={}, runner=fail_stage),
        PipelineStage(
            name="evidence_context_batch",
            input={},
            runner=lambda context: {"completed_count": 1},
        ),
    ]

    run = run_serial_pipeline(
        pipeline_run_id=run_id,
        config={"pipeline": "test"},
        stages=stages,
        connection_factory=connection_factory,
    )

    connection = sqlite3.connect(database_path)
    persisted_stages = list_pipeline_stage_runs(connection, pipeline_run_id=run_id)
    connection.close()

    assert run.status.value == "failed"
    assert run.failure_message == "mr_batch: provider unavailable"
    assert [stage.stage_name for stage in persisted_stages] == [
        "literature_retrieval",
        "mr_batch",
    ]
    assert persisted_stages[-1].status.value == "failed"


def test_serial_pipeline_stops_between_stages_when_cancelled(tmp_path):
    database_path = tmp_path / "pipeline.db"
    connection = sqlite3.connect(database_path)
    initialize_pipeline_schema(connection)
    run_id = create_pipeline_run(connection, config={"pipeline": "test"})
    connection.close()

    @contextmanager
    def connection_factory():
        connection = sqlite3.connect(database_path)
        try:
            yield connection
        finally:
            connection.close()

    cancellation_checks = iter([False, True])
    progress = []
    stages = [
        PipelineStage(
            name="literature_retrieval",
            input={},
            runner=lambda context: {"record_count": 1},
        ),
        PipelineStage(
            name="extraction",
            input={},
            runner=lambda context: {"relation_count": 1},
        ),
    ]

    run = run_serial_pipeline(
        pipeline_run_id=run_id,
        config={"pipeline": "test"},
        stages=stages,
        connection_factory=connection_factory,
        should_cancel=lambda: next(cancellation_checks),
        progress_callback=progress.append,
    )

    connection = sqlite3.connect(database_path)
    persisted_stages = list_pipeline_stage_runs(connection, pipeline_run_id=run_id)
    connection.close()

    assert run.status.value == "cancelled"
    assert run.failure_message == "Cancelled before stage: extraction"
    assert [stage.stage_name for stage in persisted_stages] == [
        "literature_retrieval"
    ]
    assert progress == [
        {
            "stage": "literature_retrieval",
            "stage_index": 1,
            "stage_count": 2,
        }
    ]

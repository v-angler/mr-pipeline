"""SQLite persistence for full-pipeline orchestration runs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .models import PipelineRun, PipelineRunStatus, PipelineStageRun, PipelineStageStatus


def initialize_pipeline_schema(connection: sqlite3.Connection) -> None:
    """Create full-pipeline orchestration tables and indexes."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT NOT NULL,
            config_json TEXT NOT NULL,
            summary_json TEXT NOT NULL DEFAULT '{}',
            failure_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        );

        CREATE TABLE IF NOT EXISTS pipeline_stage_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pipeline_run_id INTEGER NOT NULL,
            stage_name TEXT NOT NULL,
            stage_order INTEGER NOT NULL,
            status TEXT NOT NULL,
            input_json TEXT NOT NULL,
            output_json TEXT NOT NULL DEFAULT '{}',
            failure_message TEXT,
            started_at TEXT,
            finished_at TEXT,
            FOREIGN KEY (pipeline_run_id) REFERENCES pipeline_runs(id) ON DELETE CASCADE,
            UNIQUE (pipeline_run_id, stage_order)
        );

        CREATE INDEX IF NOT EXISTS idx_pipeline_runs_status
        ON pipeline_runs(status);

        CREATE INDEX IF NOT EXISTS idx_pipeline_runs_created_at
        ON pipeline_runs(created_at);

        CREATE INDEX IF NOT EXISTS idx_pipeline_stage_runs_pipeline_run_id
        ON pipeline_stage_runs(pipeline_run_id);

        CREATE INDEX IF NOT EXISTS idx_pipeline_stage_runs_stage_name
        ON pipeline_stage_runs(stage_name);

        CREATE INDEX IF NOT EXISTS idx_pipeline_stage_runs_status
        ON pipeline_stage_runs(status);
        """
    )
    connection.commit()


def create_pipeline_run(
    connection: sqlite3.Connection,
    *,
    config: dict[str, Any] | None = None,
    status: PipelineRunStatus | str = PipelineRunStatus.CREATED,
) -> int:
    """Create a full-pipeline run row."""
    cursor = connection.execute(
        """
        INSERT INTO pipeline_runs (
            status, config_json, summary_json, created_at
        ) VALUES (?, ?, ?, ?)
        """,
        (
            _status_value(status),
            _json_dumps(config or {}),
            "{}",
            _utc_now(),
        ),
    )
    connection.commit()
    return int(cursor.lastrowid)


def load_pipeline_run(
    connection: sqlite3.Connection,
    pipeline_run_id: int,
) -> PipelineRun | None:
    """Load one full-pipeline run."""
    row = connection.execute(
        """
        SELECT
            id, status, config_json, summary_json, failure_message,
            created_at, started_at, finished_at
        FROM pipeline_runs
        WHERE id = ?
        """,
        (pipeline_run_id,),
    ).fetchone()
    if row is None:
        return None
    return PipelineRun(
        id=int(row[0]),
        status=PipelineRunStatus(row[1]),
        config=_json_loads(row[2], {}),
        summary=_json_loads(row[3], {}),
        failure_message=row[4],
        created_at=row[5],
        started_at=row[6],
        finished_at=row[7],
    )


def list_pipeline_runs(
    connection: sqlite3.Connection,
    *,
    limit: int = 50,
) -> list[PipelineRun]:
    """List recent full-pipeline runs."""
    rows = connection.execute(
        """
        SELECT
            id, status, config_json, summary_json, failure_message,
            created_at, started_at, finished_at
        FROM pipeline_runs
        ORDER BY id DESC
        LIMIT ?
        """,
        (max(1, int(limit)),),
    ).fetchall()
    runs: list[PipelineRun] = []
    for row in rows:
        runs.append(
            PipelineRun(
                id=int(row[0]),
                status=PipelineRunStatus(row[1]),
                config=_json_loads(row[2], {}),
                summary=_json_loads(row[3], {}),
                failure_message=row[4],
                created_at=row[5],
                started_at=row[6],
                finished_at=row[7],
            )
        )
    return runs


def start_pipeline_run(connection: sqlite3.Connection, pipeline_run_id: int) -> None:
    """Mark a full-pipeline run as running."""
    connection.execute(
        """
        UPDATE pipeline_runs
        SET status = ?,
            started_at = COALESCE(started_at, ?)
        WHERE id = ?
        """,
        (PipelineRunStatus.RUNNING.value, _utc_now(), pipeline_run_id),
    )
    connection.commit()


def finish_pipeline_run(
    connection: sqlite3.Connection,
    pipeline_run_id: int,
    *,
    status: PipelineRunStatus | str,
    summary: dict[str, Any] | None = None,
    failure_message: str | None = None,
) -> None:
    """Mark a full-pipeline run as terminal."""
    connection.execute(
        """
        UPDATE pipeline_runs
        SET status = ?,
            summary_json = ?,
            failure_message = ?,
            finished_at = ?
        WHERE id = ?
        """,
        (
            _status_value(status),
            _json_dumps(summary or {}),
            failure_message,
            _utc_now(),
            pipeline_run_id,
        ),
    )
    connection.commit()


def create_pipeline_stage_run(
    connection: sqlite3.Connection,
    stage: PipelineStageRun,
) -> int:
    """Create a stage run row and mark it running."""
    cursor = connection.execute(
        """
        INSERT INTO pipeline_stage_runs (
            pipeline_run_id, stage_name, stage_order, status, input_json,
            output_json, started_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            stage.pipeline_run_id,
            stage.stage_name,
            stage.stage_order,
            stage.status.value,
            _json_dumps(stage.input),
            _json_dumps(stage.output),
            _utc_now(),
        ),
    )
    connection.commit()
    stage.id = int(cursor.lastrowid)
    return stage.id


def finish_pipeline_stage_run(
    connection: sqlite3.Connection,
    stage_run_id: int,
    *,
    status: PipelineStageStatus | str,
    output: dict[str, Any] | None = None,
    failure_message: str | None = None,
) -> None:
    """Mark a stage run as terminal."""
    connection.execute(
        """
        UPDATE pipeline_stage_runs
        SET status = ?,
            output_json = ?,
            failure_message = ?,
            finished_at = ?
        WHERE id = ?
        """,
        (
            _status_value(status),
            _json_dumps(output or {}),
            failure_message,
            _utc_now(),
            stage_run_id,
        ),
    )
    connection.commit()


def list_pipeline_stage_runs(
    connection: sqlite3.Connection,
    *,
    pipeline_run_id: int,
) -> list[PipelineStageRun]:
    """List stage runs for one full-pipeline run."""
    rows = connection.execute(
        """
        SELECT
            id, pipeline_run_id, stage_name, stage_order, status,
            input_json, output_json, failure_message, started_at, finished_at
        FROM pipeline_stage_runs
        WHERE pipeline_run_id = ?
        ORDER BY stage_order
        """,
        (pipeline_run_id,),
    ).fetchall()
    stages: list[PipelineStageRun] = []
    for row in rows:
        stages.append(
            PipelineStageRun(
                id=int(row[0]),
                pipeline_run_id=int(row[1]),
                stage_name=row[2],
                stage_order=int(row[3]),
                status=PipelineStageStatus(row[4]),
                input=_json_loads(row[5], {}),
                output=_json_loads(row[6], {}),
                failure_message=row[7],
                started_at=row[8],
                finished_at=row[9],
            )
        )
    return stages


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _json_loads(value: str | None, default: dict[str, Any]) -> dict[str, Any]:
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return default
    return parsed if isinstance(parsed, dict) else default


def _status_value(status: PipelineRunStatus | PipelineStageStatus | str) -> str:
    if isinstance(status, (PipelineRunStatus, PipelineStageStatus)):
        return status.value
    return status

"""Persisted single-workstation job queue and coordinator."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]
JobHandler = Callable[[dict[str, Any], "JobContext"], Any]


class JobCancelled(RuntimeError):
    """Raised at a cooperative checkpoint after cancellation was requested."""


@dataclass(frozen=True)
class JobContext:
    """Progress and cancellation controls exposed to one running handler."""

    job_id: int
    connection_factory: ConnectionFactory

    def update_progress(self, **progress: Any) -> None:
        with self.connection_factory() as connection:
            update_job_progress(connection, self.job_id, progress)

    def is_cancelled(self) -> bool:
        with self.connection_factory() as connection:
            return job_cancellation_requested(connection, self.job_id)

    def checkpoint(self) -> None:
        if self.is_cancelled():
            raise JobCancelled(f"Job {self.job_id} was cancelled.")


def initialize_job_schema(connection: sqlite3.Connection) -> None:
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS workflow_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_type TEXT NOT NULL,
            status TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            progress_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 2,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            failure_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_workflow_jobs_status
        ON workflow_jobs(status, id);
        """)
    connection.commit()


def enqueue_job(
    connection: sqlite3.Connection,
    *,
    job_type: str,
    payload: dict[str, Any],
    max_attempts: int = 2,
) -> int:
    initialize_job_schema(connection)
    cursor = connection.execute(
        """
        INSERT INTO workflow_jobs (
            job_type, status, payload_json, max_attempts, created_at
        ) VALUES (?, 'queued', ?, ?, ?)
        """,
        (
            job_type,
            json.dumps(payload, sort_keys=True),
            max(1, int(max_attempts)),
            _now(),
        ),
    )
    connection.commit()
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


def claim_next_job(connection: sqlite3.Connection) -> dict[str, Any] | None:
    initialize_job_schema(connection)
    connection.execute("BEGIN IMMEDIATE")
    row = connection.execute("""
        SELECT id, job_type, payload_json, attempts, max_attempts
        FROM workflow_jobs
        WHERE status = 'queued' AND cancel_requested = 0
        ORDER BY id LIMIT 1
        """).fetchone()
    if row is None:
        connection.commit()
        return None
    connection.execute(
        """
        UPDATE workflow_jobs
        SET status = 'running', attempts = attempts + 1,
            started_at = ?, finished_at = NULL, failure_message = NULL
        WHERE id = ? AND status = 'queued'
        """,
        (_now(), row[0]),
    )
    connection.commit()
    return {
        "id": int(row[0]),
        "job_type": row[1],
        "payload": json.loads(row[2]),
        "attempts": int(row[3]) + 1,
        "max_attempts": int(row[4]),
    }


def finish_job(
    connection: sqlite3.Connection,
    job_id: int,
    *,
    status: str,
    result: Any = None,
    failure_message: str | None = None,
) -> None:
    initialize_job_schema(connection)
    connection.execute(
        """
        UPDATE workflow_jobs
        SET status = ?, result_json = ?, failure_message = ?, finished_at = ?
        WHERE id = ?
        """,
        (
            status,
            (
                json.dumps(result, sort_keys=True, default=str)
                if result is not None
                else None
            ),
            failure_message,
            _now(),
            job_id,
        ),
    )
    connection.commit()


def update_job_progress(
    connection: sqlite3.Connection,
    job_id: int,
    progress: dict[str, Any],
) -> None:
    """Merge observable progress fields for one running job."""
    initialize_job_schema(connection)
    row = connection.execute(
        "SELECT progress_json FROM workflow_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    current = json.loads(row[0]) if row and row[0] else {}
    current.update(progress)
    connection.execute(
        "UPDATE workflow_jobs SET progress_json = ? WHERE id = ?",
        (json.dumps(current, sort_keys=True, default=str), job_id),
    )
    connection.commit()


def recover_interrupted_jobs(connection: sqlite3.Connection) -> int:
    """Requeue restart-interrupted work unless its attempt budget is exhausted."""
    initialize_job_schema(connection)
    connection.execute(
        """
        UPDATE workflow_jobs SET status = 'interrupted', finished_at = ?
        WHERE status = 'running'
        """,
        (_now(),),
    )
    cursor = connection.execute("""
        UPDATE workflow_jobs
        SET status = 'queued', started_at = NULL, finished_at = NULL
        WHERE status = 'interrupted' AND attempts < max_attempts
          AND cancel_requested = 0
        """)
    connection.execute("""
        UPDATE workflow_jobs
        SET status = 'failed',
            failure_message = 'Interrupted and retry budget exhausted.'
        WHERE status = 'interrupted'
        """)
    connection.commit()
    return int(cursor.rowcount)


def request_job_cancellation(connection: sqlite3.Connection, job_id: int) -> bool:
    initialize_job_schema(connection)
    cursor = connection.execute(
        """
        UPDATE workflow_jobs
        SET cancel_requested = 1,
            status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE status END,
            finished_at = CASE WHEN status = 'queued' THEN ? ELSE finished_at END
        WHERE id = ? AND status IN ('queued', 'running')
        """,
        (_now(), job_id),
    )
    connection.commit()
    return bool(cursor.rowcount)


def job_cancellation_requested(
    connection: sqlite3.Connection,
    job_id: int,
) -> bool:
    row = connection.execute(
        "SELECT cancel_requested FROM workflow_jobs WHERE id = ?",
        (job_id,),
    ).fetchone()
    return bool(row and row[0])


def list_jobs(
    connection: sqlite3.Connection,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    initialize_job_schema(connection)
    rows = connection.execute(
        """
        SELECT id, job_type, status, payload_json, progress_json, result_json,
               attempts, max_attempts, cancel_requested, failure_message,
               created_at, started_at, finished_at
        FROM workflow_jobs ORDER BY id DESC LIMIT ?
        """,
        (max(1, int(limit)),),
    ).fetchall()
    return [
        {
            "id": int(row[0]),
            "job_type": row[1],
            "status": row[2],
            "payload": json.loads(row[3]),
            "progress": json.loads(row[4]),
            "result": json.loads(row[5]) if row[5] else None,
            "attempts": int(row[6]),
            "max_attempts": int(row[7]),
            "cancel_requested": bool(row[8]),
            "failure_message": row[9],
            "created_at": row[10],
            "started_at": row[11],
            "finished_at": row[12],
        }
        for row in rows
    ]


class LocalJobCoordinator:
    """One persistent local worker that dispatches registered job types."""

    def __init__(
        self,
        *,
        connection_factory: ConnectionFactory,
        handlers: dict[str, JobHandler],
        poll_interval_seconds: float = 0.5,
    ) -> None:
        self._connection_factory = connection_factory
        self._handlers = handlers
        self._poll_interval_seconds = max(0.05, float(poll_interval_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._connection_factory() as connection:
            recover_interrupted_jobs(connection)
        self._thread = threading.Thread(
            target=self._run,
            name="mr-pipeline-job-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._connection_factory() as connection:
                job = claim_next_job(connection)
            if job is None:
                self._stop.wait(self._poll_interval_seconds)
                continue
            handler = self._handlers.get(job["job_type"])
            if handler is None:
                self._finish(
                    job["id"],
                    status="failed",
                    failure_message=f"Unknown job type: {job['job_type']}",
                )
                continue
            context = JobContext(
                job_id=job["id"],
                connection_factory=self._connection_factory,
            )
            try:
                context.checkpoint()
                context.update_progress(stage="running")
                result = handler(job["payload"], context)
            except JobCancelled as error:
                self._finish(
                    job["id"],
                    status="cancelled",
                    failure_message=str(error),
                )
            except Exception as error:
                if job["attempts"] < job["max_attempts"]:
                    self._finish(
                        job["id"],
                        status="queued",
                        failure_message=str(error),
                    )
                else:
                    self._finish(
                        job["id"],
                        status="failed",
                        failure_message=str(error),
                    )
            else:
                cancelled = context.is_cancelled()
                context.update_progress(
                    stage="cancelled" if cancelled else "completed"
                )
                self._finish(
                    job["id"],
                    status="cancelled" if cancelled else "completed",
                    result=result,
                )

    def _finish(self, job_id: int, **kwargs: Any) -> None:
        with self._connection_factory() as connection:
            finish_job(connection, job_id, **kwargs)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

"""Persisted background-job service operations."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from typing import Any, Callable

from pipeline_runner import (
    JobContext,
    LocalJobCoordinator,
    enqueue_job,
    initialize_job_schema,
    list_jobs,
    request_job_cancellation,
)

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]
JobHandler = Callable[[dict[str, Any], JobContext], Any]


def enqueue(
    connection_factory: ConnectionFactory,
    *,
    job_type: str,
    payload: dict[str, Any],
    max_attempts: int,
) -> int:
    """Persist one local job."""
    with connection_factory() as connection:
        initialize_job_schema(connection)
        return enqueue_job(
            connection,
            job_type=job_type,
            payload=payload,
            max_attempts=max_attempts,
        )


def build_coordinator(
    connection_factory: ConnectionFactory,
    *,
    handlers: dict[str, JobHandler],
    poll_interval_seconds: float,
) -> LocalJobCoordinator:
    """Build the local coordinator around domain-specific handlers."""
    return LocalJobCoordinator(
        connection_factory=connection_factory,
        handlers=handlers,
        poll_interval_seconds=poll_interval_seconds,
    )


def page_data(connection_factory: ConnectionFactory) -> dict[str, Any]:
    """Return recent persisted jobs for the progress page."""
    with connection_factory() as connection:
        return {"jobs": list_jobs(connection, limit=100)}


def cancel(connection_factory: ConnectionFactory, job_id: int) -> bool:
    """Request cooperative cancellation of a queued or running job."""
    with connection_factory() as connection:
        return request_job_cancellation(connection, job_id)

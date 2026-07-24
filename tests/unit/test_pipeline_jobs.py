from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import pytest

from pipeline_runner.jobs import (
    JobCancelled,
    JobContext,
    claim_next_job,
    enqueue_job,
    initialize_job_schema,
    list_jobs,
    recover_interrupted_jobs,
    request_job_cancellation,
)


def test_job_queue_claim_and_cancel():
    connection = sqlite3.connect(":memory:")
    initialize_job_schema(connection)
    first_id = enqueue_job(
        connection,
        job_type="first",
        payload={"value": 1},
    )
    second_id = enqueue_job(
        connection,
        job_type="second",
        payload={"value": 2},
    )

    assert request_job_cancellation(connection, second_id) is True
    claimed = claim_next_job(connection)

    assert claimed["id"] == first_id
    assert claimed["payload"] == {"value": 1}
    jobs = {job["id"]: job for job in list_jobs(connection)}
    assert jobs[first_id]["status"] == "running"
    assert jobs[second_id]["status"] == "cancelled"


def test_recover_interrupted_jobs_respects_attempt_budget():
    connection = sqlite3.connect(":memory:")
    initialize_job_schema(connection)
    retry_id = enqueue_job(
        connection,
        job_type="retry",
        payload={},
        max_attempts=2,
    )
    exhausted_id = enqueue_job(
        connection,
        job_type="exhausted",
        payload={},
        max_attempts=1,
    )
    connection.execute("UPDATE workflow_jobs SET status = 'running', attempts = 1")
    connection.commit()

    recovered = recover_interrupted_jobs(connection)

    assert recovered == 1
    jobs = {job["id"]: job for job in list_jobs(connection)}
    assert jobs[retry_id]["status"] == "queued"
    assert jobs[exhausted_id]["status"] == "failed"


def test_job_context_persists_progress_and_honors_cancellation(tmp_path):
    database_path = tmp_path / "jobs.db"
    connection = sqlite3.connect(database_path)
    job_id = enqueue_job(connection, job_type="batch", payload={})
    connection.close()

    @contextmanager
    def connection_factory():
        connection = sqlite3.connect(database_path)
        try:
            yield connection
        finally:
            connection.close()

    context = JobContext(job_id=job_id, connection_factory=connection_factory)
    context.update_progress(stage="mr_batch", completed=2, total=5)

    connection = sqlite3.connect(database_path)
    job = list_jobs(connection)[0]
    assert job["progress"] == {
        "completed": 2,
        "stage": "mr_batch",
        "total": 5,
    }
    assert request_job_cancellation(connection, job_id) is True
    connection.close()

    assert context.is_cancelled() is True
    with pytest.raises(JobCancelled, match="was cancelled"):
        context.checkpoint()

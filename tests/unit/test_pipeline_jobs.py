from __future__ import annotations

import sqlite3

from pipeline_runner.jobs import (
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

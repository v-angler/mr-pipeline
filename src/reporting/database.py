"""SQLite persistence for immutable report artifacts."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any


def initialize_reporting_schema(connection: sqlite3.Connection) -> None:
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS report_artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            manifest_json TEXT NOT NULL,
            failure_message TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE,
            UNIQUE (mr_run_id, content_hash)
        );
        CREATE INDEX IF NOT EXISTS idx_report_artifacts_mr_run_id
        ON report_artifacts(mr_run_id);
        """)
    connection.commit()


def create_report_artifact(
    connection: sqlite3.Connection,
    *,
    mr_run_id: int,
    content_hash: str,
    relative_path: str,
    manifest: dict[str, Any],
    status: str = "completed",
    failure_message: str | None = None,
) -> int:
    initialize_reporting_schema(connection)
    connection.execute(
        """
        INSERT INTO report_artifacts (
            mr_run_id, content_hash, status, relative_path,
            manifest_json, failure_message, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(mr_run_id, content_hash) DO UPDATE SET
            status = excluded.status,
            relative_path = excluded.relative_path,
            manifest_json = excluded.manifest_json,
            failure_message = excluded.failure_message
        """,
        (
            mr_run_id,
            content_hash,
            status,
            relative_path,
            json.dumps(manifest, sort_keys=True),
            failure_message,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    row = connection.execute(
        """
        SELECT id FROM report_artifacts
        WHERE mr_run_id = ? AND content_hash = ?
        """,
        (mr_run_id, content_hash),
    ).fetchone()
    connection.commit()
    return int(row[0])


def list_report_artifacts(
    connection: sqlite3.Connection,
    mr_run_id: int,
) -> list[dict[str, Any]]:
    initialize_reporting_schema(connection)
    rows = connection.execute(
        """
        SELECT id, mr_run_id, content_hash, status, relative_path,
               manifest_json, failure_message, created_at
        FROM report_artifacts
        WHERE mr_run_id = ?
        ORDER BY id DESC
        """,
        (mr_run_id,),
    ).fetchall()
    return [_artifact(row) for row in rows]


def load_report_artifact(
    connection: sqlite3.Connection,
    artifact_id: int,
) -> dict[str, Any] | None:
    initialize_reporting_schema(connection)
    row = connection.execute(
        """
        SELECT id, mr_run_id, content_hash, status, relative_path,
               manifest_json, failure_message, created_at
        FROM report_artifacts WHERE id = ?
        """,
        (artifact_id,),
    ).fetchone()
    return _artifact(row) if row else None


def _artifact(row: sqlite3.Row | tuple) -> dict[str, Any]:
    return {
        "id": int(row[0]),
        "mr_run_id": int(row[1]),
        "content_hash": row[2],
        "status": row[3],
        "relative_path": row[4],
        "manifest": json.loads(row[5]),
        "failure_message": row[6],
        "created_at": row[7],
    }

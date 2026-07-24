"""Persistence for reproducible AI invocation provenance."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .models import AIRequest, AIResponse


def initialize_ai_schema(connection: sqlite3.Connection) -> None:
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS ai_invocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_type TEXT NOT NULL,
            provider TEXT,
            model TEXT,
            prompt_version TEXT,
            input_sha256 TEXT NOT NULL,
            request_json TEXT NOT NULL,
            response_json TEXT NOT NULL,
            status TEXT NOT NULL,
            duration_ms INTEGER NOT NULL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            scope_type TEXT,
            scope_id TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ai_invocations_task_type
        ON ai_invocations(task_type);
        CREATE INDEX IF NOT EXISTS idx_ai_invocations_input_sha256
        ON ai_invocations(input_sha256);
        """)
    connection.commit()


def record_ai_invocation(
    connection: sqlite3.Connection,
    *,
    request: AIRequest,
    response: AIResponse,
    duration_ms: int,
) -> int:
    """Persist one sanitized request/response pair."""
    initialize_ai_schema(connection)
    request_value = {
        "task_type": request.task_type,
        "messages": [
            {"role": message.role, "content": message.content}
            for message in request.messages
        ],
        "response_schema": request.response_schema,
        "metadata": _redact(request.metadata),
        "prompt_version": request.prompt_version,
    }
    response_value = {
        "content": response.content,
        "parsed_json": response.parsed_json,
        "metadata": _redact(response.metadata),
    }
    canonical = json.dumps(request_value, sort_keys=True, separators=(",", ":"))
    cursor = connection.execute(
        """
        INSERT INTO ai_invocations (
            task_type, provider, model, prompt_version, input_sha256,
            request_json, response_json, status, duration_ms, retry_count,
            scope_type, scope_id, error_message, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            request.task_type,
            response.provider,
            response.model,
            request.prompt_version,
            hashlib.sha256(canonical.encode()).hexdigest(),
            canonical,
            json.dumps(response_value, sort_keys=True),
            response.status,
            max(0, int(duration_ms)),
            int((response.metadata or {}).get("retry_count", 0) or 0),
            request.metadata.get("scope_type"),
            (
                str(request.metadata["scope_id"])
                if request.metadata.get("scope_id") is not None
                else None
            ),
            response.error_message,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    connection.commit()
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                "[REDACTED]"
                if any(
                    token in key.lower() for token in ("key", "token", "authorization")
                )
                else _redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value

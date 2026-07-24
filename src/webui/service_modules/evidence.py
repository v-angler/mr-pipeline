"""Post-MR evidence-context service operations."""

from __future__ import annotations

import copy
import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from ai import create_ai_client, load_ai_config
from exposure_outcome.database import initialize_extraction_schema
from mr_analysis import initialize_mr_schema
from mr_evidence_context import (
    EvidenceContextCheckStatus,
    MREvidenceContextCheck,
    create_evidence_context_check,
    initialize_evidence_context_schema,
    load_evidence_context_check,
    run_evidence_context_check,
    run_existing_evidence_context_check,
    update_evidence_context_check,
)
from storage.literature import initialize_literature_schema

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]


def run(
    project_root: Path,
    run_id: int,
    *,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
) -> dict[str, Any]:
    """Run one persisted evidence-context check from an MR run."""
    with connection_factory() as connection:
        _initialize_schemas(connection)
        detail = run_evidence_context_check(
            connection,
            mr_run_id=run_id,
            config=config,
            ai_client=_ai_client(config),
            project_root=project_root,
        )
    return _detail_summary(detail)


def start(
    run_id: int,
    *,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
) -> dict[str, Any]:
    """Create or reuse a running evidence-context check."""
    with connection_factory() as connection:
        _initialize_schemas(connection)
        run_row = connection.execute(
            "SELECT id, status FROM mr_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if run_row is None:
            raise ValueError(f"MR run {run_id} does not exist")
        if run_row["status"] != "completed":
            raise ValueError(
                f"MR run {run_id} must be completed before checking evidence context"
            )
        existing = connection.execute(
            """
            SELECT id, status FROM mr_evidence_context_checks
            WHERE mr_run_id = ? AND status IN (?, ?)
            ORDER BY id DESC LIMIT 1
            """,
            (
                run_id,
                EvidenceContextCheckStatus.CREATED.value,
                EvidenceContextCheckStatus.RUNNING.value,
            ),
        ).fetchone()
        if existing is not None:
            return {
                "check_id": int(existing["id"]),
                "status": existing["status"],
                "started": False,
            }
        check = MREvidenceContextCheck(
            mr_run_id=run_id,
            status=EvidenceContextCheckStatus.RUNNING,
            config=copy.deepcopy(config.get("mr_evidence_context", {})),
        )
        create_evidence_context_check(connection, check)
        return {"check_id": check.id, "status": check.status.value, "started": True}


def complete(
    project_root: Path,
    check_id: int,
    *,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
) -> dict[str, Any]:
    """Complete a previously created evidence-context check."""
    try:
        with connection_factory() as connection:
            _initialize_schemas(connection)
            detail = run_existing_evidence_context_check(
                connection,
                check_id=check_id,
                config=config,
                ai_client=_ai_client(config),
                project_root=project_root,
            )
        return _detail_summary(detail)
    except Exception as error:
        _mark_failed(connection_factory, check_id, str(error))
        return {
            "check_id": check_id,
            "status": "failed",
            "item_count": 0,
            "failure_message": str(error),
        }


def _initialize_schemas(connection: sqlite3.Connection) -> None:
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    initialize_mr_schema(connection)
    initialize_evidence_context_schema(connection)


def _ai_client(config: dict[str, Any]):
    ai_config = load_ai_config(config)
    if not ai_config.enabled or ai_config.api_key is None:
        return None
    return create_ai_client(config)


def _detail_summary(detail: Any) -> dict[str, Any]:
    return {
        "check_id": detail.check.id,
        "status": detail.check.status.value,
        "item_count": len(detail.items),
    }


def _mark_failed(
    connection_factory: ConnectionFactory,
    check_id: int,
    failure_message: str,
) -> None:
    try:
        with connection_factory() as connection:
            initialize_evidence_context_schema(connection)
            check = load_evidence_context_check(connection, check_id)
            if check is None:
                return
            check.status = EvidenceContextCheckStatus.FAILED
            check.failure_message = failure_message
            update_evidence_context_check(connection, check)
    except Exception:
        return

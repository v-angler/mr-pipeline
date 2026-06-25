"""SQLite persistence for post-MR evidence context classification."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from .models import (
    EvidenceComparability,
    EvidenceComparisonStatus,
    EvidenceContextCheckStatus,
    EvidenceRelevance,
    EvidenceType,
    ExposureMatch,
    InterpretationCategory,
    MREvidenceContextCheck,
    MREvidenceContextDetail,
    MREvidenceContextItem,
    OutcomeMatch,
    QuestionRelationship,
    ReportedResult,
    SourceObservationAlignment,
    StudyDirection,
)

_TERMINAL_CHECK_STATUSES = {
    EvidenceContextCheckStatus.COMPLETED,
    EvidenceContextCheckStatus.FAILED,
    EvidenceContextCheckStatus.CANCELLED,
    EvidenceContextCheckStatus.NOT_APPLICABLE_NO_MR_RESULT,
}


def initialize_evidence_context_schema(connection: sqlite3.Connection) -> None:
    """Create evidence-context tables, indexes, and constraints."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS mr_evidence_context_checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_run_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            prior_mr_status TEXT,
            rct_status TEXT,
            source_observation_alignment TEXT,
            interpretation_category TEXT,
            interpretation_summary TEXT,
            synthesis_json TEXT NOT NULL,
            query_json TEXT NOT NULL,
            config_json TEXT NOT NULL,
            failure_message TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            FOREIGN KEY (mr_run_id) REFERENCES mr_runs(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS mr_evidence_context_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            check_id INTEGER NOT NULL,
            literature_id INTEGER NOT NULL,
            evidence_type TEXT NOT NULL,
            study_direction TEXT NOT NULL,
            reported_result TEXT NOT NULL,
            relevance TEXT NOT NULL,
            comparability TEXT NOT NULL,
            reported_exposure TEXT,
            reported_outcome TEXT,
            exposure_match TEXT NOT NULL,
            outcome_match TEXT NOT NULL,
            question_relationship TEXT NOT NULL,
            mechanistic_pathway TEXT,
            rationale TEXT,
            supporting_excerpt TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (check_id) REFERENCES mr_evidence_context_checks(id) ON DELETE CASCADE,
            FOREIGN KEY (literature_id) REFERENCES literature_records(id) ON DELETE CASCADE,
            UNIQUE (check_id, literature_id)
        );

        CREATE INDEX IF NOT EXISTS idx_evidence_context_checks_mr_run_id
        ON mr_evidence_context_checks(mr_run_id);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_checks_status
        ON mr_evidence_context_checks(status);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_checks_prior_mr_status
        ON mr_evidence_context_checks(prior_mr_status);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_checks_rct_status
        ON mr_evidence_context_checks(rct_status);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_checks_source_alignment
        ON mr_evidence_context_checks(source_observation_alignment);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_checks_interpretation
        ON mr_evidence_context_checks(interpretation_category);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_check_id
        ON mr_evidence_context_items(check_id);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_literature_id
        ON mr_evidence_context_items(literature_id);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_evidence_type
        ON mr_evidence_context_items(evidence_type);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_study_direction
        ON mr_evidence_context_items(study_direction);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_reported_result
        ON mr_evidence_context_items(reported_result);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_relevance
        ON mr_evidence_context_items(relevance);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_comparability
        ON mr_evidence_context_items(comparability);
        """
    )
    _ensure_column(
        connection,
        "mr_evidence_context_checks",
        "synthesis_json",
        "TEXT NOT NULL DEFAULT '{}'",
    )
    for column_name, definition in (
        ("reported_exposure", "TEXT"),
        ("reported_outcome", "TEXT"),
        ("exposure_match", "TEXT NOT NULL DEFAULT 'uncertain'"),
        ("outcome_match", "TEXT NOT NULL DEFAULT 'uncertain'"),
        ("question_relationship", "TEXT NOT NULL DEFAULT 'uncertain'"),
        ("mechanistic_pathway", "TEXT"),
    ):
        _ensure_column(
            connection,
            "mr_evidence_context_items",
            column_name,
            definition,
        )
    connection.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_exposure_match
        ON mr_evidence_context_items(exposure_match);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_outcome_match
        ON mr_evidence_context_items(outcome_match);

        CREATE INDEX IF NOT EXISTS idx_evidence_context_items_question_relationship
        ON mr_evidence_context_items(question_relationship);
        """
    )
    connection.commit()


def create_evidence_context_check(
    connection: sqlite3.Connection,
    check: MREvidenceContextCheck,
) -> int:
    """Create one evidence-context check for an MR run."""
    _prepare_check_timestamps(check)
    _validate_check(check)
    cursor = connection.execute(
        """
        INSERT INTO mr_evidence_context_checks (
            mr_run_id, status, prior_mr_status, rct_status,
            source_observation_alignment, interpretation_category,
            interpretation_summary, synthesis_json, query_json, config_json,
            failure_message, started_at, finished_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        _check_values(check),
    )
    connection.commit()
    check.id = int(cursor.lastrowid)
    return check.id


def update_evidence_context_check(
    connection: sqlite3.Connection,
    check: MREvidenceContextCheck,
) -> None:
    """Replace mutable fields for an existing evidence-context check."""
    if check.id is None:
        raise ValueError("Evidence-context check id is required for update")
    _prepare_check_timestamps(check)
    _validate_check(check)
    cursor = connection.execute(
        """
        UPDATE mr_evidence_context_checks
        SET mr_run_id = ?,
            status = ?,
            prior_mr_status = ?,
            rct_status = ?,
            source_observation_alignment = ?,
            interpretation_category = ?,
            interpretation_summary = ?,
            synthesis_json = ?,
            query_json = ?,
            config_json = ?,
            failure_message = ?,
            started_at = ?,
            finished_at = ?
        WHERE id = ?
        """,
        _check_values(check) + (check.id,),
    )
    if cursor.rowcount == 0:
        connection.rollback()
        raise LookupError(f"Evidence-context check {check.id} does not exist")
    connection.commit()


def load_evidence_context_check(
    connection: sqlite3.Connection,
    check_id: int,
) -> MREvidenceContextCheck | None:
    """Load one evidence-context check."""
    row = connection.execute(
        f"{_CHECK_SELECT} WHERE id = ?",
        (check_id,),
    ).fetchone()
    return _check_from_row(row) if row is not None else None


def list_evidence_context_checks(
    connection: sqlite3.Connection,
    *,
    mr_run_id: int | None = None,
    status: EvidenceContextCheckStatus | None = None,
) -> list[MREvidenceContextCheck]:
    """List checks, optionally filtered by MR run and execution status."""
    clauses: list[str] = []
    values: list[Any] = []
    if mr_run_id is not None:
        clauses.append("mr_run_id = ?")
        values.append(mr_run_id)
    if status is not None:
        clauses.append("status = ?")
        values.append(status.value)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = connection.execute(
        f"{_CHECK_SELECT}{where} ORDER BY id DESC",
        values,
    ).fetchall()
    return [_check_from_row(row) for row in rows]


def delete_evidence_context_check(
    connection: sqlite3.Connection,
    check_id: int,
) -> bool:
    """Delete a check and its evidence items through the foreign-key cascade."""
    cursor = connection.execute(
        "DELETE FROM mr_evidence_context_checks WHERE id = ?",
        (check_id,),
    )
    connection.commit()
    return cursor.rowcount > 0


def mark_stale_evidence_context_checks_failed(
    connection: sqlite3.Connection,
    *,
    started_before: str,
    failure_message: str = (
        "Evidence-context check was still running after the stale-check cutoff."
    ),
) -> int:
    """Mark old non-terminal evidence-context checks as failed."""
    cursor = connection.execute(
        """
        UPDATE mr_evidence_context_checks
        SET status = ?,
            failure_message = ?,
            finished_at = ?
        WHERE status IN (?, ?)
          AND finished_at IS NULL
          AND started_at < ?
        """,
        (
            EvidenceContextCheckStatus.FAILED.value,
            failure_message,
            _utc_now(),
            EvidenceContextCheckStatus.CREATED.value,
            EvidenceContextCheckStatus.RUNNING.value,
            started_before,
        ),
    )
    connection.commit()
    return int(cursor.rowcount)


def create_evidence_context_item(
    connection: sqlite3.Connection,
    item: MREvidenceContextItem,
) -> int:
    """Add one classified literature record to an evidence-context check."""
    item.created_at = item.created_at or _utc_now()
    cursor = connection.execute(
        """
        INSERT INTO mr_evidence_context_items (
            check_id, literature_id, evidence_type, study_direction,
            reported_result, relevance, comparability, reported_exposure,
            reported_outcome, exposure_match, outcome_match,
            question_relationship, mechanistic_pathway, rationale,
            supporting_excerpt, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        _item_values(item),
    )
    connection.commit()
    item.id = int(cursor.lastrowid)
    return item.id


def update_evidence_context_item(
    connection: sqlite3.Connection,
    item: MREvidenceContextItem,
) -> None:
    """Replace the classification fields for an existing evidence item."""
    if item.id is None:
        raise ValueError("Evidence-context item id is required for update")
    item.created_at = item.created_at or _utc_now()
    cursor = connection.execute(
        """
        UPDATE mr_evidence_context_items
        SET check_id = ?,
            literature_id = ?,
            evidence_type = ?,
            study_direction = ?,
            reported_result = ?,
            relevance = ?,
            comparability = ?,
            reported_exposure = ?,
            reported_outcome = ?,
            exposure_match = ?,
            outcome_match = ?,
            question_relationship = ?,
            mechanistic_pathway = ?,
            rationale = ?,
            supporting_excerpt = ?,
            created_at = ?
        WHERE id = ?
        """,
        _item_values(item) + (item.id,),
    )
    if cursor.rowcount == 0:
        connection.rollback()
        raise LookupError(f"Evidence-context item {item.id} does not exist")
    connection.commit()


def load_evidence_context_item(
    connection: sqlite3.Connection,
    item_id: int,
) -> MREvidenceContextItem | None:
    """Load one classified literature item."""
    row = connection.execute(
        f"{_ITEM_SELECT} WHERE id = ?",
        (item_id,),
    ).fetchone()
    return _item_from_row(row) if row is not None else None


def delete_evidence_context_item(
    connection: sqlite3.Connection,
    item_id: int,
) -> bool:
    """Delete one classified literature item."""
    cursor = connection.execute(
        "DELETE FROM mr_evidence_context_items WHERE id = ?",
        (item_id,),
    )
    connection.commit()
    return cursor.rowcount > 0


def list_evidence_context_items(
    connection: sqlite3.Connection,
    check_id: int,
) -> list[MREvidenceContextItem]:
    """List all classified literature items for one check."""
    rows = connection.execute(
        f"{_ITEM_SELECT} WHERE check_id = ? ORDER BY id",
        (check_id,),
    ).fetchall()
    return [_item_from_row(row) for row in rows]


def load_evidence_context_detail(
    connection: sqlite3.Connection,
    check_id: int,
) -> MREvidenceContextDetail | None:
    """Load one check together with its classified literature items."""
    check = load_evidence_context_check(connection, check_id)
    if check is None:
        return None
    return MREvidenceContextDetail(
        check=check,
        items=list_evidence_context_items(connection, check_id),
    )


_CHECK_SELECT = """
    SELECT
        id, mr_run_id, status, prior_mr_status, rct_status,
        source_observation_alignment, interpretation_category,
        interpretation_summary, synthesis_json, query_json, config_json,
        failure_message, started_at, finished_at
    FROM mr_evidence_context_checks
"""

_ITEM_SELECT = """
    SELECT
        id, check_id, literature_id, evidence_type, study_direction,
        reported_result, relevance, comparability, reported_exposure,
        reported_outcome, exposure_match, outcome_match,
        question_relationship, mechanistic_pathway, rationale,
        supporting_excerpt, created_at
    FROM mr_evidence_context_items
"""


def _check_values(check: MREvidenceContextCheck) -> tuple[Any, ...]:
    return (
        check.mr_run_id,
        check.status.value,
        _optional_enum_value(check.prior_mr_status),
        _optional_enum_value(check.rct_status),
        _optional_enum_value(check.source_observation_alignment),
        _optional_enum_value(check.interpretation_category),
        check.interpretation_summary,
        _json_dumps(check.synthesis),
        _json_dumps(check.queries),
        _json_dumps(check.config),
        check.failure_message,
        check.started_at,
        check.finished_at,
    )


def _item_values(item: MREvidenceContextItem) -> tuple[Any, ...]:
    return (
        item.check_id,
        item.literature_id,
        item.evidence_type.value,
        item.study_direction.value,
        item.reported_result.value,
        item.relevance.value,
        item.comparability.value,
        item.reported_exposure,
        item.reported_outcome,
        item.exposure_match.value,
        item.outcome_match.value,
        item.question_relationship.value,
        item.mechanistic_pathway,
        item.rationale,
        item.supporting_excerpt,
        item.created_at,
    )


def _check_from_row(row: sqlite3.Row | tuple[Any, ...]) -> MREvidenceContextCheck:
    return MREvidenceContextCheck(
        id=int(row[0]),
        mr_run_id=int(row[1]),
        status=EvidenceContextCheckStatus(row[2]),
        prior_mr_status=_optional_enum(EvidenceComparisonStatus, row[3]),
        rct_status=_optional_enum(EvidenceComparisonStatus, row[4]),
        source_observation_alignment=_optional_enum(SourceObservationAlignment, row[5]),
        interpretation_category=_optional_enum(InterpretationCategory, row[6]),
        interpretation_summary=row[7],
        synthesis=json.loads(row[8]),
        queries=json.loads(row[9]),
        config=json.loads(row[10]),
        failure_message=row[11],
        started_at=row[12],
        finished_at=row[13],
    )


def _item_from_row(row: sqlite3.Row | tuple[Any, ...]) -> MREvidenceContextItem:
    return MREvidenceContextItem(
        id=int(row[0]),
        check_id=int(row[1]),
        literature_id=int(row[2]),
        evidence_type=EvidenceType(row[3]),
        study_direction=StudyDirection(row[4]),
        reported_result=ReportedResult(row[5]),
        relevance=EvidenceRelevance(row[6]),
        comparability=EvidenceComparability(row[7]),
        reported_exposure=row[8],
        reported_outcome=row[9],
        exposure_match=ExposureMatch(row[10]),
        outcome_match=OutcomeMatch(row[11]),
        question_relationship=QuestionRelationship(row[12]),
        mechanistic_pathway=row[13],
        rationale=row[14],
        supporting_excerpt=row[15],
        created_at=row[16],
    )


def _prepare_check_timestamps(check: MREvidenceContextCheck) -> None:
    check.started_at = check.started_at or _utc_now()
    if check.status in _TERMINAL_CHECK_STATUSES:
        check.finished_at = check.finished_at or _utc_now()
    else:
        check.finished_at = None


def _validate_check(check: MREvidenceContextCheck) -> None:
    if check.status is EvidenceContextCheckStatus.FAILED and not check.failure_message:
        raise ValueError("Failed evidence-context checks require a failure message")


def _optional_enum_value(value: Enum | None) -> str | None:
    return str(value.value) if value is not None else None


def _optional_enum(enum_type, value):
    return enum_type(value) if value is not None else None


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    columns = {
        str(row[1]) for row in connection.execute(f"PRAGMA table_info({table_name})")
    }
    if column_name not in columns:
        connection.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
        )

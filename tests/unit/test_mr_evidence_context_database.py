from __future__ import annotations

import sqlite3

import pytest

from exposure_outcome.database import initialize_extraction_schema
from lit_mining.models import LiteratureRecord
from mr_analysis import create_mr_run, initialize_mr_schema
from mr_evidence_context import (
    EvidenceComparability,
    EvidenceComparisonStatus,
    EvidenceContextCheckStatus,
    EvidenceRelevance,
    EvidenceType,
    ExposureMatch,
    MREvidenceContextCheck,
    MREvidenceContextItem,
    OutcomeMatch,
    QuestionRelationship,
    ReportedResult,
    StudyDirection,
    create_evidence_context_check,
    create_evidence_context_item,
    delete_evidence_context_check,
    delete_evidence_context_item,
    initialize_evidence_context_schema,
    list_evidence_context_checks,
    load_evidence_context_check,
    load_evidence_context_detail,
    load_evidence_context_item,
    mark_stale_evidence_context_checks_failed,
    update_evidence_context_check,
    update_evidence_context_item,
)
from storage.literature import initialize_literature_schema, upsert_literature_record


def test_schema_has_erd_tables_foreign_keys_indexes_and_unique_constraint():
    connection, _, _ = _database()

    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    check_indexes = {
        row[1]
        for row in connection.execute(
            "PRAGMA index_list(mr_evidence_context_checks)"
        ).fetchall()
    }
    item_indexes = {
        row[1]
        for row in connection.execute(
            "PRAGMA index_list(mr_evidence_context_items)"
        ).fetchall()
    }
    item_foreign_keys = {
        (row[3], row[2], row[6])
        for row in connection.execute(
            "PRAGMA foreign_key_list(mr_evidence_context_items)"
        ).fetchall()
    }

    assert {
        "mr_evidence_context_checks",
        "mr_evidence_context_items",
    } <= tables
    assert "idx_evidence_context_checks_mr_run_id" in check_indexes
    assert "idx_evidence_context_checks_status" in check_indexes
    assert "idx_evidence_context_items_check_id" in item_indexes
    assert "idx_evidence_context_items_literature_id" in item_indexes
    assert "idx_evidence_context_items_question_relationship" in item_indexes
    assert any(row[2] for row in connection.execute(
        "PRAGMA index_list(mr_evidence_context_items)"
    ).fetchall())
    assert ("check_id", "mr_evidence_context_checks", "CASCADE") in item_foreign_keys
    assert ("literature_id", "literature_records", "CASCADE") in item_foreign_keys


def test_one_mr_run_can_have_multiple_checks_and_list_filters_them():
    connection, mr_run_id, _ = _database()
    other_run_id = create_mr_run(connection, status="completed")
    first = MREvidenceContextCheck(mr_run_id=mr_run_id)
    second = MREvidenceContextCheck(
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.COMPLETED,
    )
    other = MREvidenceContextCheck(mr_run_id=other_run_id)

    create_evidence_context_check(connection, first)
    create_evidence_context_check(connection, second)
    create_evidence_context_check(connection, other)

    run_checks = list_evidence_context_checks(connection, mr_run_id=mr_run_id)
    completed = list_evidence_context_checks(
        connection,
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.COMPLETED,
    )
    assert [check.id for check in run_checks] == [second.id, first.id]
    assert [check.id for check in completed] == [second.id]


def test_check_detail_contains_multiple_literature_items_and_updates():
    connection, mr_run_id, literature_ids = _database(literature_count=2)
    check = MREvidenceContextCheck(mr_run_id=mr_run_id)
    create_evidence_context_check(connection, check)
    first_item = MREvidenceContextItem(
        check_id=check.id,
        literature_id=literature_ids[0],
        evidence_type=EvidenceType.PRIOR_MR,
        study_direction=StudyDirection.EXPOSURE_TO_OUTCOME,
        reported_result=ReportedResult.POSITIVE_ASSOCIATION,
        relevance=EvidenceRelevance.RELEVANT,
        comparability=EvidenceComparability.COMPARABLE,
        reported_exposure="Body mass index",
        reported_outcome="Serum urate",
        exposure_match=ExposureMatch.EXACT,
        outcome_match=OutcomeMatch.EQUIVALENT,
        question_relationship=QuestionRelationship.DIRECT,
        rationale="Directly evaluates the same traits.",
    )
    second_item = MREvidenceContextItem(
        check_id=check.id,
        literature_id=literature_ids[1],
        evidence_type=EvidenceType.RANDOMIZED_CONTROLLED_TRIAL,
    )
    create_evidence_context_item(connection, first_item)
    create_evidence_context_item(connection, second_item)

    first_item.reported_result = ReportedResult.MIXED
    first_item.rationale = "Results differ across endpoints."
    update_evidence_context_item(connection, first_item)
    check.status = EvidenceContextCheckStatus.COMPLETED
    check.prior_mr_status = EvidenceComparisonStatus.MIXED
    check.queries = [{"family": "prior_mr", "query": "urate AND MR"}]
    check.synthesis = {"research_progress_summary": "One direct MR was found."}
    update_evidence_context_check(connection, check)

    detail = load_evidence_context_detail(connection, check.id)
    loaded_item = load_evidence_context_item(connection, first_item.id)
    assert detail is not None
    assert detail.check.status is EvidenceContextCheckStatus.COMPLETED
    assert detail.check.prior_mr_status is EvidenceComparisonStatus.MIXED
    assert detail.check.finished_at is not None
    assert detail.check.queries[0]["family"] == "prior_mr"
    assert detail.check.synthesis["research_progress_summary"] == (
        "One direct MR was found."
    )
    assert len(detail.items) == 2
    assert loaded_item is not None
    assert loaded_item.reported_result is ReportedResult.MIXED
    assert loaded_item.reported_exposure == "Body mass index"
    assert loaded_item.question_relationship is QuestionRelationship.DIRECT
    assert loaded_item.rationale == "Results differ across endpoints."
    assert delete_evidence_context_item(connection, second_item.id) is True
    assert delete_evidence_context_item(connection, second_item.id) is False


def test_same_literature_cannot_repeat_within_one_check():
    connection, mr_run_id, literature_ids = _database()
    check = MREvidenceContextCheck(mr_run_id=mr_run_id)
    create_evidence_context_check(connection, check)
    create_evidence_context_item(
        connection,
        MREvidenceContextItem(check_id=check.id, literature_id=literature_ids[0]),
    )

    with pytest.raises(sqlite3.IntegrityError):
        create_evidence_context_item(
            connection,
            MREvidenceContextItem(check_id=check.id, literature_id=literature_ids[0]),
        )


def test_different_checks_can_reference_the_same_literature():
    connection, mr_run_id, literature_ids = _database()
    first = MREvidenceContextCheck(mr_run_id=mr_run_id)
    second = MREvidenceContextCheck(mr_run_id=mr_run_id)
    create_evidence_context_check(connection, first)
    create_evidence_context_check(connection, second)

    first_item_id = create_evidence_context_item(
        connection,
        MREvidenceContextItem(check_id=first.id, literature_id=literature_ids[0]),
    )
    second_item_id = create_evidence_context_item(
        connection,
        MREvidenceContextItem(check_id=second.id, literature_id=literature_ids[0]),
    )

    assert first_item_id != second_item_id


def test_failed_check_requires_message_and_persists_terminal_state():
    connection, mr_run_id, _ = _database()
    invalid = MREvidenceContextCheck(
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.FAILED,
    )
    with pytest.raises(ValueError, match="failure message"):
        create_evidence_context_check(connection, invalid)

    check = MREvidenceContextCheck(mr_run_id=mr_run_id)
    create_evidence_context_check(connection, check)
    check.status = EvidenceContextCheckStatus.FAILED
    check.failure_message = "PubMed request failed"
    update_evidence_context_check(connection, check)

    loaded = load_evidence_context_detail(connection, check.id)
    assert loaded is not None
    assert loaded.check.status is EvidenceContextCheckStatus.FAILED
    assert loaded.check.failure_message == "PubMed request failed"
    assert loaded.check.finished_at is not None


def test_deleting_check_or_mr_run_cascades_to_context_rows():
    connection, mr_run_id, literature_ids = _database()
    first = MREvidenceContextCheck(mr_run_id=mr_run_id)
    create_evidence_context_check(connection, first)
    create_evidence_context_item(
        connection,
        MREvidenceContextItem(check_id=first.id, literature_id=literature_ids[0]),
    )

    assert delete_evidence_context_check(connection, first.id) is True
    assert load_evidence_context_detail(connection, first.id) is None
    assert connection.execute(
        "SELECT COUNT(*) FROM mr_evidence_context_items"
    ).fetchone()[0] == 0
    assert delete_evidence_context_check(connection, first.id) is False

    second = MREvidenceContextCheck(mr_run_id=mr_run_id)
    create_evidence_context_check(connection, second)
    create_evidence_context_item(
        connection,
        MREvidenceContextItem(check_id=second.id, literature_id=literature_ids[0]),
    )
    connection.execute("DELETE FROM mr_runs WHERE id = ?", (mr_run_id,))
    connection.commit()

    assert load_evidence_context_detail(connection, second.id) is None
    assert connection.execute(
        "SELECT COUNT(*) FROM mr_evidence_context_items"
    ).fetchone()[0] == 0


def test_mark_stale_evidence_context_checks_failed_updates_old_running_checks():
    connection, mr_run_id, _ = _database()
    check = MREvidenceContextCheck(
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.RUNNING,
    )
    create_evidence_context_check(connection, check)
    fresh_check = MREvidenceContextCheck(
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.RUNNING,
    )
    create_evidence_context_check(connection, fresh_check)
    connection.execute(
        "UPDATE mr_evidence_context_checks SET started_at = ? WHERE id = ?",
        ("2026-01-01T00:00:00+00:00", check.id),
    )
    connection.commit()

    updated = mark_stale_evidence_context_checks_failed(
        connection,
        started_before="2026-01-02T00:00:00+00:00",
    )

    assert updated == 1
    assert load_evidence_context_check(connection, check.id).status is (
        EvidenceContextCheckStatus.FAILED
    )
    assert load_evidence_context_check(connection, fresh_check.id).status is (
        EvidenceContextCheckStatus.RUNNING
    )


def test_schema_upgrade_adds_fact_extraction_columns_to_existing_tables():
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE mr_evidence_context_checks (
            id INTEGER PRIMARY KEY,
            mr_run_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            prior_mr_status TEXT,
            rct_status TEXT,
            source_observation_alignment TEXT,
            interpretation_category TEXT,
            interpretation_summary TEXT,
            query_json TEXT NOT NULL,
            config_json TEXT NOT NULL,
            failure_message TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE TABLE mr_evidence_context_items (
            id INTEGER PRIMARY KEY,
            check_id INTEGER NOT NULL,
            literature_id INTEGER NOT NULL,
            evidence_type TEXT NOT NULL,
            study_direction TEXT NOT NULL,
            reported_result TEXT NOT NULL,
            relevance TEXT NOT NULL,
            comparability TEXT NOT NULL,
            rationale TEXT,
            supporting_excerpt TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (check_id, literature_id)
        );
        """
    )

    initialize_evidence_context_schema(connection)

    check_columns = {
        row[1] for row in connection.execute(
            "PRAGMA table_info(mr_evidence_context_checks)"
        )
    }
    item_columns = {
        row[1] for row in connection.execute(
            "PRAGMA table_info(mr_evidence_context_items)"
        )
    }
    assert "synthesis_json" in check_columns
    assert {
        "reported_exposure",
        "reported_outcome",
        "exposure_match",
        "outcome_match",
        "question_relationship",
        "mechanistic_pathway",
    } <= item_columns


def _database(
    *,
    literature_count: int = 1,
) -> tuple[sqlite3.Connection, int, list[int]]:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    initialize_mr_schema(connection)
    initialize_evidence_context_schema(connection)
    mr_run_id = create_mr_run(connection, status="completed")
    literature_ids = [
        upsert_literature_record(
            connection,
            LiteratureRecord(
                pmid=str(index),
                pmcid=None,
                doi=None,
                title=f"Evidence article {index}",
                available_text_level="abstract",
                source_database="pubmed",
            ),
        )
        for index in range(1, literature_count + 1)
    ]
    return connection, mr_run_id, literature_ids

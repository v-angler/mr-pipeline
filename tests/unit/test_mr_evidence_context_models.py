from dataclasses import asdict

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
)


def test_evidence_context_check_defaults_are_ready_for_persistence():
    check = MREvidenceContextCheck(mr_run_id=17)

    assert check.status == EvidenceContextCheckStatus.CREATED
    assert check.queries == []
    assert check.config == {}
    assert check.synthesis == {}
    assert check.prior_mr_status is None
    assert check.rct_status is None


def test_evidence_context_item_defaults_preserve_uncertainty():
    item = MREvidenceContextItem(check_id=3, literature_id=29)

    assert item.evidence_type == EvidenceType.UNCERTAIN
    assert item.study_direction == StudyDirection.UNCERTAIN
    assert item.reported_result == ReportedResult.UNCERTAIN
    assert item.relevance == EvidenceRelevance.UNCERTAIN
    assert item.comparability == EvidenceComparability.UNCERTAIN
    assert item.exposure_match == ExposureMatch.UNCERTAIN
    assert item.outcome_match == OutcomeMatch.UNCERTAIN
    assert item.question_relationship == QuestionRelationship.UNCERTAIN


def test_string_enums_serialize_to_stable_database_values():
    check = MREvidenceContextCheck(
        mr_run_id=17,
        prior_mr_status=EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH,
    )

    payload = asdict(check)

    assert payload["status"] == "created"
    assert payload["prior_mr_status"] == "not_found_by_current_search"

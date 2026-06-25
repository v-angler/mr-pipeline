from __future__ import annotations

import sqlite3

import pytest

from ai.models import AIResponse
from exposure_outcome.database import initialize_extraction_schema
from lit_mining.models import LiteratureRecord, LiteratureSection
from mr_analysis import (
    GWASDataset,
    MRGWASDatasetSelection,
    MRResult,
    create_mr_run,
    finish_mr_run,
    initialize_mr_schema,
    store_gwas_dataset_selection,
    store_mr_results,
    upsert_gwas_dataset,
)
from mr_evidence_context import (
    EvidenceComparisonStatus,
    EvidenceContextCheckStatus,
    EvidenceRelevance,
    EvidenceType,
    ExposureMatch,
    InterpretationCategory,
    MREvidenceContextItem,
    MREvidenceContextCheck,
    OutcomeMatch,
    QuestionRelationship,
    SourceObservationAlignment,
    initialize_evidence_context_schema,
    list_evidence_context_checks,
    run_evidence_context_check,
)
from mr_evidence_context import workflow as evidence_workflow
from storage.literature import initialize_literature_schema


def test_single_run_workflow_retrieves_classifies_and_aggregates_evidence():
    connection, mr_run_id = _completed_mr_database(with_result=True)
    retriever = FakeLiteratureRetriever()
    ai_client = FakeQueuedAIClient(
        [
            {
                "queries": [
                    {
                        "family": "prior_mr",
                        "query": '"Body mass index" AND "Serum urate" AND MR',
                    }
                ]
            },
            {
                "evidence_type": "mendelian_randomization",
                "reported_exposure": "Body mass index",
                "reported_outcome": "Serum urate",
                "study_direction": "exposure_to_outcome",
                "reported_result": "positive_association",
                "exposure_match": "exact",
                "outcome_match": "exact",
                "comparability": "comparable",
                "mechanistic_pathway": None,
                "matching_rationale": "Same exposure and outcome.",
                "supporting_excerpt": "Mendelian randomization supports a positive association.",
            },
            {
                "evidence_type": "randomized_controlled_trial",
                "reported_exposure": "Body mass index",
                "reported_outcome": "Serum urate",
                "study_direction": "exposure_to_outcome",
                "reported_result": "null",
                "exposure_match": "equivalent",
                "outcome_match": "equivalent",
                "comparability": "partially_comparable",
                "mechanistic_pathway": None,
                "matching_rationale": "Intervention differs from the genetic proxy.",
                "supporting_excerpt": "The randomized controlled trial found no effect.",
            },
            {
                "interpretation_category": "extends_existing_evidence",
                "research_progress_summary": "Prior MR agrees, while the trial is null.",
                "direct_evidence_summary": "One direct MR and one direct trial were found.",
                "related_evidence_summary": "No mechanistically related evidence was found.",
                "evidence_gaps": "Additional direct trials are needed.",
                "cited_literature_ids": [1, 2, 999],
            },
        ]
    )

    detail = run_evidence_context_check(
        connection,
        mr_run_id=mr_run_id,
        config=_config(),
        ai_client=ai_client,
        literature_retriever=retriever,
    )

    assert detail.check.status is EvidenceContextCheckStatus.COMPLETED
    assert detail.check.prior_mr_status is EvidenceComparisonStatus.CONSISTENT
    assert detail.check.rct_status is EvidenceComparisonStatus.CONFLICTING
    assert (
        detail.check.source_observation_alignment
        is SourceObservationAlignment.UNAVAILABLE
    )
    assert (
        detail.check.interpretation_category
        is InterpretationCategory.EXTENDS_EXISTING_EVIDENCE
    )
    assert len(detail.items) == 2
    assert all(
        item.question_relationship is QuestionRelationship.DIRECT
        for item in detail.items
    )
    assert detail.check.synthesis["cited_literature_ids"] == [1, 2]
    assert detail.check.interpretation_summary == (
        "Prior MR agrees, while the trial is null."
    )
    assert len(detail.check.queries) == 5
    assert connection.execute("SELECT COUNT(*) FROM literature_records").fetchone()[0] == 2
    assert [request.task_type for request in ai_client.requests] == [
        "evidence_query_generation",
        "evidence_article_extraction",
        "evidence_article_extraction",
        "evidence_context_synthesis",
    ]


def test_workflow_without_ai_does_not_claim_prior_evidence_without_direct_match():
    connection, mr_run_id = _completed_mr_database(with_result=True)

    detail = run_evidence_context_check(
        connection,
        mr_run_id=mr_run_id,
        config=_config(),
        literature_retriever=FakeLiteratureRetriever(),
    )

    assert detail.check.status is EvidenceContextCheckStatus.COMPLETED
    assert (
        detail.check.prior_mr_status
        is EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH
    )
    assert detail.check.rct_status is EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH
    assert detail.check.interpretation_category is InterpretationCategory.UNAVAILABLE
    assert len(detail.items) == 2


def test_completed_run_without_results_is_recorded_as_not_applicable():
    connection, mr_run_id = _completed_mr_database(with_result=False)
    retriever = FakeLiteratureRetriever()

    detail = run_evidence_context_check(
        connection,
        mr_run_id=mr_run_id,
        config=_config(),
        literature_retriever=retriever,
    )

    assert (
        detail.check.status
        is EvidenceContextCheckStatus.NOT_APPLICABLE_NO_MR_RESULT
    )
    assert detail.items == []
    assert retriever.queries == []


def test_workflow_persists_failed_check_before_reraising_error():
    connection, mr_run_id = _completed_mr_database(with_result=True)

    def failing_retriever(**kwargs):
        raise RuntimeError("PubMed unavailable")

    with pytest.raises(RuntimeError, match="PubMed unavailable"):
        run_evidence_context_check(
            connection,
            mr_run_id=mr_run_id,
            config=_config(),
            literature_retriever=failing_retriever,
        )

    checks = list_evidence_context_checks(connection, mr_run_id=mr_run_id)
    assert len(checks) == 1
    assert checks[0].status is EvidenceContextCheckStatus.FAILED
    assert checks[0].failure_message == "PubMed unavailable"
    assert checks[0].finished_at is not None


def test_workflow_rejects_non_completed_mr_run_without_creating_check():
    connection, mr_run_id = _completed_mr_database(with_result=True)
    connection.execute("UPDATE mr_runs SET status = 'running' WHERE id = ?", (mr_run_id,))
    connection.commit()

    with pytest.raises(ValueError, match="must be completed"):
        run_evidence_context_check(
            connection,
            mr_run_id=mr_run_id,
            config=_config(),
            literature_retriever=FakeLiteratureRetriever(),
        )

    assert list_evidence_context_checks(connection, mr_run_id=mr_run_id) == []


def test_deterministic_queries_use_source_terms_and_expand_aliases():
    context = evidence_workflow._MRContext(
        run_id=1,
        status="completed",
        relation_id=1,
        exposure="chronic kidney disease",
        outcome="pulmonary hypertension",
        exposure_terms=evidence_workflow._search_terms(
            ["chronic kidney disease", "Renal Insufficiency, Chronic"]
        ),
        outcome_terms=evidence_workflow._search_terms(
            [
                "pulmonary hypertension",
                "Hypertension, Pulmonary Arterial (no controls excluded)",
            ]
        ),
        source_effect_sign="positive",
        source_evidence="CKD is associated with pulmonary hypertension.",
        result_method="IVW",
        estimate=0.2,
        p_value=0.1,
        p_value_threshold=0.05,
    )

    queries = evidence_workflow._build_queries(context)

    assert all('"chronic kidney disease"[Title/Abstract]' in q.query for q in queries)
    assert all('"pulmonary hypertension"[Title/Abstract]' in q.query for q in queries)
    assert all('"PA"[Title/Abstract]' not in q.query for q in queries)
    assert all('"SPL"[Title/Abstract]' not in q.query for q in queries)
    assert all("no controls excluded" not in q.query for q in queries)


def test_same_outcome_mr_cannot_become_direct_prior_mr_even_if_ai_overclaims_match():
    context = _test_context(exposure="Phosphorus", outcome="Bone mineral density")
    article = evidence_workflow._RetrievedArticle(
        _article(
            "38693494",
            "Educational duration and bone mineral density",
            "Educational duration was causally associated with BMD.",
        ),
        {"prior_mr"},
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "evidence_type": "mendelian_randomization",
                "reported_exposure": "Educational duration",
                "reported_outcome": "Bone mineral density",
                "study_direction": "exposure_to_outcome",
                "reported_result": "positive_association",
                "exposure_match": "equivalent",
                "outcome_match": "exact",
                "comparability": "partially_comparable",
                "mechanistic_pathway": None,
                "matching_rationale": "The outcome is the same.",
                "supporting_excerpt": "Educational duration was causally associated with BMD.",
            }
        ]
    )

    item = evidence_workflow._classify_article(
        check_id=1,
        literature_id=1,
        article=article,
        context=context,
        config=_config(),
        ai_client=ai_client,
    )

    assert item.exposure_match is ExposureMatch.DIFFERENT
    assert item.outcome_match is OutcomeMatch.EXACT
    assert item.question_relationship is QuestionRelationship.SAME_OUTCOME_ONLY
    assert item.relevance is EvidenceRelevance.IRRELEVANT
    assert evidence_workflow._aggregate_comparison(
        context,
        [item],
        {EvidenceType.MENDELIAN_RANDOMIZATION},
    ) is EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH


def test_mechanistic_exposure_is_related_context_not_direct_prior_mr():
    context = _test_context(exposure="Phosphorus", outcome="Bone mineral density")
    item = MREvidenceContextItem(
        check_id=1,
        literature_id=2,
        evidence_type=EvidenceType.MENDELIAN_RANDOMIZATION,
        reported_exposure="FGF23",
        reported_outcome="Bone mineral density",
        exposure_match=ExposureMatch.MECHANISTICALLY_RELATED,
        outcome_match=OutcomeMatch.EXACT,
        question_relationship=QuestionRelationship.MECHANISTICALLY_RELATED,
        relevance=EvidenceRelevance.RELEVANT,
    )

    assert evidence_workflow._aggregate_comparison(
        context,
        [item],
        {EvidenceType.MENDELIAN_RANDOMIZATION},
    ) is EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH


def test_mechanistic_pathway_can_upgrade_different_exposure_match():
    context = _test_context(exposure="Phosphorus", outcome="Bone mineral density")
    article = evidence_workflow._RetrievedArticle(
        _article(
            "32984251",
            "FGF23 and bone mineral density",
            "FGF23 regulates phosphorus metabolism and was associated with BMD.",
        ),
        {"prior_mr"},
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "evidence_type": "mendelian_randomization",
                "reported_exposure": "FGF23",
                "reported_outcome": "BMD",
                "study_direction": "exposure_to_outcome",
                "reported_result": "negative_association",
                "exposure_match": "different",
                "outcome_match": "related",
                "comparability": "partially_comparable",
                "mechanistic_pathway": "FGF23 regulates phosphorus metabolism.",
                "matching_rationale": "FGF23 is in the phosphate homeostasis pathway.",
                "supporting_excerpt": "FGF23 regulates phosphorus metabolism",
            }
        ]
    )

    item = evidence_workflow._classify_article(
        check_id=1,
        literature_id=1,
        article=article,
        context=context,
        config=_config(),
        ai_client=ai_client,
    )

    assert item.exposure_match is ExposureMatch.MECHANISTICALLY_RELATED
    assert item.outcome_match is OutcomeMatch.RELATED
    assert item.question_relationship is QuestionRelationship.MECHANISTICALLY_RELATED
    assert item.relevance is EvidenceRelevance.RELEVANT
    assert evidence_workflow._aggregate_comparison(
        context,
        [item],
        {EvidenceType.MENDELIAN_RANDOMIZATION},
    ) is EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH


def test_uncertain_mr_candidate_does_not_upgrade_prior_mr_status():
    context = _test_context(exposure="Phosphorus", outcome="Bone mineral density")
    item = MREvidenceContextItem(
        check_id=1,
        literature_id=3,
        evidence_type=EvidenceType.MENDELIAN_RANDOMIZATION,
        reported_exposure=None,
        reported_outcome=None,
        exposure_match=ExposureMatch.UNCERTAIN,
        outcome_match=OutcomeMatch.UNCERTAIN,
        question_relationship=QuestionRelationship.UNCERTAIN,
        relevance=EvidenceRelevance.UNCERTAIN,
    )

    assert evidence_workflow._aggregate_comparison(
        context,
        [item],
        {EvidenceType.MENDELIAN_RANDOMIZATION},
    ) is EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH


def test_synthesis_excludes_same_outcome_candidates_and_validates_citations():
    context = _test_context(exposure="Phosphorus", outcome="Bone mineral density")
    check = MREvidenceContextCheck(
        mr_run_id=1,
        prior_mr_status=EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH,
        rct_status=EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH,
        source_observation_alignment=SourceObservationAlignment.INCONCLUSIVE,
    )
    related = MREvidenceContextItem(
        check_id=1,
        literature_id=2,
        evidence_type=EvidenceType.MENDELIAN_RANDOMIZATION,
        reported_exposure="FGF23",
        reported_outcome="Bone mineral density",
        question_relationship=QuestionRelationship.MECHANISTICALLY_RELATED,
    )
    excluded = MREvidenceContextItem(
        check_id=1,
        literature_id=3,
        evidence_type=EvidenceType.MENDELIAN_RANDOMIZATION,
        reported_exposure="Educational duration",
        reported_outcome="Bone mineral density",
        question_relationship=QuestionRelationship.SAME_OUTCOME_ONLY,
    )
    ai_client = FakeQueuedAIClient(
        [
            {
                "interpretation_category": "extends_existing_evidence",
                "research_progress_summary": "No direct MR was found.",
                "direct_evidence_summary": "No direct evidence was found.",
                "related_evidence_summary": "FGF23 provides pathway context.",
                "evidence_gaps": "Direct phosphorus MR remains limited.",
                "cited_literature_ids": [2, 3],
            }
        ]
    )

    _, _, synthesis = evidence_workflow._synthesize_context(
        context,
        check,
        [related, excluded],
        _config(),
        ai_client,
    )

    request_text = ai_client.requests[0].messages[-1].content
    assert "FGF23" in request_text
    assert "Educational duration" not in request_text
    assert synthesis["cited_literature_ids"] == [2]
    assert synthesis["excluded_evidence_count"] == 1


def test_non_significant_mr_is_inconclusive_against_source_claim():
    context = evidence_workflow._MRContext(
        **{
            **_test_context(
                exposure="Chronic kidney disease",
                outcome="Pulmonary hypertension",
            ).__dict__,
            "source_effect_sign": "positive",
            "p_value": 0.2,
        }
    )

    assert evidence_workflow._source_alignment(context) is (
        SourceObservationAlignment.INCONCLUSIVE
    )


class FakeLiteratureRetriever:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def __call__(self, **kwargs) -> list[LiteratureRecord]:
        query = kwargs["query"]
        self.queries.append(query)
        if "Mendelian random" in query and query.endswith(")"):
            return [_article(
                "101",
                "Prior Mendelian randomization study",
                "Mendelian randomization supports a positive association.",
            )]
        if "randomized controlled trial" in query:
            return [_article(
                "202",
                "Randomized controlled trial",
                "The randomized controlled trial found no effect.",
            )]
        return []


class FakeQueuedAIClient:
    def __init__(self, payloads: list[dict]) -> None:
        self.payloads = list(payloads)
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return AIResponse(
            task_type=request.task_type,
            content="",
            parsed_json=self.payloads.pop(0),
        )


def _article(pmid: str, title: str, abstract: str) -> LiteratureRecord:
    return LiteratureRecord(
        pmid=pmid,
        pmcid=None,
        doi=None,
        title=title,
        available_text_level="abstract",
        source_database="pubmed",
        sections=[
            LiteratureSection(
                title="Abstract",
                text=abstract,
                order=1,
                section_type="abstract",
            )
        ],
    )


def _test_context(*, exposure: str, outcome: str):
    return evidence_workflow._MRContext(
        run_id=1,
        status="completed",
        relation_id=None,
        exposure=exposure,
        outcome=outcome,
        exposure_terms=[exposure],
        outcome_terms=[outcome, "BMD"],
        source_effect_sign=None,
        source_evidence=None,
        result_method="IVW",
        estimate=-0.2,
        p_value=0.01,
        p_value_threshold=0.05,
    )


def _completed_mr_database(*, with_result: bool) -> tuple[sqlite3.Connection, int]:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    initialize_mr_schema(connection)
    initialize_evidence_context_schema(connection)
    mr_run_id = create_mr_run(
        connection,
        config={
            "input": {
                "source_type": "manual",
                "exposure": {"entity_text": "Body mass index"},
                "outcome": {"entity_text": "Serum urate"},
            }
        },
    )
    for role, dataset_id, trait in (
        ("exposure", "ieu-a-2", "Body mass index"),
        ("outcome", "ieu-b-1", "Serum urate"),
    ):
        stored_dataset_id = upsert_gwas_dataset(
            connection,
            GWASDataset(
                provider="opengwas",
                provider_dataset_id=dataset_id,
                trait_name=trait,
            ),
        )
        store_gwas_dataset_selection(
            connection,
            MRGWASDatasetSelection(
                mr_run_id=mr_run_id,
                gwas_dataset_id=stored_dataset_id,
                role=role,
                match_status="selected",
            ),
        )
    if with_result:
        store_mr_results(
            connection,
            [
                MRResult(
                    mr_run_id=mr_run_id,
                    method_name="IVW",
                    estimate=0.3,
                    standard_error=0.1,
                    p_value=0.01,
                    snp_count=10,
                )
            ],
        )
    finish_mr_run(connection, mr_run_id, status="completed")
    return connection, mr_run_id


def _config() -> dict:
    prompt = {
        "version": "test_v1",
        "system": "Return JSON only.",
        "user_template": "PAYLOAD_JSON:\n{payload_json}",
    }
    return {
        "literature": {"max_records": 20},
        "mr": {"p_value_threshold": 0.05},
        "mr_evidence_context": {
            "max_pubmed_hits_per_query": 20,
            "keep_irrelevant_items": False,
        },
        "ai": {
            "tasks": {
                "evidence_query_generation": {"prompt": prompt},
                "evidence_article_extraction": {"prompt": prompt},
                "evidence_context_synthesis": {"prompt": prompt},
            }
        },
    }

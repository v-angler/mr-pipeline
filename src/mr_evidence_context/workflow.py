"""Single-run post-MR evidence context workflow."""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from ai import AIRequest, build_ai_request
from lit_mining.models import LiteratureRecord
from lit_mining.retrieval import retrieve_literature
from storage.literature import upsert_literature_record

from .database import (
    create_evidence_context_check,
    create_evidence_context_item,
    initialize_evidence_context_schema,
    load_evidence_context_check,
    load_evidence_context_detail,
    update_evidence_context_check,
)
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

LiteratureRetriever = Callable[..., list[LiteratureRecord]]


class EvidenceContextAIClient(Protocol):
    def generate(self, request: AIRequest):
        """Generate one structured evidence-context response."""


@dataclass(frozen=True)
class _MRContext:
    run_id: int
    status: str
    relation_id: int | None
    exposure: str
    outcome: str
    exposure_terms: list[str]
    outcome_terms: list[str]
    source_effect_sign: str | None
    source_evidence: str | None
    result_method: str | None
    estimate: float | None
    p_value: float | None
    p_value_threshold: float


@dataclass(frozen=True)
class _Query:
    family: str
    query: str
    source: str


@dataclass
class _RetrievedArticle:
    record: LiteratureRecord
    query_families: set[str]


def run_evidence_context_check(
    connection: sqlite3.Connection,
    *,
    mr_run_id: int,
    config: dict[str, Any],
    ai_client: EvidenceContextAIClient | None = None,
    literature_retriever: LiteratureRetriever = retrieve_literature,
    project_root: Path | None = None,
) -> MREvidenceContextDetail:
    """Classify literature context for one completed MR run."""
    context = _load_mr_context(connection, mr_run_id, config)
    if context is None:
        raise ValueError(f"MR run {mr_run_id} does not exist")
    if context.status != "completed":
        raise ValueError(
            f"MR run {mr_run_id} must be completed before checking evidence context"
        )

    initialize_evidence_context_schema(connection)
    check = MREvidenceContextCheck(
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.RUNNING,
        config=copy.deepcopy(config.get("mr_evidence_context", {})),
    )
    create_evidence_context_check(connection, check)
    return _execute_evidence_context_check(
        connection,
        check=check,
        context=context,
        config=config,
        ai_client=ai_client,
        literature_retriever=literature_retriever,
        project_root=project_root,
    )


def run_existing_evidence_context_check(
    connection: sqlite3.Connection,
    *,
    check_id: int,
    config: dict[str, Any],
    ai_client: EvidenceContextAIClient | None = None,
    literature_retriever: LiteratureRetriever = retrieve_literature,
    project_root: Path | None = None,
) -> MREvidenceContextDetail:
    """Complete a persisted evidence-context check."""
    initialize_evidence_context_schema(connection)
    check = load_evidence_context_check(connection, check_id)
    if check is None:
        raise ValueError(f"Evidence-context check {check_id} does not exist")

    context = _load_mr_context(connection, check.mr_run_id, config)
    if context is None:
        raise ValueError(f"MR run {check.mr_run_id} does not exist")
    if context.status != "completed":
        raise ValueError(
            f"MR run {check.mr_run_id} must be completed before checking evidence context"
        )

    check.status = EvidenceContextCheckStatus.RUNNING
    check.failure_message = None
    check.prior_mr_status = None
    check.rct_status = None
    check.source_observation_alignment = None
    check.interpretation_category = None
    check.interpretation_summary = None
    check.synthesis = {}
    check.queries = []
    check.config = copy.deepcopy(config.get("mr_evidence_context", {}))
    update_evidence_context_check(connection, check)
    return _execute_evidence_context_check(
        connection,
        check=check,
        context=context,
        config=config,
        ai_client=ai_client,
        literature_retriever=literature_retriever,
        project_root=project_root,
    )


def _execute_evidence_context_check(
    connection: sqlite3.Connection,
    *,
    check: MREvidenceContextCheck,
    context: _MRContext,
    config: dict[str, Any],
    ai_client: EvidenceContextAIClient | None,
    literature_retriever: LiteratureRetriever,
    project_root: Path | None,
) -> MREvidenceContextDetail:
    try:
        if context.result_method is None:
            check.status = EvidenceContextCheckStatus.NOT_APPLICABLE_NO_MR_RESULT
            check.source_observation_alignment = SourceObservationAlignment.UNAVAILABLE
            check.interpretation_category = InterpretationCategory.UNAVAILABLE
            check.interpretation_summary = "No stored MR method result is available."
            update_evidence_context_check(connection, check)
            return _required_detail(connection, check.id)

        queries = _build_queries(context)
        queries.extend(_generate_ai_queries(context, queries, config, ai_client))
        queries = _deduplicate_queries(queries)
        check.queries = [
            {"family": query.family, "query": query.query, "source": query.source}
            for query in queries
        ]
        update_evidence_context_check(connection, check)

        articles = _retrieve_articles(
            queries,
            config,
            literature_retriever,
            project_root,
        )
        items: list[MREvidenceContextItem] = []
        keep_irrelevant = bool(
            config.get("mr_evidence_context", {}).get("keep_irrelevant_items", False)
        )
        for article in articles:
            literature_id = upsert_literature_record(connection, article.record)
            item = _classify_article(
                check_id=check.id,
                literature_id=literature_id,
                article=article,
                context=context,
                config=config,
                ai_client=ai_client,
            )
            if item.relevance is EvidenceRelevance.IRRELEVANT and not keep_irrelevant:
                continue
            create_evidence_context_item(connection, item)
            items.append(item)

        check.prior_mr_status = _aggregate_comparison(
            context,
            items,
            {
                EvidenceType.MENDELIAN_RANDOMIZATION,
                EvidenceType.PRIOR_MR,
                EvidenceType.REVERSE_MR,
                EvidenceType.BIDIRECTIONAL_MR,
            },
        )
        check.rct_status = _aggregate_comparison(
            context,
            items,
            {EvidenceType.RANDOMIZED_CONTROLLED_TRIAL},
        )
        check.source_observation_alignment = _source_alignment(context)
        category, summary, synthesis = _synthesize_context(
            context,
            check,
            items,
            config,
            ai_client,
        )
        check.interpretation_category = category
        check.interpretation_summary = summary
        check.synthesis = synthesis
        check.status = EvidenceContextCheckStatus.COMPLETED
        update_evidence_context_check(connection, check)
        return _required_detail(connection, check.id)
    except Exception as error:
        check.status = EvidenceContextCheckStatus.FAILED
        check.failure_message = str(error)
        try:
            update_evidence_context_check(connection, check)
        except LookupError:
            pass
        raise


def _load_mr_context(
    connection: sqlite3.Connection,
    mr_run_id: int,
    config: dict[str, Any],
) -> _MRContext | None:
    run = connection.execute(
        """
        SELECT id, status, relation_id, config_json
        FROM mr_runs
        WHERE id = ?
        """,
        (mr_run_id,),
    ).fetchone()
    if run is None:
        return None

    run_config = json.loads(run[3])
    selections = connection.execute(
        """
        SELECT selection.role, dataset.trait_name
        FROM mr_gwas_dataset_selections AS selection
        JOIN gwas_datasets AS dataset
          ON dataset.id = selection.gwas_dataset_id
        WHERE selection.mr_run_id = ?
        ORDER BY selection.role
        """,
        (mr_run_id,),
    ).fetchall()
    traits = {str(row[0]): str(row[1]) for row in selections}
    input_values = run_config.get("input", {})
    exposure_input = input_values.get("exposure", {})
    outcome_input = input_values.get("outcome", {})
    selected_exposure = traits.get("exposure")
    selected_outcome = traits.get("outcome")
    exposure = str(exposure_input.get("entity_text", "")) or selected_exposure or ""
    outcome = str(outcome_input.get("entity_text", "")) or selected_outcome or ""

    source_effect_sign = None
    source_evidence = (
        exposure_input.get("evidence_text") or outcome_input.get("evidence_text")
    )
    relation_terms: dict[str, list[str]] = {"exposure": [], "outcome": []}
    if run[2] is not None:
        relation = _load_relation_context(connection, int(run[2]))
        if relation is not None:
            exposure = relation["exposure"]
            outcome = relation["outcome"]
            source_effect_sign = relation["effect_sign"]
            source_evidence = relation["evidence"]
            relation_terms = relation["terms"]

    if not exposure or not outcome:
        raise ValueError(f"MR run {mr_run_id} does not contain exposure and outcome traits")

    result = connection.execute(
        """
        SELECT method_name, estimate, p_value
        FROM mr_results
        WHERE mr_run_id = ?
        ORDER BY CASE WHEN LOWER(method_name) = 'ivw' THEN 0 ELSE 1 END, id
        LIMIT 1
        """,
        (mr_run_id,),
    ).fetchone()
    return _MRContext(
        run_id=int(run[0]),
        status=str(run[1]),
        relation_id=int(run[2]) if run[2] is not None else None,
        exposure=exposure,
        outcome=outcome,
        exposure_terms=_search_terms(
            [exposure, *relation_terms["exposure"], selected_exposure or ""]
        ),
        outcome_terms=_search_terms(
            [outcome, *relation_terms["outcome"], selected_outcome or ""]
        ),
        source_effect_sign=source_effect_sign,
        source_evidence=source_evidence,
        result_method=str(result[0]) if result is not None else None,
        estimate=float(result[1]) if result is not None else None,
        p_value=float(result[2]) if result is not None else None,
        p_value_threshold=float(config.get("mr", {}).get("p_value_threshold", 0.05)),
    )


def _load_relation_context(
    connection: sqlite3.Connection,
    relation_id: int,
) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT
            exposure.entity_text, outcome.entity_text, relation.effect_sign,
            evidence.evidence_text, exposure.id, outcome.id
        FROM exposure_outcome_relations AS relation
        JOIN extracted_entities AS exposure ON exposure.id = relation.exposure_entity_id
        JOIN extracted_entities AS outcome ON outcome.id = relation.outcome_entity_id
        LEFT JOIN relation_evidence AS evidence ON evidence.relation_id = relation.id
        WHERE relation.id = ?
        ORDER BY evidence.id
        LIMIT 1
        """,
        (relation_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "exposure": str(row[0]),
        "outcome": str(row[1]),
        "effect_sign": str(row[2]) if row[2] else None,
        "evidence": str(row[3]) if row[3] else None,
        "terms": {
            "exposure": _normalization_terms(connection, int(row[4])),
            "outcome": _normalization_terms(connection, int(row[5])),
        },
    }


def _normalization_terms(connection: sqlite3.Connection, entity_id: int) -> list[str]:
    rows = connection.execute(
        """
        SELECT normalized_name, matched_text
        FROM entity_normalizations
        WHERE entity_id = ? AND match_status = 'accepted'
        ORDER BY id DESC
        """,
        (entity_id,),
    ).fetchall()
    return _unique_terms(
        [str(value) for row in rows for value in row if value not in (None, "")]
    )


def _build_queries(context: _MRContext) -> list[_Query]:
    exposure = _pubmed_term_group(context.exposure_terms)
    outcome = _pubmed_term_group(context.outcome_terms)
    pair = f"({exposure} AND {outcome})"
    return [
        _Query(
            "prior_mr",
            f'{pair} AND ("Mendelian randomization"[Title/Abstract] OR "Mendelian randomisation"[Title/Abstract])',
            "deterministic",
        ),
        _Query(
            "rct",
            f'{pair} AND (randomized controlled trial[Publication Type] OR random*[Title/Abstract])',
            "deterministic",
        ),
        _Query(
            "review",
            f'{pair} AND (systematic review[Publication Type] OR meta-analysis[Publication Type])',
            "deterministic",
        ),
        _Query(
            "observational",
            f'{pair} AND (observational[Title/Abstract] OR cohort[Title/Abstract] OR case-control[Title/Abstract])',
            "deterministic",
        ),
    ]


def _generate_ai_queries(
    context: _MRContext,
    base_queries: list[_Query],
    config: dict[str, Any],
    ai_client: EvidenceContextAIClient | None,
) -> list[_Query]:
    if ai_client is None:
        return []
    request = build_ai_request(
        config,
        "evidence_query_generation",
        {
            "exposure": context.exposure,
            "outcome": context.outcome,
            "exposure_terms": context.exposure_terms,
            "outcome_terms": context.outcome_terms,
            "base_queries": [query.__dict__ for query in base_queries],
        },
        metadata={"mr_run_id": context.run_id},
    )
    parsed = _successful_ai_json(ai_client.generate(request))
    if not isinstance(parsed, dict) or not isinstance(parsed.get("queries"), list):
        return []

    queries = []
    valid_families = {"prior_mr", "rct", "review", "observational"}
    for value in parsed["queries"][:8]:
        if not isinstance(value, dict):
            continue
        family = str(value.get("family", ""))
        query = str(value.get("query", "")).strip()
        if family in valid_families and query:
            queries.append(_Query(family, query, "ai"))
    return queries


def _retrieve_articles(
    queries: list[_Query],
    config: dict[str, Any],
    retriever: LiteratureRetriever,
    project_root: Path | None,
) -> list[_RetrievedArticle]:
    retrieval_config = copy.deepcopy(config)
    max_hits = int(
        config.get("mr_evidence_context", {}).get("max_pubmed_hits_per_query", 20)
    )
    retrieval_config.setdefault("literature", {})["max_records"] = max(1, max_hits)
    articles: dict[str, _RetrievedArticle] = {}
    for query in queries:
        records = retriever(
            query=query.query,
            config=retrieval_config,
            save_to_database=False,
            project_root=project_root,
        )
        for record in records:
            key = _record_key(record)
            if key in articles:
                articles[key].query_families.add(query.family)
            else:
                articles[key] = _RetrievedArticle(record, {query.family})
    return list(articles.values())


def _classify_article(
    *,
    check_id: int,
    literature_id: int,
    article: _RetrievedArticle,
    context: _MRContext,
    config: dict[str, Any],
    ai_client: EvidenceContextAIClient | None,
) -> MREvidenceContextItem:
    fallback_type = _deterministic_evidence_type(article)
    fallback = MREvidenceContextItem(
        check_id=check_id,
        literature_id=literature_id,
        evidence_type=fallback_type,
    )
    if ai_client is None:
        return fallback

    abstract = _abstract_text(article.record)
    request = build_ai_request(
        config,
        "evidence_article_extraction",
        {
            "current_mr": _mr_payload(context),
            "article": {
                "pmid": article.record.pmid,
                "title": article.record.title,
                "abstract": abstract,
                "publication_year": article.record.publication_year,
                "terms": [term.term for term in article.record.terms],
                "query_families": sorted(article.query_families),
                "deterministic_evidence_type_hint": fallback_type.value,
            },
        },
        metadata={"mr_run_id": context.run_id, "literature_id": literature_id},
    )
    parsed = _successful_ai_json(ai_client.generate(request))
    if not isinstance(parsed, dict):
        return fallback
    try:
        supporting_excerpt = _validated_excerpt(
            parsed.get("supporting_excerpt"),
            article.record.title,
            abstract,
        )
        reported_exposure = _optional_string(parsed.get("reported_exposure"))
        reported_outcome = _optional_string(parsed.get("reported_outcome"))
        exposure_match = _validated_exposure_match(
            ExposureMatch(parsed.get("exposure_match")),
            reported_exposure,
            context.exposure_terms,
            _optional_string(parsed.get("mechanistic_pathway")),
        )
        outcome_match = _validated_outcome_match(
            OutcomeMatch(parsed.get("outcome_match")),
            reported_outcome,
            context.outcome_terms,
        )
        question_relationship = _question_relationship(
            exposure_match,
            outcome_match,
        )
        relevance = _relationship_relevance(question_relationship)
        return MREvidenceContextItem(
            check_id=check_id,
            literature_id=literature_id,
            evidence_type=_parsed_evidence_type(parsed.get("evidence_type")),
            study_direction=StudyDirection(parsed.get("study_direction")),
            reported_result=ReportedResult(parsed.get("reported_result")),
            relevance=relevance,
            comparability=EvidenceComparability(parsed.get("comparability")),
            reported_exposure=reported_exposure,
            reported_outcome=reported_outcome,
            exposure_match=exposure_match,
            outcome_match=outcome_match,
            question_relationship=question_relationship,
            mechanistic_pathway=_optional_string(parsed.get("mechanistic_pathway")),
            rationale=_optional_string(parsed.get("matching_rationale")),
            supporting_excerpt=supporting_excerpt,
        )
    except (TypeError, ValueError):
        return fallback


def _aggregate_comparison(
    context: _MRContext,
    items: list[MREvidenceContextItem],
    evidence_types: set[EvidenceType],
) -> EvidenceComparisonStatus:
    candidates = [item for item in items if item.evidence_type in evidence_types]
    if not candidates:
        return EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH
    matching = [
        item
        for item in candidates
        if item.question_relationship is QuestionRelationship.DIRECT
    ]
    if not matching:
        return EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH
    comparable = [
        item
        for item in matching
        if item.comparability
        in {EvidenceComparability.COMPARABLE, EvidenceComparability.PARTIALLY_COMPARABLE}
    ]
    if not comparable:
        if all(
            item.comparability is EvidenceComparability.NOT_COMPARABLE
            for item in matching
        ):
            return EvidenceComparisonStatus.NOT_COMPARABLE
        return EvidenceComparisonStatus.UNCERTAIN

    current_result = _current_reported_result(context)
    comparisons = []
    for item in comparable:
        if item.reported_result in {
            ReportedResult.UNCERTAIN,
            ReportedResult.INCONCLUSIVE,
            ReportedResult.MIXED,
        }:
            comparisons.append("inconclusive")
        elif item.reported_result is current_result:
            comparisons.append("consistent")
        else:
            comparisons.append("conflicting")
    if "consistent" in comparisons and "conflicting" in comparisons:
        return EvidenceComparisonStatus.MIXED
    if "conflicting" in comparisons:
        return EvidenceComparisonStatus.CONFLICTING
    if "consistent" in comparisons and "inconclusive" not in comparisons:
        return EvidenceComparisonStatus.CONSISTENT
    return EvidenceComparisonStatus.INCONCLUSIVE


def _parsed_evidence_type(value: Any) -> EvidenceType:
    evidence_type = EvidenceType(value)
    if evidence_type in {
        EvidenceType.PRIOR_MR,
        EvidenceType.REVERSE_MR,
        EvidenceType.BIDIRECTIONAL_MR,
    }:
        return EvidenceType.MENDELIAN_RANDOMIZATION
    return evidence_type


def _validated_exposure_match(
    match: ExposureMatch,
    reported_exposure: str | None,
    target_terms: list[str],
    mechanistic_pathway: str | None,
) -> ExposureMatch:
    if reported_exposure is None:
        return ExposureMatch.UNCERTAIN
    if match in {ExposureMatch.EXACT, ExposureMatch.EQUIVALENT}:
        return match if _matches_target_term(reported_exposure, target_terms) else ExposureMatch.DIFFERENT
    if match is ExposureMatch.MECHANISTICALLY_RELATED and not mechanistic_pathway:
        return ExposureMatch.UNCERTAIN
    if (
        match in {ExposureMatch.DIFFERENT, ExposureMatch.UNCERTAIN}
        and mechanistic_pathway
        and _matches_target_term(mechanistic_pathway, target_terms)
    ):
        return ExposureMatch.MECHANISTICALLY_RELATED
    return match


def _validated_outcome_match(
    match: OutcomeMatch,
    reported_outcome: str | None,
    target_terms: list[str],
) -> OutcomeMatch:
    if reported_outcome is None:
        return OutcomeMatch.UNCERTAIN
    if match in {OutcomeMatch.EXACT, OutcomeMatch.EQUIVALENT}:
        return match if _matches_target_term(reported_outcome, target_terms) else OutcomeMatch.DIFFERENT
    return match


def _matches_target_term(reported: str, target_terms: list[str]) -> bool:
    reported_key = _normalized_term(reported)
    reported_tokens = set(reported_key.split())
    if not reported_key:
        return False
    for target in target_terms:
        target_key = _normalized_term(target)
        if not target_key:
            continue
        if reported_key == target_key:
            return True
        if min(len(reported_key), len(target_key)) >= 4 and (
            reported_key in target_key or target_key in reported_key
        ):
            return True
        target_tokens = set(target_key.split())
        smaller = min(len(reported_tokens), len(target_tokens))
        required_overlap = max(1, (smaller * 2 + 2) // 3)
        if smaller and len(reported_tokens & target_tokens) >= required_overlap:
            return True
    return False


def _normalized_term(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _question_relationship(
    exposure_match: ExposureMatch,
    outcome_match: OutcomeMatch,
) -> QuestionRelationship:
    if outcome_match is OutcomeMatch.DIFFERENT:
        return QuestionRelationship.UNRELATED
    if outcome_match is OutcomeMatch.UNCERTAIN:
        return QuestionRelationship.UNCERTAIN
    if exposure_match in {ExposureMatch.EXACT, ExposureMatch.EQUIVALENT}:
        if outcome_match in {OutcomeMatch.EXACT, OutcomeMatch.EQUIVALENT}:
            return QuestionRelationship.DIRECT
        if outcome_match is OutcomeMatch.RELATED:
            return QuestionRelationship.RELATED_OUTCOME
    if exposure_match is ExposureMatch.MECHANISTICALLY_RELATED:
        return QuestionRelationship.MECHANISTICALLY_RELATED
    if exposure_match is ExposureMatch.DIFFERENT:
        if outcome_match in {OutcomeMatch.EXACT, OutcomeMatch.EQUIVALENT}:
            return QuestionRelationship.SAME_OUTCOME_ONLY
        if outcome_match is OutcomeMatch.RELATED:
            return QuestionRelationship.RELATED_OUTCOME
    return QuestionRelationship.UNCERTAIN


def _relationship_relevance(
    relationship: QuestionRelationship,
) -> EvidenceRelevance:
    if relationship in {
        QuestionRelationship.DIRECT,
        QuestionRelationship.MECHANISTICALLY_RELATED,
    }:
        return EvidenceRelevance.RELEVANT
    if relationship is QuestionRelationship.UNCERTAIN:
        return EvidenceRelevance.UNCERTAIN
    return EvidenceRelevance.IRRELEVANT


def _source_alignment(context: _MRContext) -> SourceObservationAlignment:
    if not context.source_effect_sign:
        return SourceObservationAlignment.UNAVAILABLE
    source_sign = context.source_effect_sign.lower()
    if source_sign not in {"positive", "negative"}:
        return SourceObservationAlignment.UNCERTAIN
    current = _current_reported_result(context)
    expected = (
        ReportedResult.POSITIVE_ASSOCIATION
        if source_sign == "positive"
        else ReportedResult.NEGATIVE_ASSOCIATION
    )
    if current in {ReportedResult.INCONCLUSIVE, ReportedResult.NULL}:
        return SourceObservationAlignment.INCONCLUSIVE
    return (
        SourceObservationAlignment.ALIGNED
        if current is expected
        else SourceObservationAlignment.CONFLICTING
    )


def _synthesis_item(item: MREvidenceContextItem) -> dict[str, Any]:
    return {
        "literature_id": item.literature_id,
        "evidence_type": item.evidence_type.value,
        "reported_exposure": item.reported_exposure,
        "reported_outcome": item.reported_outcome,
        "study_direction": item.study_direction.value,
        "reported_result": item.reported_result.value,
        "question_relationship": item.question_relationship.value,
        "comparability": item.comparability.value,
        "mechanistic_pathway": item.mechanistic_pathway,
        "supporting_excerpt": item.supporting_excerpt,
    }


def _synthesize_context(
    context: _MRContext,
    check: MREvidenceContextCheck,
    items: list[MREvidenceContextItem],
    config: dict[str, Any],
    ai_client: EvidenceContextAIClient | None,
) -> tuple[InterpretationCategory, str | None, dict[str, Any]]:
    direct_items = [
        item
        for item in items
        if item.question_relationship is QuestionRelationship.DIRECT
    ]
    related_items = [
        item
        for item in items
        if item.question_relationship is QuestionRelationship.MECHANISTICALLY_RELATED
    ]
    synthesis = {
        "direct_evidence_count": len(direct_items),
        "related_evidence_count": len(related_items),
        "excluded_evidence_count": len(items) - len(direct_items) - len(related_items),
        "cited_literature_ids": [],
    }
    if ai_client is None:
        return InterpretationCategory.UNAVAILABLE, None, synthesis
    request = build_ai_request(
        config,
        "evidence_context_synthesis",
        {
            "current_mr": _mr_payload(context),
            "prior_mr_status": check.prior_mr_status.value,
            "rct_status": check.rct_status.value,
            "source_observation_alignment": check.source_observation_alignment.value,
            "direct_evidence_items": [_synthesis_item(item) for item in direct_items],
            "mechanistically_related_items": [
                _synthesis_item(item) for item in related_items
            ],
            "excluded_item_count": synthesis["excluded_evidence_count"],
        },
        metadata={"mr_run_id": context.run_id},
    )
    parsed = _successful_ai_json(ai_client.generate(request))
    if not isinstance(parsed, dict):
        return InterpretationCategory.UNAVAILABLE, None, synthesis
    try:
        category = InterpretationCategory(parsed.get("interpretation_category"))
    except (TypeError, ValueError):
        return InterpretationCategory.UNAVAILABLE, None, synthesis
    valid_ids = {item.literature_id for item in direct_items + related_items}
    cited_ids = [
        value
        for value in _integer_list(parsed.get("cited_literature_ids"))
        if value in valid_ids
    ]
    synthesis.update(
        {
            "research_progress_summary": _optional_string(
                parsed.get("research_progress_summary")
            ),
            "direct_evidence_summary": _optional_string(
                parsed.get("direct_evidence_summary")
            ),
            "related_evidence_summary": _optional_string(
                parsed.get("related_evidence_summary")
            ),
            "evidence_gaps": _optional_string(parsed.get("evidence_gaps")),
            "cited_literature_ids": cited_ids,
        }
    )
    summary = synthesis["research_progress_summary"]
    return category, summary, synthesis


def _current_reported_result(context: _MRContext) -> ReportedResult:
    if context.p_value is None or context.estimate is None:
        return ReportedResult.INCONCLUSIVE
    if context.p_value >= context.p_value_threshold:
        return ReportedResult.NULL
    if context.estimate > 0:
        return ReportedResult.POSITIVE_ASSOCIATION
    if context.estimate < 0:
        return ReportedResult.NEGATIVE_ASSOCIATION
    return ReportedResult.NULL


def _deterministic_evidence_type(article: _RetrievedArticle) -> EvidenceType:
    text = " ".join(
        [
            article.record.title,
            _abstract_text(article.record),
            *(term.term for term in article.record.terms),
        ]
    ).lower()
    if "mendelian random" in text:
        return EvidenceType.MENDELIAN_RANDOMIZATION
    if any(
        value in text
        for value in (
            "randomized controlled trial",
            "randomised controlled trial",
            "controlled clinical trial",
        )
    ):
        return EvidenceType.RANDOMIZED_CONTROLLED_TRIAL
    if "systematic review" in text:
        return EvidenceType.SYSTEMATIC_REVIEW
    if "meta-analysis" in text or "meta analysis" in text:
        return EvidenceType.META_ANALYSIS
    if any(term in text for term in ("observational", "cohort", "case-control")):
        return EvidenceType.OBSERVATIONAL_STUDY
    return EvidenceType.UNCERTAIN


def _mr_payload(context: _MRContext) -> dict[str, Any]:
    return {
        "mr_run_id": context.run_id,
        "exposure": context.exposure,
        "outcome": context.outcome,
        "method": context.result_method,
        "estimate": context.estimate,
        "p_value": context.p_value,
        "reported_result": _current_reported_result(context).value,
        "source_effect_sign": context.source_effect_sign,
        "source_evidence": context.source_evidence,
    }


def _successful_ai_json(response: Any) -> dict[str, Any] | list[Any] | None:
    if getattr(response, "status", "completed") != "completed":
        return None
    parsed = getattr(response, "parsed_json", None)
    if isinstance(parsed, (dict, list)):
        return parsed
    content = getattr(response, "content", "")
    if not content:
        return None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _deduplicate_queries(queries: list[_Query]) -> list[_Query]:
    deduplicated = []
    seen = set()
    for query in queries:
        key = (query.family, " ".join(query.query.lower().split()))
        if key not in seen:
            deduplicated.append(query)
            seen.add(key)
    return deduplicated


def _record_key(record: LiteratureRecord) -> str:
    for prefix, value in (
        ("pmid", record.pmid),
        ("pmcid", record.pmcid),
        ("doi", record.doi),
    ):
        if value:
            return f"{prefix}:{str(value).lower()}"
    return f"title:{' '.join(record.title.lower().split())}"


def _abstract_text(record: LiteratureRecord) -> str:
    return "\n".join(
        section.text for section in record.sections if section.section_type == "abstract"
    )


def _validated_excerpt(value: Any, title: str, abstract: str) -> str | None:
    excerpt = _optional_string(value)
    if excerpt is None:
        return None
    return excerpt if excerpt in title or excerpt in abstract else None


def _pubmed_phrase(value: str) -> str:
    return f'"{value.replace(chr(34), "").strip()}"'


def _pubmed_term_group(terms: list[str]) -> str:
    values = [f"{_pubmed_phrase(term)}[Title/Abstract]" for term in terms[:8]]
    return f"({' OR '.join(values)})"


def _search_terms(values: list[str]) -> list[str]:
    expanded = []
    for value in values:
        cleaned = value.strip()
        if not cleaned:
            continue
        without_parenthetical = cleaned.split("(", 1)[0].strip()
        expanded.append(without_parenthetical)
    return _unique_terms(expanded)


def _unique_terms(values: list[str]) -> list[str]:
    result = []
    seen = set()
    for value in values:
        cleaned = value.strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            result.append(cleaned)
            seen.add(key)
    return result


def _optional_string(value: Any) -> str | None:
    cleaned = str(value).strip() if value not in (None, "") else ""
    return cleaned or None


def _integer_list(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    integers = []
    for item in value:
        try:
            parsed = int(item)
        except (TypeError, ValueError):
            continue
        if parsed not in integers:
            integers.append(parsed)
    return integers


def _required_detail(
    connection: sqlite3.Connection,
    check_id: int | None,
) -> MREvidenceContextDetail:
    if check_id is None:
        raise RuntimeError("Evidence-context check was not persisted")
    detail = load_evidence_context_detail(connection, check_id)
    if detail is None:
        raise RuntimeError(f"Evidence-context check {check_id} disappeared")
    return detail

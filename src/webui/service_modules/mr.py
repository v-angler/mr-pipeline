"""Mendelian-randomization service operations."""

from __future__ import annotations

import copy
import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from ai import create_ai_client
from exposure_outcome.database import initialize_extraction_schema
from mr_analysis import (
    OpenGWASClient,
    TraitMatchTarget,
    initialize_mr_schema,
    run_mr_analysis,
)

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]
RelationLoader = Callable[[sqlite3.Connection, int], dict[str, Any] | None]

DATASET_PAIR_STRATEGIES = {
    "ai_best_match",
    "top_ranked_pair",
    "all_accepted_pairs",
    "same_population_pairs",
}


def run_from_form(
    project_root: Path,
    *,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
    relation_loader: RelationLoader,
    relation_id: int | None = None,
    exposure_text: str,
    outcome_text: str,
    exposure_normalized_name: str = "",
    outcome_normalized_name: str = "",
    evidence_text: str = "",
    dataset_pair_strategy: str = "ai_best_match",
    population: str = "",
    max_generated_queries: int | None = None,
    max_refinement_rounds: int | None = None,
    max_candidates: int | None = 20,
    max_results_per_query: int | None = 20,
    use_cache: bool = True,
    persist_mr_run: bool | None = None,
    run_methods: bool = False,
) -> dict[str, Any]:
    """Run transient or persisted MR analysis from form values."""
    if persist_mr_run is None:
        persist_mr_run = relation_id is not None

    config = copy.deepcopy(config)
    gwas_config = config.setdefault("gwas", {})
    trait_search_config = gwas_config.setdefault("trait_search", {})
    _apply_trait_search_override(
        trait_search_config,
        "max_generated_queries",
        max_generated_queries,
    )
    _apply_trait_search_override(
        trait_search_config,
        "max_refinement_rounds",
        max_refinement_rounds,
    )
    resolved_strategy = _resolve_dataset_pair_strategy(
        dataset_pair_strategy,
        config,
    )
    config.setdefault("mr", {})["dataset_pair_strategy"] = resolved_strategy
    resolved_population = _resolve_population_preference(population)
    resolved_max_candidates = _resolve_candidate_limit(
        max_candidates,
        trait_search_config,
    )
    relation_context = None
    if relation_id is not None:
        with connection_factory() as connection:
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            relation_context = relation_loader(connection, relation_id)
        if relation_context is None:
            raise ValueError(f"Relation not found: {relation_id}")
        exposure_normalized_name = (
            exposure_normalized_name
            or relation_context.get("exposure_normalized_name")
            or ""
        )
        outcome_normalized_name = (
            outcome_normalized_name
            or relation_context.get("outcome_normalized_name")
            or ""
        )
        evidence_text = evidence_text or relation_context.get("evidence_text") or ""
        exposure_text = exposure_text or relation_context.get("exposure_text") or ""
        outcome_text = outcome_text or relation_context.get("outcome_text") or ""

    exposure = TraitMatchTarget(
        role="exposure",
        entity_text=exposure_text.strip(),
        normalized_name=exposure_normalized_name.strip() or None,
        evidence_text=evidence_text.strip() or None,
    )
    outcome = TraitMatchTarget(
        role="outcome",
        entity_text=outcome_text.strip(),
        normalized_name=outcome_normalized_name.strip() or None,
        evidence_text=evidence_text.strip() or None,
    )
    client = OpenGWASClient.from_config(config, project_root)
    ai_client = None
    if resolved_strategy == "ai_best_match" and config.get("ai", {}).get("enabled"):
        ai_client = create_ai_client(config)
    kwargs = {
        "relation_id": relation_id,
        "exposure": exposure,
        "outcome": outcome,
        "search_client": client,
        "analysis_client": client if run_methods else None,
        "ai_client": ai_client,
        "config": config,
        "max_candidates": resolved_max_candidates,
        "max_results_per_query": max_results_per_query,
        "population": resolved_population,
        "use_cache": use_cache,
        "run_methods": run_methods,
    }
    if persist_mr_run:
        with connection_factory() as connection:
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            result = run_mr_analysis(
                connection=connection,
                persist=True,
                **kwargs,
            )
    else:
        result = run_mr_analysis(**kwargs)
    return {
        **workflow_summary(result, client.last_allowance_headers),
        "relation": relation_context,
    }


def workflow_summary(
    result: Any,
    allowance_headers: dict[str, str],
) -> dict[str, Any]:
    retained = [
        snp for snp in result.harmonized_snps if snp.harmonization_status == "retained"
    ]
    removed = [
        snp for snp in result.harmonized_snps if snp.harmonization_status != "retained"
    ]
    return {
        "status": result.status,
        "failure_reason": result.failure_reason,
        "failure_message": result.failure_message,
        "mr_run_id": result.mr_run_id,
        "dataset_pair_strategy": result.config.get("mr", {}).get(
            "dataset_pair_strategy"
        ),
        "allowance_headers": dict(allowance_headers),
        "exposure": _trait_match_summary(result.exposure),
        "outcome": _trait_match_summary(result.outcome),
        "exposure_instrument_count": len(result.exposure_instruments),
        "outcome_association_count": len(result.outcome_associations),
        "harmonized_retained_count": len(retained),
        "harmonized_removed_count": len(removed),
        "removed_reasons": _removed_reason_counts(removed),
        "mr_results": [
            {
                "method_name": mr_result.method_name,
                "estimate": mr_result.estimate,
                "standard_error": mr_result.standard_error,
                "p_value": mr_result.p_value,
                "snp_count": mr_result.snp_count,
                "diagnostics": mr_result.diagnostics,
            }
            for mr_result in result.mr_results
        ],
    }


def _trait_match_summary(match: Any) -> dict[str, Any]:
    selected = match.selected_candidate
    return {
        "target": {
            "role": match.target.role,
            "entity_text": match.target.entity_text,
            "normalized_name": match.target.normalized_name,
            "evidence_text": match.target.evidence_text,
        },
        "queries": match.queries,
        "query_generation": _query_plan_summary(match.query_generation),
        "query_refinements": [
            _query_plan_summary(refinement) for refinement in match.query_refinements
        ],
        "query_searches": [
            _query_search_summary(query_search) for query_search in match.query_searches
        ],
        "selection_attempts": [
            _selection_attempt_summary(selection)
            for selection in match.selection_attempts
        ],
        "selected": _trait_candidate_summary(selected) if selected else None,
        "selection": (
            {
                "match_status": match.selection.match_status,
                "confidence": match.selection.confidence,
                "selection_method": match.selection.selection_method,
                "reasoning_summary": match.selection.reasoning_summary,
                "preferred_reasoning_summary": (
                    match.selection.preferred_reasoning_summary
                ),
                "accepted_candidate_ids": [
                    candidate.dataset.provider_dataset_id
                    for candidate in match.selection.accepted_candidates
                ],
                "rejected_candidate_ids": match.selection.rejected_candidate_ids,
                "retry_queries": match.selection.retry_queries,
            }
            if match.selection
            else None
        ),
        "candidates": [
            _trait_candidate_summary(candidate) for candidate in match.candidates[:10]
        ],
    }


def _query_search_summary(query_search: Any) -> dict[str, Any]:
    return {
        "query": query_search.query,
        "stage": query_search.stage,
        "refinement_round": query_search.refinement_round,
        "candidate_count": len(query_search.candidates),
        "top_candidates": [
            _trait_candidate_summary(candidate)
            for candidate in query_search.candidates[:3]
        ],
    }


def _selection_attempt_summary(selection: Any) -> dict[str, Any]:
    return {
        "match_status": selection.match_status,
        "confidence": selection.confidence,
        "selection_method": selection.selection_method,
        "reasoning_summary": selection.reasoning_summary,
        "preferred_reasoning_summary": selection.preferred_reasoning_summary,
        "accepted_candidate_ids": [
            candidate.dataset.provider_dataset_id
            for candidate in selection.accepted_candidates
        ],
        "preferred_candidate_id": (
            selection.candidate.dataset.provider_dataset_id
            if selection.candidate
            else None
        ),
        "rejected_candidate_ids": selection.rejected_candidate_ids,
        "retry_queries": selection.retry_queries,
    }


def _query_plan_summary(plan: Any) -> dict[str, Any] | None:
    if plan is None:
        return None
    return {
        "queries": plan.queries,
        "broad_queries": plan.broad_queries,
        "excluded_queries": plan.excluded_queries,
        "confidence": plan.confidence,
        "reasoning_summary": plan.reasoning_summary,
        "generation_method": plan.generation_method,
        "task_type": plan.task_type,
        "refinement_round": plan.refinement_round,
    }


def _trait_candidate_summary(candidate: Any) -> dict[str, Any]:
    dataset = candidate.dataset
    return {
        "provider_dataset_id": dataset.provider_dataset_id,
        "trait_name": dataset.trait_name,
        "population": dataset.population,
        "sample_size": dataset.sample_size,
        "score": candidate.score,
        "match_status": candidate.match_status,
        "query": candidate.query,
        "reasons": candidate.reasons,
    }


def _removed_reason_counts(removed_snps: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for snp in removed_snps:
        reason = snp.remove_reason or "unknown"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _resolve_candidate_limit(
    max_candidates: int | None,
    trait_search_config: dict[str, Any],
) -> int | None:
    if max_candidates is None:
        return int(trait_search_config.get("max_candidates_per_query", 20))
    if max_candidates <= 0:
        return None
    return max_candidates


def _apply_trait_search_override(
    trait_search_config: dict[str, Any],
    key: str,
    value: int | None,
) -> None:
    if value is not None:
        trait_search_config[key] = max(0, value)


def _resolve_population_preference(population: str) -> str | None:
    value = population.strip()
    if not value or value.casefold() == "all":
        return None
    return value


def _resolve_dataset_pair_strategy(
    dataset_pair_strategy: str,
    config: dict[str, Any],
) -> str:
    value = dataset_pair_strategy.strip()
    if value in DATASET_PAIR_STRATEGIES:
        return value
    configured = str(config.get("mr", {}).get("dataset_pair_strategy", "")).strip()
    if configured in DATASET_PAIR_STRATEGIES:
        return configured
    return "ai_best_match"

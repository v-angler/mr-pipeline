"""AI-assisted OpenGWAS trait query generation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ai.clients import AIClient
from ai.prompts import build_ai_request

from .trait_matching import (
    GWASTraitCandidate,
    GWASTraitSelection,
    TraitMatchTarget,
    generate_trait_queries,
)


@dataclass
class GWASTraitQueryPlan:
    """Generated OpenGWAS search queries and review metadata."""

    queries: list[str]
    broad_queries: list[str] = field(default_factory=list)
    excluded_queries: list[dict[str, str]] = field(default_factory=list)
    confidence: float | None = None
    reasoning_summary: str | None = None
    generation_method: str = "rules"
    task_type: str = "rules"
    refinement_round: int | None = None

    @property
    def search_queries(self) -> list[str]:
        """Return preferred and broad queries in stable search order."""
        return _merge_query_lists(self.queries, self.broad_queries)


def generate_gwas_trait_query_plan(
    target: TraitMatchTarget,
    *,
    config: dict[str, Any],
    ai_client: AIClient | None,
) -> GWASTraitQueryPlan:
    """Generate initial OpenGWAS search queries with AI and rule fallback."""
    rule_queries = generate_trait_queries(target)
    query_limit = _max_generated_queries(config)
    if ai_client is None:
        return GWASTraitQueryPlan(queries=_limit_queries(rule_queries, query_limit))

    parsed = _call_ai_query_task(
        "gwas_query_generation",
        _generation_payload(target, rule_queries),
        config=config,
        ai_client=ai_client,
        metadata={"role": target.role},
    )
    if not isinstance(parsed, dict):
        return GWASTraitQueryPlan(queries=rule_queries)

    ai_queries = _string_list(parsed.get("queries"))
    broad_queries = _string_list(parsed.get("broad_queries"))
    preferred_queries, broad_queries = _limit_preferred_and_broad_queries(
        _merge_query_lists(ai_queries, rule_queries),
        broad_queries,
        query_limit,
    )
    return GWASTraitQueryPlan(
        queries=preferred_queries,
        broad_queries=broad_queries,
        excluded_queries=_excluded_queries(parsed.get("excluded_queries")),
        confidence=_optional_float(parsed.get("confidence")),
        reasoning_summary=_clean_optional_string(parsed.get("reasoning_summary")),
        generation_method="ai",
        task_type="gwas_query_generation",
    )


def refine_gwas_trait_query_plan(
    target: TraitMatchTarget,
    *,
    previous_queries: list[str],
    candidates: list[GWASTraitCandidate],
    selection: GWASTraitSelection | None,
    refinement_round: int,
    config: dict[str, Any],
    ai_client: AIClient | None,
) -> GWASTraitQueryPlan | None:
    """Ask AI whether to retry failed or uncertain OpenGWAS searches."""
    if ai_client is None:
        return _review_retry_query_plan(selection, refinement_round, config)

    parsed = _call_ai_query_task(
        "gwas_query_refinement",
        _refinement_payload(
            target,
            previous_queries=previous_queries,
            candidates=candidates,
            selection=selection,
            refinement_round=refinement_round,
        ),
        config=config,
        ai_client=ai_client,
        metadata={"role": target.role, "refinement_round": refinement_round},
    )
    if not isinstance(parsed, dict):
        return _review_retry_query_plan(selection, refinement_round, config)

    retry_status = str(parsed.get("retry_status", "stop")).strip().lower()
    if retry_status != "retry":
        return GWASTraitQueryPlan(
            queries=[],
            broad_queries=[],
            excluded_queries=_excluded_queries(parsed.get("excluded_queries")),
            confidence=_optional_float(parsed.get("confidence")),
            reasoning_summary=_clean_optional_string(parsed.get("reasoning_summary")),
            generation_method="ai_refinement_stop",
            task_type="gwas_query_refinement",
            refinement_round=refinement_round,
        )

    preferred_queries, broad_queries = _limit_preferred_and_broad_queries(
        _string_list(parsed.get("queries")),
        _string_list(parsed.get("broad_queries")),
        _max_generated_queries(config),
    )
    return GWASTraitQueryPlan(
        queries=preferred_queries,
        broad_queries=broad_queries,
        excluded_queries=_excluded_queries(parsed.get("excluded_queries")),
        confidence=_optional_float(parsed.get("confidence")),
        reasoning_summary=_clean_optional_string(parsed.get("reasoning_summary")),
        generation_method="ai_refinement",
        task_type="gwas_query_refinement",
        refinement_round=refinement_round,
    )


def query_plan_to_dict(plan: GWASTraitQueryPlan | None) -> dict[str, Any] | None:
    """Convert a query plan to JSON-safe metadata."""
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


def _call_ai_query_task(
    task_type: str,
    payload: dict[str, Any],
    *,
    config: dict[str, Any],
    ai_client: AIClient,
    metadata: dict[str, Any],
) -> dict[str, Any] | list[Any] | None:
    try:
        request = build_ai_request(
            config,
            task_type,
            payload,
            metadata=metadata,
        )
        response = ai_client.generate(request)
    except (KeyError, ValueError, RuntimeError):
        return None
    return _response_json(response)


def _generation_payload(
    target: TraitMatchTarget,
    rule_queries: list[str],
) -> dict[str, Any]:
    return {
        "target": _target_payload(target),
        "rule_fallback_queries": rule_queries,
    }


def _refinement_payload(
    target: TraitMatchTarget,
    *,
    previous_queries: list[str],
    candidates: list[GWASTraitCandidate],
    selection: GWASTraitSelection | None,
    refinement_round: int,
) -> dict[str, Any]:
    return {
        "target": _target_payload(target),
        "refinement_round": refinement_round,
        "previous_queries": previous_queries,
        "selection": _selection_payload(selection),
        "candidates": [_candidate_payload(candidate) for candidate in candidates],
    }


def _target_payload(target: TraitMatchTarget) -> dict[str, Any]:
    return {
        "role": target.role,
        "entity_text": target.entity_text,
        "normalized_name": target.normalized_name,
        "ontology_source": target.ontology_source,
        "ontology_id": target.ontology_id,
        "evidence_text": target.evidence_text,
    }


def _selection_payload(
    selection: GWASTraitSelection | None,
) -> dict[str, Any] | None:
    if selection is None:
        return None
    return {
        "match_status": selection.match_status,
        "confidence": selection.confidence,
        "reasoning_summary": selection.reasoning_summary,
        "preferred_reasoning_summary": selection.preferred_reasoning_summary,
        "accepted_gwas_ids": [
            candidate.dataset.provider_dataset_id
            for candidate in selection.accepted_candidates
        ],
        "preferred_gwas_id": (
            selection.candidate.dataset.provider_dataset_id
            if selection.candidate
            else None
        ),
        "rejected_candidate_ids": selection.rejected_candidate_ids,
        "retry_queries": selection.retry_queries,
        "selection_method": selection.selection_method,
    }


def _candidate_payload(candidate: GWASTraitCandidate) -> dict[str, Any]:
    return {
        "gwas_id": candidate.dataset.provider_dataset_id,
        "trait_name": candidate.dataset.trait_name,
        "population": candidate.dataset.population,
        "sample_size": candidate.dataset.sample_size,
        "query": candidate.query,
        "score": candidate.score,
        "match_status": candidate.match_status,
        "reasons": candidate.reasons,
    }


def _review_retry_query_plan(
    selection: GWASTraitSelection | None,
    refinement_round: int,
    config: dict[str, Any],
) -> GWASTraitQueryPlan | None:
    if selection is None or not selection.retry_queries:
        return None
    return GWASTraitQueryPlan(
        queries=_limit_queries(selection.retry_queries, _max_generated_queries(config)),
        generation_method="ai_review_retry",
        task_type="gwas_trait_matching",
        refinement_round=refinement_round,
        reasoning_summary="Using retry queries returned by GWAS trait review.",
    )


def _response_json(response: Any) -> dict[str, Any] | list[Any] | None:
    if getattr(response, "parsed_json", None) is not None:
        return response.parsed_json
    content = getattr(response, "content", None)
    if not content:
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None


def _merge_query_lists(*query_lists: list[str]) -> list[str]:
    queries = []
    for query_list in query_lists:
        for query in query_list:
            _append_unique_query(queries, query)
    return queries


def _limit_preferred_and_broad_queries(
    preferred_queries: list[str],
    broad_queries: list[str],
    limit: int | None,
) -> tuple[list[str], list[str]]:
    if limit is None:
        return preferred_queries, broad_queries
    preferred = _limit_queries(preferred_queries, limit)
    remaining = limit - len(preferred)
    if remaining <= 0:
        return preferred, []
    return preferred, _limit_queries(broad_queries, remaining)


def _limit_queries(queries: list[str], limit: int | None) -> list[str]:
    if limit is None:
        return queries
    return queries[:limit]


def _max_generated_queries(config: dict[str, Any]) -> int | None:
    raw_value = (
        config.get("gwas", {})
        .get("trait_search", {})
        .get("max_generated_queries", 5)
    )
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return 5
    if value <= 0:
        return None
    return value


def _append_unique_query(values: list[str], value: str) -> None:
    cleaned = value.strip()
    if not cleaned:
        return
    existing = {_normalize_query(query) for query in values}
    if _normalize_query(cleaned) not in existing:
        values.append(cleaned)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, str):
            _append_unique_query(result, item)
    return result


def _excluded_queries(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if not isinstance(item, dict):
            continue
        query = _clean_optional_string(item.get("query"))
        reason = _clean_optional_string(item.get("reason"))
        if query is None:
            continue
        result.append({"query": query, "reason": reason or ""})
    return result


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean_optional_string(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return str(value).strip() or None


def _normalize_query(value: str) -> str:
    return " ".join(value.lower().strip().split())

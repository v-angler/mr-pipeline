"""AI review helpers for GWAS trait candidate selection."""

from __future__ import annotations

import json
from typing import Any

from ai.clients import AIClient
from ai.prompts import build_ai_request

from .trait_matching import GWASTraitCandidate, GWASTraitSelection, TraitMatchTarget

VALID_AI_MATCH_STATUSES = {"selected", "uncertain", "no_match"}


def review_gwas_trait_candidates(
    target: TraitMatchTarget,
    candidates: list[GWASTraitCandidate],
    *,
    config: dict[str, Any],
    ai_client: AIClient,
) -> GWASTraitSelection | None:
    """Ask AI to select or reject ranked GWAS trait candidates.

    Returns ``None`` when the AI response cannot be parsed or validated, so
    callers can fall back to deterministic score-based selection.
    """
    request = build_ai_request(
        config,
        "gwas_trait_matching",
        _review_payload(target, candidates),
        metadata={"role": target.role, "candidate_count": len(candidates)},
    )
    response = ai_client.generate(request)
    parsed = _response_json(response)
    if not isinstance(parsed, dict):
        return None

    match_status = str(parsed.get("match_status", "uncertain")).strip()
    if match_status not in VALID_AI_MATCH_STATUSES:
        return None

    accepted_candidates = _accepted_candidates(parsed, candidates, match_status)
    accepted_candidates, guardrail_rejected_ids = _filter_weak_ai_candidates(
        accepted_candidates,
        match_status,
    )
    if match_status == "selected" and not accepted_candidates:
        if not guardrail_rejected_ids:
            return None
        rejected_candidate_ids = _dedupe_strings(
            [
                *_string_list(parsed.get("rejected_candidate_ids")),
                *guardrail_rejected_ids,
            ]
        )
        return GWASTraitSelection(
            target=target,
            candidate=None,
            match_status="no_match",
            accepted_candidates=[],
            confidence=_optional_float(parsed.get("confidence")),
            reasoning_summary=_guardrail_reasoning_summary(
                _clean_optional_string(parsed.get("reasoning_summary"))
            ),
            preferred_reasoning_summary=None,
            rejected_candidate_ids=rejected_candidate_ids,
            retry_queries=_string_list(parsed.get("retry_queries")),
            selection_method="ai",
        )

    run_candidate = _preferred_candidate(parsed, candidates, accepted_candidates)
    if match_status == "selected" and run_candidate is None:
        return None

    return GWASTraitSelection(
        target=target,
        candidate=run_candidate,
        match_status=match_status,
        accepted_candidates=accepted_candidates,
        confidence=_optional_float(parsed.get("confidence")),
        reasoning_summary=_clean_optional_string(parsed.get("reasoning_summary")),
        preferred_reasoning_summary=_clean_optional_string(
            parsed.get("preferred_reasoning_summary")
        ),
        rejected_candidate_ids=_dedupe_strings(
            [
                *_string_list(parsed.get("rejected_candidate_ids")),
                *guardrail_rejected_ids,
            ]
        ),
        retry_queries=_string_list(parsed.get("retry_queries")),
        selection_method="ai",
    )


def _review_payload(
    target: TraitMatchTarget,
    candidates: list[GWASTraitCandidate],
) -> dict[str, Any]:
    return {
        "target": {
            "role": target.role,
            "entity_text": target.entity_text,
            "normalized_name": target.normalized_name,
            "ontology_source": target.ontology_source,
            "ontology_id": target.ontology_id,
            "evidence_text": target.evidence_text,
        },
        "candidates": [
            {
                "gwas_id": candidate.dataset.provider_dataset_id,
                "trait_name": candidate.dataset.trait_name,
                "population": candidate.dataset.population,
                "sample_size": candidate.dataset.sample_size,
                "case_count": candidate.dataset.case_count,
                "control_count": candidate.dataset.control_count,
                "genome_build": candidate.dataset.genome_build,
                "query": candidate.query,
                "score": candidate.score,
                "match_status": candidate.match_status,
                "reasons": candidate.reasons,
                "metadata": candidate.dataset.metadata,
            }
            for candidate in candidates
        ],
    }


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


def _accepted_candidates(
    parsed: dict[str, Any],
    candidates: list[GWASTraitCandidate],
    match_status: str,
) -> list[GWASTraitCandidate]:
    if match_status == "no_match":
        return []

    accepted_ids = _string_list(parsed.get("accepted_gwas_ids"))
    if not accepted_ids:
        selected_gwas_id = parsed.get("selected_gwas_id")
        accepted_ids = (
            [str(selected_gwas_id)] if selected_gwas_id not in (None, "") else []
        )

    candidates_by_id = {
        candidate.dataset.provider_dataset_id: candidate for candidate in candidates
    }
    accepted = []
    seen = set()
    for gwas_id in accepted_ids:
        if gwas_id in seen:
            continue
        candidate = candidates_by_id.get(gwas_id)
        if candidate is None:
            continue
        accepted.append(candidate)
        seen.add(gwas_id)
    return accepted


def _preferred_candidate(
    parsed: dict[str, Any],
    candidates: list[GWASTraitCandidate],
    accepted_candidates: list[GWASTraitCandidate],
) -> GWASTraitCandidate | None:
    if not accepted_candidates:
        return None

    preferred_gwas_id = _clean_optional_string(parsed.get("preferred_gwas_id"))
    if preferred_gwas_id is None:
        preferred_gwas_id = _clean_optional_string(parsed.get("selected_gwas_id"))

    if preferred_gwas_id is None:
        return accepted_candidates[0]

    accepted_ids = {
        candidate.dataset.provider_dataset_id for candidate in accepted_candidates
    }
    if accepted_ids and preferred_gwas_id not in accepted_ids:
        return accepted_candidates[0]

    candidates_by_id = {
        candidate.dataset.provider_dataset_id: candidate for candidate in candidates
    }
    return candidates_by_id.get(preferred_gwas_id)


def _filter_weak_ai_candidates(
    accepted_candidates: list[GWASTraitCandidate],
    match_status: str,
) -> tuple[list[GWASTraitCandidate], list[str]]:
    if match_status == "no_match":
        return [], []

    retained = []
    rejected_ids = []
    for candidate in accepted_candidates:
        if candidate.match_status == "candidate":
            retained.append(candidate)
        else:
            rejected_ids.append(candidate.dataset.provider_dataset_id)
    return retained, rejected_ids


def _guardrail_reasoning_summary(reasoning_summary: str | None) -> str:
    guardrail = (
        "AI-selected GWAS candidates were rejected because they were below the "
        "local candidate threshold."
    )
    if reasoning_summary:
        return f"{reasoning_summary} {guardrail}"
    return guardrail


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


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _dedupe_strings(values: list[str]) -> list[str]:
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result

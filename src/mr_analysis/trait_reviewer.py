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

    selected_candidate = _selected_candidate(parsed, candidates, match_status)
    if match_status == "selected" and selected_candidate is None:
        return None

    return GWASTraitSelection(
        target=target,
        candidate=selected_candidate,
        match_status=match_status,
        confidence=_optional_float(parsed.get("confidence")),
        reasoning_summary=_clean_optional_string(parsed.get("reasoning_summary")),
        rejected_candidate_ids=_string_list(parsed.get("rejected_candidate_ids")),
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


def _selected_candidate(
    parsed: dict[str, Any],
    candidates: list[GWASTraitCandidate],
    match_status: str,
) -> GWASTraitCandidate | None:
    selected_gwas_id = parsed.get("selected_gwas_id")
    if selected_gwas_id in (None, ""):
        return None

    selected_candidate = next(
        (
            candidate
            for candidate in candidates
            if candidate.dataset.provider_dataset_id == str(selected_gwas_id)
        ),
        None,
    )
    if match_status == "no_match":
        return None
    return selected_candidate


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

"""AI-assisted Gilda entity normalization."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from ai import build_ai_request, create_ai_client
from ai.clients import AIClient
from ai.models import AIResponse
from exposure_outcome.models import EntityNormalization, EntityNormalizationTarget

from . import gilda as gilda_method

TASK_TYPE = "entity_normalization_rerank"
NORMALIZER_NAME = "ai_gilda"
_GILDA_GROUND_INIT_LOCK = Lock()
_GILDA_GROUND_INITIALIZED = False


@dataclass
class NormalizationCandidate:
    """One ontology concept candidate available for AI review."""

    source: str
    matched_text: str | None
    normalized_name: str | None
    ontology_source: str | None
    ontology_id: str | None
    score: float | None
    index: int = 0
    source_id: int | None = None
    query_text: str | None = None


@dataclass(frozen=True)
class AIReviewDecision:
    """Parsed AI review output for one normalization attempt."""

    match_status: str
    selected_candidate_index: int | None
    retry_terms: list[str]
    reasoning_summary: str | None
    raw: dict[str, Any]


def normalize(
    targets: list[EntityNormalizationTarget],
    config: dict[str, Any] | None = None,
    *,
    ai_client: AIClient | None = None,
    ground_fn: Any | None = None,
) -> list[EntityNormalization]:
    """Normalize mentions by asking AI to review Gilda candidates."""
    normalization_config = config or {}
    gilda_config = gilda_method.selection_config_from_dict(
        _gilda_config(normalization_config)
    )
    direct_accept_score = float(
        normalization_config.get("direct_accept_score", 1.0)
    )
    max_retry_rounds = int(normalization_config.get("max_retry_rounds", 2))
    max_workers = _max_workers(normalization_config)
    runtime_config = _runtime_config(normalization_config)
    selected_ai_client = _ai_client(normalization_config, runtime_config, ai_client)
    selected_ground_fn = (
        ground_fn or normalization_config.get("_ground_fn") or _gilda_ground
    )
    normalizer_version = (
        gilda_config.normalizer_version or gilda_method._gilda_version()
    )

    if max_workers <= 1 or len(targets) <= 1:
        return [
            _normalize_target(
                target,
                config=normalization_config,
                gilda_config=gilda_config,
                direct_accept_score=direct_accept_score,
                max_retry_rounds=max_retry_rounds,
                normalizer_version=normalizer_version,
                runtime_config=runtime_config,
                ai_client=selected_ai_client,
                ground_fn=selected_ground_fn,
            )
            for target in targets
        ]

    def normalize_one(target: EntityNormalizationTarget) -> EntityNormalization:
        return _normalize_target(
            target,
            config=normalization_config,
            gilda_config=gilda_config,
            direct_accept_score=direct_accept_score,
            max_retry_rounds=max_retry_rounds,
            normalizer_version=normalizer_version,
            runtime_config=runtime_config,
            ai_client=selected_ai_client,
            ground_fn=selected_ground_fn,
        )

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        return list(executor.map(normalize_one, targets))


def _normalize_target(
    target: EntityNormalizationTarget,
    *,
    config: dict[str, Any],
    gilda_config: gilda_method.GildaSelectionConfig,
    direct_accept_score: float,
    max_retry_rounds: int,
    normalizer_version: str | None,
    runtime_config: dict[str, Any],
    ai_client: AIClient,
    ground_fn: Any,
) -> EntityNormalization:
    candidates: list[NormalizationCandidate] = []
    grounding_attempts: list[dict[str, Any]] = []
    review_history: list[dict[str, Any]] = []

    direct_candidate = _ground_terms(
        [target.entity.entity_text],
        target=target,
        ground_fn=ground_fn,
        gilda_config=gilda_config,
        candidates=candidates,
        grounding_attempts=grounding_attempts,
        round_label="initial",
    )
    _merge_previous_accepted_candidates(target, config, candidates)

    if (
        direct_candidate is not None
        and direct_candidate.score is not None
        and direct_candidate.score >= direct_accept_score
    ):
        return _accepted_normalization(
            target,
            direct_candidate,
            normalizer_version=normalizer_version,
            selection_method="gilda_direct",
            reasoning_summary=(
                f"Gilda score {direct_candidate.score:.4g} met "
                f"direct_accept_score {direct_accept_score:.4g}."
            ),
        )

    retry_round = 0
    while True:
        decision = _review_candidates(
            target,
            candidates,
            grounding_attempts=grounding_attempts,
            review_history=review_history,
            retry_round=retry_round,
            max_retry_rounds=max_retry_rounds,
            config=config,
            runtime_config=runtime_config,
            ai_client=ai_client,
        )
        review_history.append(_review_history_item(decision))

        selected_candidate = _selected_candidate(decision, candidates)
        if decision.match_status == "accepted" and selected_candidate is not None:
            return _accepted_normalization(
                target,
                selected_candidate,
                normalizer_version=normalizer_version,
                selection_method="ai_review",
                reasoning_summary=decision.reasoning_summary,
            )

        if retry_round >= max_retry_rounds or not decision.retry_terms:
            return _unresolved_normalization(
                target,
                candidates,
                normalizer_version=normalizer_version,
                reasoning_summary=decision.reasoning_summary,
            )

        retry_round += 1
        _ground_terms(
            decision.retry_terms,
            target=target,
            ground_fn=ground_fn,
            gilda_config=gilda_config,
            candidates=candidates,
            grounding_attempts=grounding_attempts,
            round_label=f"retry {retry_round}",
        )


def _ground_terms(
    query_terms: list[str],
    *,
    target: EntityNormalizationTarget,
    ground_fn: Any,
    gilda_config: gilda_method.GildaSelectionConfig,
    candidates: list[NormalizationCandidate],
    grounding_attempts: list[dict[str, Any]],
    round_label: str,
) -> NormalizationCandidate | None:
    selected_candidate = None
    for query_term in _dedupe_strings(query_terms):
        matches, matched_text = gilda_method.ground_entity_text(
            query_term,
            context=target.context_text,
            ground_fn=ground_fn,
            config=gilda_config,
        )
        attempt_candidate_indices = []
        for candidate in _candidates_from_gilda_matches(
            matches,
            matched_text=matched_text,
            query_text=query_term,
            config=gilda_config,
        ):
            stored_candidate = _add_candidate(candidates, candidate)
            attempt_candidate_indices.append(stored_candidate.index)

        selected_match = gilda_method.choose_match(matches, gilda_config)
        if selected_match is not None:
            selected_candidate = _add_candidate(
                candidates,
                _candidate_from_gilda_match(
                    selected_match,
                    matched_text=matched_text,
                    query_text=query_term,
                ),
            )

        grounding_attempts.append(
            {
                "round": round_label,
                "query_text": query_term,
                "matched_text": matched_text,
                "candidate_indices": attempt_candidate_indices,
                "candidate_count": len(attempt_candidate_indices),
            }
        )
    return selected_candidate


def _candidates_from_gilda_matches(
    matches: list[Any],
    *,
    matched_text: str,
    query_text: str,
    config: gilda_method.GildaSelectionConfig,
) -> list[NormalizationCandidate]:
    candidates = [
        _candidate_from_gilda_match(
            match,
            matched_text=matched_text,
            query_text=query_text,
        )
        for match in matches
        if match.score >= config.min_score
        and _namespace_allowed(match.term.db, config.allowed_namespaces)
    ]
    candidates.sort(
        key=lambda candidate: (
            candidate.score if candidate.score is not None else -1.0
        ),
        reverse=True,
    )
    return candidates


def _candidate_from_gilda_match(
    match: Any,
    *,
    matched_text: str,
    query_text: str,
) -> NormalizationCandidate:
    return NormalizationCandidate(
        source="gilda",
        matched_text=matched_text,
        normalized_name=match.term.entry_name,
        ontology_source=match.term.db,
        ontology_id=match.term.id,
        score=float(match.score),
        query_text=query_text,
    )


def _merge_previous_accepted_candidates(
    target: EntityNormalizationTarget,
    config: dict[str, Any],
    candidates: list[NormalizationCandidate],
) -> None:
    previous_by_text = config.get("_previous_accepted_by_text", {})
    if not isinstance(previous_by_text, dict):
        return

    key = target.entity.entity_text.strip().lower()
    previous_rows = previous_by_text.get(key, [])
    if not isinstance(previous_rows, list):
        return

    for row in previous_rows:
        if not isinstance(row, dict):
            continue
        _add_candidate(
            candidates,
            NormalizationCandidate(
                source="existing_result",
                matched_text=_clean_optional_string(row.get("matched_text")),
                normalized_name=_clean_optional_string(row.get("normalized_name")),
                ontology_source=_clean_optional_string(row.get("ontology_source")),
                ontology_id=_clean_optional_string(row.get("ontology_id")),
                score=_optional_float(row.get("score")),
                source_id=_optional_int(row.get("id")),
            ),
        )


def _review_candidates(
    target: EntityNormalizationTarget,
    candidates: list[NormalizationCandidate],
    *,
    grounding_attempts: list[dict[str, Any]],
    review_history: list[dict[str, Any]],
    retry_round: int,
    max_retry_rounds: int,
    config: dict[str, Any],
    runtime_config: dict[str, Any],
    ai_client: AIClient,
) -> AIReviewDecision:
    request = build_ai_request(
        runtime_config,
        TASK_TYPE,
        _review_payload(
            target,
            candidates,
            grounding_attempts=grounding_attempts,
            review_history=review_history,
            retry_round=retry_round,
            max_retry_rounds=max_retry_rounds,
        ),
        metadata={
            "entity_text": target.entity.entity_text,
            "candidate_count": len(candidates),
            "retry_round": retry_round,
        },
    )
    response = ai_client.generate(request)
    if response.status != "completed":
        return AIReviewDecision(
            match_status="unresolved",
            selected_candidate_index=None,
            retry_terms=[],
            reasoning_summary=(
                response.error_message
                or f"AI review ended with status {response.status}."
            ),
            raw={"response_status": response.status},
        )

    parsed = _response_json(response)
    if not isinstance(parsed, dict):
        return AIReviewDecision(
            match_status="unresolved",
            selected_candidate_index=None,
            retry_terms=[],
            reasoning_summary="AI review response was not valid JSON.",
            raw={},
        )

    match_status = str(parsed.get("match_status", "unresolved")).strip().lower()
    if match_status not in {"accepted", "unresolved"}:
        match_status = "unresolved"

    return AIReviewDecision(
        match_status=match_status,
        selected_candidate_index=_optional_int(parsed.get("selected_candidate_index")),
        retry_terms=_dedupe_strings(_string_list(parsed.get("retry_terms"))),
        reasoning_summary=_clean_optional_string(parsed.get("reasoning_summary")),
        raw=parsed,
    )


def _review_payload(
    target: EntityNormalizationTarget,
    candidates: list[NormalizationCandidate],
    *,
    grounding_attempts: list[dict[str, Any]],
    review_history: list[dict[str, Any]],
    retry_round: int,
    max_retry_rounds: int,
) -> dict[str, Any]:
    return {
        "mention": {
            "entity_text": target.entity.entity_text,
            "context_text": target.context_text,
            "literature_id": target.entity.text_unit.literature_id,
            "section_id": target.entity.text_unit.section_id,
        },
        "settings": {
            "allowed_match_statuses": ["accepted", "unresolved"],
            "retry_round": retry_round,
            "max_retry_rounds": max_retry_rounds,
        },
        "candidates": [_candidate_payload(candidate) for candidate in candidates],
        "grounding_attempts": grounding_attempts,
        "review_history": review_history,
    }


def _candidate_payload(candidate: NormalizationCandidate) -> dict[str, Any]:
    return {
        "candidate_index": candidate.index,
        "source": candidate.source,
        "source_id": candidate.source_id,
        "query_text": candidate.query_text,
        "matched_text": candidate.matched_text,
        "normalized_name": candidate.normalized_name,
        "ontology_source": candidate.ontology_source,
        "ontology_id": candidate.ontology_id,
        "score": candidate.score,
    }


def _accepted_normalization(
    target: EntityNormalizationTarget,
    candidate: NormalizationCandidate,
    *,
    normalizer_version: str | None,
    selection_method: str,
    reasoning_summary: str | None,
) -> EntityNormalization:
    return EntityNormalization(
        entity=target.entity,
        normalizer_name=NORMALIZER_NAME,
        normalizer_version=normalizer_version,
        matched_text=candidate.matched_text,
        normalized_name=candidate.normalized_name,
        ontology_source=candidate.ontology_source,
        ontology_id=candidate.ontology_id,
        score=candidate.score,
        match_status="accepted",
        selection_method=selection_method,
        reasoning_summary=reasoning_summary,
    )


def _unresolved_normalization(
    target: EntityNormalizationTarget,
    candidates: list[NormalizationCandidate],
    *,
    normalizer_version: str | None,
    reasoning_summary: str | None,
) -> EntityNormalization:
    candidate = candidates[0] if candidates else None
    return EntityNormalization(
        entity=target.entity,
        normalizer_name=NORMALIZER_NAME,
        normalizer_version=normalizer_version,
        matched_text=candidate.matched_text if candidate else None,
        normalized_name=None,
        ontology_source=None,
        ontology_id=None,
        score=candidate.score if candidate else None,
        match_status="unresolved",
        selection_method="ai_review",
        reasoning_summary=reasoning_summary,
    )


def _selected_candidate(
    decision: AIReviewDecision,
    candidates: list[NormalizationCandidate],
) -> NormalizationCandidate | None:
    if decision.selected_candidate_index is None:
        return None
    for candidate in candidates:
        if candidate.index == decision.selected_candidate_index:
            return candidate
    return None


def _review_history_item(decision: AIReviewDecision) -> dict[str, Any]:
    return {
        "match_status": decision.match_status,
        "selected_candidate_index": decision.selected_candidate_index,
        "retry_terms": decision.retry_terms,
        "reasoning_summary": decision.reasoning_summary,
    }


def _add_candidate(
    candidates: list[NormalizationCandidate],
    candidate: NormalizationCandidate,
) -> NormalizationCandidate:
    key = _candidate_key(candidate)
    for existing in candidates:
        if _candidate_key(existing) == key:
            return existing

    candidate.index = len(candidates) + 1
    candidates.append(candidate)
    return candidate


def _candidate_key(candidate: NormalizationCandidate) -> tuple[str, str, str]:
    if candidate.ontology_source or candidate.ontology_id:
        return (
            "concept",
            candidate.ontology_source or "",
            candidate.ontology_id or "",
        )
    return (
        "text",
        candidate.normalized_name or "",
        candidate.matched_text or "",
    )


def _gilda_config(config: dict[str, Any]) -> dict[str, Any]:
    nested_config = config.get("gilda")
    if isinstance(nested_config, dict):
        return nested_config
    return config


def _runtime_config(config: dict[str, Any]) -> dict[str, Any]:
    runtime_config = config.get("_runtime_config")
    if isinstance(runtime_config, dict):
        return runtime_config

    from pipeline_config import load_config

    project_root = config.get("_project_root")
    if isinstance(project_root, Path):
        return load_config(
            default_path=project_root / "config/default.yml",
            local_path=project_root / "config/local.yml",
        )
    return load_config()


def _max_workers(config: dict[str, Any]) -> int:
    try:
        configured = int(config.get("max_workers", 16))
    except (TypeError, ValueError):
        return 16
    return max(1, configured)


def _ai_client(
    config: dict[str, Any],
    runtime_config: dict[str, Any],
    ai_client: AIClient | None,
) -> AIClient:
    if ai_client is not None:
        return ai_client
    configured_client = config.get("_ai_client")
    if configured_client is not None:
        return configured_client
    return create_ai_client(runtime_config)


def _gilda_ground(text: str, context: str | None = None):
    from gilda import ground

    global _GILDA_GROUND_INITIALIZED
    if not _GILDA_GROUND_INITIALIZED:
        with _GILDA_GROUND_INIT_LOCK:
            if not _GILDA_GROUND_INITIALIZED:
                if context:
                    result = ground(text, context=context)
                else:
                    result = ground(text)
                _GILDA_GROUND_INITIALIZED = True
                return result

    if context:
        return ground(text, context=context)
    return ground(text)


def _response_json(response: AIResponse) -> dict[str, Any] | list[Any] | None:
    if response.parsed_json is not None:
        return response.parsed_json
    if not response.content:
        return None
    try:
        parsed = json.loads(response.content)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _namespace_allowed(namespace: str, allowed_namespaces: tuple[str, ...]) -> bool:
    return not allowed_namespaces or namespace in allowed_namespaces


def _dedupe_strings(values: list[str]) -> list[str]:
    deduped = []
    seen = set()
    for value in values:
        cleaned = value.strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            deduped.append(cleaned)
            seen.add(key)
    return deduped


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _clean_optional_string(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _optional_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

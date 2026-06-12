"""AI-backed exposure/outcome relation extraction."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai import build_ai_request, create_ai_client
from ai.clients import AIClient
from ai.models import AIResponse
from exposure_outcome.models import (
    ExtractedEntity,
    ExtractionResult,
    ExposureOutcomeRelation,
    RelationEvidence,
    TextUnit,
)

TASK_TYPE = "exposure_outcome_extraction"
DEFAULT_MAX_RELATIONS_PER_UNIT = 5
DEFAULT_MAX_TEXT_CHARS = 12000
DEFAULT_MAX_EVIDENCE_CHARS = 500
VALID_EFFECT_SIGNS = {"positive", "negative", "unknown"}
SENTENCE_RE = re.compile(r"[^.!?\n]+(?:[.!?]+|$)")
AI_RELATION_CONFIDENCE = 1.0


@dataclass(frozen=True)
class _Span:
    start: int
    end: int


def extract(
    text_units: list[TextUnit],
    config: dict[str, Any] | None = None,
) -> ExtractionResult:
    """Extract directional exposure -> outcome relations with configured AI."""
    extraction_config = config or {}
    runtime_config = _runtime_config(extraction_config)
    ai_client = _ai_client(extraction_config, runtime_config)
    max_relations_per_unit = int(
        extraction_config.get("max_relations_per_unit", DEFAULT_MAX_RELATIONS_PER_UNIT)
    )
    max_text_chars = int(
        extraction_config.get("max_text_chars", DEFAULT_MAX_TEXT_CHARS)
    )
    max_evidence_chars = int(
        extraction_config.get("max_evidence_chars", DEFAULT_MAX_EVIDENCE_CHARS)
    )

    result = ExtractionResult(run_id=None)
    entity_by_key: dict[tuple[str, int, int, str], ExtractedEntity] = {}
    relation_keys: set[tuple[str, int, int, int, int, int, int]] = set()
    diagnostics = _empty_diagnostics()

    for unit_index, unit in enumerate(text_units):
        if not unit.text.strip():
            continue
        diagnostics["text_unit_count"] += 1
        unit_diagnostics = _empty_unit_diagnostics(unit)

        payload = _payload_for_unit(
            unit,
            config=extraction_config,
            max_relations_per_unit=max_relations_per_unit,
            max_text_chars=max_text_chars,
            max_evidence_chars=max_evidence_chars,
        )
        request = build_ai_request(
            runtime_config,
            TASK_TYPE,
            payload,
            metadata={
                "label": unit.label,
                "literature_id": unit.literature_id,
                "section_id": unit.section_id,
            },
        )
        response = ai_client.generate(request)
        _raise_for_ai_error(response)

        relation_payloads = _relations_from_response(response)
        diagnostics["ai_returned_relations"] += len(relation_payloads)
        unit_diagnostics["ai_returned_relations"] = len(relation_payloads)

        considered_payloads = relation_payloads[:max_relations_per_unit]
        diagnostics["considered_relations"] += len(considered_payloads)
        unit_diagnostics["considered_relations"] = len(considered_payloads)

        for relation_payload in considered_payloads:
            filter_status = _append_relation_from_payload(
                result,
                unit_index=unit_index,
                unit=unit,
                relation_payload=relation_payload,
                max_evidence_chars=max_evidence_chars,
                entity_by_key=entity_by_key,
                relation_keys=relation_keys,
            )
            _record_filter_status(diagnostics, filter_status)
            _record_filter_status(unit_diagnostics, filter_status)

        diagnostics["units"].append(unit_diagnostics)

    result.diagnostics = diagnostics
    return result


def _payload_for_unit(
    unit: TextUnit,
    *,
    config: dict[str, Any],
    max_relations_per_unit: int,
    max_text_chars: int,
    max_evidence_chars: int,
) -> dict[str, Any]:
    extraction_settings: dict[str, Any] = {
        "max_relations_per_unit": max_relations_per_unit,
        "max_evidence_chars": max_evidence_chars,
    }
    if "use_default_terms" in config:
        extraction_settings["use_default_terms"] = bool(
            config.get("use_default_terms", False)
        )
    exposure_term_hints = _string_list(config.get("exposure_terms"))
    outcome_term_hints = _string_list(config.get("outcome_terms"))
    if exposure_term_hints:
        extraction_settings["exposure_term_hints"] = exposure_term_hints
    if outcome_term_hints:
        extraction_settings["outcome_term_hints"] = outcome_term_hints

    return {
        "text_unit": {
            "literature_id": unit.literature_id,
            "section_id": unit.section_id,
            "label": unit.label,
            "text": unit.text[:max_text_chars],
        },
        "extraction_settings": extraction_settings,
        "relation_policy": {
            "require_directional_relation": True,
            "skip_co_mentions_without_explicit_relation": True,
            "valid_effect_signs": sorted(VALID_EFFECT_SIGNS),
        },
    }


def _append_relation_from_payload(
    result: ExtractionResult,
    *,
    unit_index: int,
    unit: TextUnit,
    relation_payload: dict[str, Any],
    max_evidence_chars: int,
    entity_by_key: dict[tuple[str, int, int, str], ExtractedEntity],
    relation_keys: set[tuple[str, int, int, int, int, int, int]],
) -> str:
    exposure_text = _clean_text(relation_payload.get("exposure_text"))
    outcome_text = _clean_text(relation_payload.get("outcome_text"))
    evidence_text = _clean_text(relation_payload.get("evidence_text"))
    if not exposure_text or not outcome_text or not evidence_text:
        return "missing_required_text"

    selected_spans = _select_relation_spans(
        unit.text,
        exposure_text=exposure_text,
        outcome_text=outcome_text,
        evidence_text=evidence_text,
        max_evidence_chars=max_evidence_chars,
    )
    if selected_spans is None:
        return "missing_mentions_or_same_sentence_evidence"
    exposure_span, outcome_span, evidence_span = selected_spans

    relation_key = (
        _unit_key(unit_index, unit),
        exposure_span.start,
        exposure_span.end,
        outcome_span.start,
        outcome_span.end,
        evidence_span.start,
        evidence_span.end,
    )
    if relation_key in relation_keys:
        return "duplicate_relation"

    exposure = _entity_for_span(
        result,
        entity_by_key,
        unit_index=unit_index,
        unit=unit,
        span=exposure_span,
        confidence=AI_RELATION_CONFIDENCE,
    )
    outcome = _entity_for_span(
        result,
        entity_by_key,
        unit_index=unit_index,
        unit=unit,
        span=outcome_span,
        confidence=AI_RELATION_CONFIDENCE,
    )
    if exposure.entity_text.casefold() == outcome.entity_text.casefold():
        return "same_exposure_outcome_text"

    relation = ExposureOutcomeRelation(
        exposure=exposure,
        outcome=outcome,
        confidence=AI_RELATION_CONFIDENCE,
        effect_sign=_effect_sign(relation_payload.get("effect_sign")),
    )
    evidence = RelationEvidence(
        relation=relation,
        text_unit=unit,
        evidence_text=unit.text[evidence_span.start : evidence_span.end].strip(),
        start_offset=evidence_span.start,
        end_offset=evidence_span.end,
    )

    relation_keys.add(relation_key)
    result.relations.append(relation)
    result.evidence.append(evidence)
    return "accepted"


def _entity_for_span(
    result: ExtractionResult,
    entity_by_key: dict[tuple[str, int, int, str], ExtractedEntity],
    *,
    unit_index: int,
    unit: TextUnit,
    span: _Span,
    confidence: float,
) -> ExtractedEntity:
    source_text = unit.text[span.start : span.end]
    key = (
        _unit_key(unit_index, unit),
        span.start,
        span.end,
        source_text.casefold(),
    )
    if key not in entity_by_key:
        entity_by_key[key] = ExtractedEntity(
            entity_text=source_text,
            start_offset=span.start,
            end_offset=span.end,
            confidence=confidence,
            text_unit=unit,
        )
        result.entities.append(entity_by_key[key])
    return entity_by_key[key]


def _relations_from_response(response: AIResponse) -> list[dict[str, Any]]:
    parsed = response.parsed_json
    if parsed is None:
        parsed = _parse_json(response.content)

    relations: Any
    if isinstance(parsed, dict):
        relations = parsed.get("relations", [])
    elif isinstance(parsed, list):
        relations = parsed
    else:
        relations = []

    return [relation for relation in relations if isinstance(relation, dict)]


def _empty_diagnostics() -> dict[str, Any]:
    return {
        "method": "ai",
        "text_unit_count": 0,
        "ai_returned_relations": 0,
        "considered_relations": 0,
        "accepted_relations": 0,
        "filtered_relations": 0,
        "filter_reasons": {},
        "units": [],
    }


def _empty_unit_diagnostics(unit: TextUnit) -> dict[str, Any]:
    return {
        "label": unit.label,
        "text_chars": len(unit.text),
        "ai_returned_relations": 0,
        "considered_relations": 0,
        "accepted_relations": 0,
        "filtered_relations": 0,
        "filter_reasons": {},
    }


def _record_filter_status(diagnostics: dict[str, Any], status: str) -> None:
    if status == "accepted":
        diagnostics["accepted_relations"] += 1
        return

    diagnostics["filtered_relations"] += 1
    filter_reasons = diagnostics["filter_reasons"]
    filter_reasons[status] = filter_reasons.get(status, 0) + 1


def _raise_for_ai_error(response: AIResponse) -> None:
    if response.status == "completed":
        return
    detail = response.error_message or f"AI call ended with status {response.status}"
    raise RuntimeError(f"AI exposure/outcome extraction failed: {detail}")


def _select_relation_spans(
    text: str,
    *,
    exposure_text: str,
    outcome_text: str,
    evidence_text: str,
    max_evidence_chars: int,
) -> tuple[_Span, _Span, _Span] | None:
    exposure_spans = _find_all_text_spans(text, exposure_text)
    outcome_spans = _find_all_text_spans(text, outcome_text)
    if not exposure_spans or not outcome_spans:
        return None

    evidence_hint_span = _find_text_span(text, evidence_text)
    candidates: list[tuple[int, int, int, int, int, int, int, _Span, _Span, _Span]] = []
    for exposure_span in exposure_spans:
        for outcome_span in outcome_spans:
            if exposure_span == outcome_span:
                continue
            evidence_span = _compact_evidence_span(
                text,
                exposure_span,
                outcome_span,
                max_evidence_chars,
            )
            if evidence_span is None:
                continue
            candidates.append(
                (
                    _hint_penalty(evidence_span, evidence_hint_span),
                    _same_sentence_penalty(text, exposure_span, outcome_span),
                    _span_gap(exposure_span, outcome_span),
                    evidence_span.end - evidence_span.start,
                    exposure_span.start,
                    outcome_span.start,
                    len(candidates),
                    exposure_span,
                    outcome_span,
                    evidence_span,
                )
            )

    if not candidates:
        return None

    *_, exposure_span, outcome_span, evidence_span = min(candidates)
    return exposure_span, outcome_span, evidence_span


def _find_text_span(text: str, needle: str) -> _Span | None:
    if not needle:
        return None

    start = text.find(needle)
    if start >= 0:
        return _Span(start=start, end=start + len(needle))

    start = text.casefold().find(needle.casefold())
    if start >= 0:
        return _Span(start=start, end=start + len(needle))

    return None


def _find_all_text_spans(text: str, needle: str) -> list[_Span]:
    if not needle:
        return []

    spans = []
    folded_text = text.casefold()
    folded_needle = needle.casefold()
    start = 0
    while True:
        match_start = folded_text.find(folded_needle, start)
        if match_start < 0:
            break
        spans.append(_Span(start=match_start, end=match_start + len(needle)))
        start = match_start + max(1, len(needle))
    return spans


def _compact_evidence_span(
    text: str,
    exposure_span: _Span,
    outcome_span: _Span,
    max_evidence_chars: int,
) -> _Span | None:
    start = min(exposure_span.start, outcome_span.start)
    end = max(exposure_span.end, outcome_span.end)
    if start >= end:
        return None

    sentence_span = _sentence_span_containing(text, start, end)
    if sentence_span is None:
        return None
    if sentence_span.end - sentence_span.start > max_evidence_chars:
        return None
    return sentence_span


def _sentence_span_containing(text: str, start: int, end: int) -> _Span | None:
    for sentence in SENTENCE_RE.finditer(text):
        if sentence.start() <= start and end <= sentence.end():
            return _trim_span(text, _Span(sentence.start(), sentence.end()))
    return None


def _trim_span(text: str, span: _Span) -> _Span:
    start = span.start
    end = span.end
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return _Span(start=start, end=end)


def _span_gap(left: _Span, right: _Span) -> int:
    if left.end <= right.start:
        return right.start - left.end
    if right.end <= left.start:
        return left.start - right.end
    return 0


def _hint_penalty(evidence_span: _Span, evidence_hint_span: _Span | None) -> int:
    if evidence_hint_span is None:
        return 0
    if evidence_span.end <= evidence_hint_span.start:
        return 1
    if evidence_hint_span.end <= evidence_span.start:
        return 1
    return 0


def _same_sentence_penalty(
    text: str,
    exposure_span: _Span,
    outcome_span: _Span,
) -> int:
    start = min(exposure_span.start, outcome_span.start)
    end = max(exposure_span.end, outcome_span.end)
    return 0 if _sentence_span_containing(text, start, end) is not None else 1


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _effect_sign(value: Any) -> str:
    effect_sign = str(value or "unknown").strip().lower()
    return effect_sign if effect_sign in VALID_EFFECT_SIGNS else "unknown"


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


def _ai_client(config: dict[str, Any], runtime_config: dict[str, Any]) -> AIClient:
    configured_client = config.get("_ai_client")
    if configured_client is not None:
        return configured_client
    return create_ai_client(runtime_config)


def _parse_json(content: str) -> dict[str, Any] | list[Any] | None:
    if not content:
        return None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, (dict, list)) else None


def _unit_key(unit_index: int, unit: TextUnit) -> str:
    if unit.section_id is not None:
        return f"section:{unit.section_id}"
    if unit.literature_id is not None:
        return f"literature:{unit.literature_id}:{unit_index}"
    return f"transient:{unit_index}"

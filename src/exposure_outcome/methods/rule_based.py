"""Rule-based exposure/outcome relation extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from exposure_outcome.models import (
    ExtractedEntity,
    ExtractionResult,
    ExposureOutcomeRelation,
    RelationEvidence,
    TextUnit,
)

DEFAULT_MIN_CONFIDENCE = 0.5
ENTITY_CONFIDENCE = 0.75
SENTENCE_RE = re.compile(r"[^.!?\n]+(?:[.!?]+|$)")

DEFAULT_EXPOSURE_TERMS = (
    "air pollution",
    "alcohol consumption",
    "bile acids",
    "coffee consumption",
    "gut microbes",
    "gut microbiota",
    "high ldl cholesterol",
    "indole derivatives",
    "lactobacillus fermentum gr-3",
    "lactobacillus gasseri pa-3",
    "lactobacillus johnsonii yh1136",
    "ldl cholesterol",
    "prebiotic interventions",
    "probiotic and prebiotic interventions",
    "probiotic interventions",
    "short-chain fatty acids",
    "smoking",
)

DEFAULT_OUTCOME_TERMS = (
    "asthma risk",
    "blood pressure",
    "coronary artery disease",
    "fatigue",
    "gout",
    "host pathways",
    "hyperuricemia",
    "lung cancer",
    "lung cancer risk",
    "metabolic enzyme activity",
    "purine substrates",
    "uric acid dysregulation",
    "uric acid excretion",
    "uric acid nephropathy",
    "uric acid production",
    "uric acid transporters",
    "uric-acid-related metabolic diseases",
)


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class _Candidate:
    start: int
    end: int
    text: str
    normalized: str


@dataclass(frozen=True)
class _Trigger:
    start: int
    end: int
    label: str
    confidence: float
    effect_sign: str


TRIGGER_PATTERNS: tuple[tuple[str, re.Pattern[str], float, str], ...] = (
    ("arrow", re.compile(r"->"), 0.95, "positive"),
    (
        "cause",
        re.compile(
            r"\b(?:causes?|caused|contributes?\s+to|leads?\s+to)\b",
            re.IGNORECASE,
        ),
        0.85,
        "positive",
    ),
    (
        "increase",
        re.compile(
            r"\b(?:increases?|increased|raises?|raised|elevates?|elevated)\b",
            re.IGNORECASE,
        ),
        0.8,
        "positive",
    ),
    (
        "decrease",
        re.compile(
            r"\b(?:decreases?|decreased|reduces?|reduced|lowers?|lowered)\b",
            re.IGNORECASE,
        ),
        0.8,
        "negative",
    ),
    (
        "improve",
        re.compile(
            r"\b(?:improves?|improved|ameliorates?|ameliorated)\b",
            re.IGNORECASE,
        ),
        0.8,
        "negative",
    ),
    (
        "regulate",
        re.compile(
            r"\b(?:modulates?|modulated|regulates?|regulated|degrades?|degraded)\b",
            re.IGNORECASE,
        ),
        0.75,
        "unknown",
    ),
    (
        "role",
        re.compile(
            r"\b(?:plays?|played)\s+(?:a|an)?\s*[^.;:]{0,80}?\s+role\s+in\b",
            re.IGNORECASE,
        ),
        0.7,
        "unknown",
    ),
    (
        "positive_association",
        re.compile(
            r"\b(?:is|are|was|were)\s+positively\s+associated\s+with\b",
            re.IGNORECASE,
        ),
        0.7,
        "positive",
    ),
    (
        "negative_association",
        re.compile(
            r"\b(?:is|are|was|were)\s+negatively\s+associated\s+with\b",
            re.IGNORECASE,
        ),
        0.7,
        "negative",
    ),
    (
        "association",
        re.compile(
            r"\b(?:is|are|was|were)\s+associated\s+with\b",
            re.IGNORECASE,
        ),
        0.65,
        "unknown",
    ),
    (
        "affect",
        re.compile(r"\b(?:affects?|affected)\b", re.IGNORECASE),
        0.65,
        "unknown",
    ),
)


def extract(text_units: list[TextUnit], config: dict[str, Any] | None = None) -> ExtractionResult:
    """Extract explicit directional exposure -> outcome statements with baseline rules."""
    extraction_config = config or {}
    result = ExtractionResult(run_id=None)
    min_confidence = float(extraction_config.get("min_confidence", DEFAULT_MIN_CONFIDENCE))
    exposure_patterns = _compile_term_patterns(
        _configured_terms(extraction_config, "exposure_terms", DEFAULT_EXPOSURE_TERMS)
    )
    outcome_patterns = _compile_term_patterns(
        _configured_terms(extraction_config, "outcome_terms", DEFAULT_OUTCOME_TERMS)
    )
    entity_by_key: dict[tuple[str, int, int, str], ExtractedEntity] = {}
    relation_keys: set[tuple[str, int, int, int, int]] = set()

    for unit_index, unit in enumerate(text_units):
        if not unit.text.strip():
            continue

        unit_key = _unit_key(unit_index, unit)
        for sentence in _sentence_spans(unit.text):
            exposures = _find_candidates(sentence, exposure_patterns)
            outcomes = _find_candidates(sentence, outcome_patterns)
            if not exposures or not outcomes:
                continue

            triggers = _find_triggers(sentence)
            if not triggers:
                continue

            for trigger in triggers:
                if trigger.confidence < min_confidence:
                    continue

                for exposure_candidate, outcome_candidate in _directional_pairs(exposures, outcomes, trigger):
                    if exposure_candidate.normalized == outcome_candidate.normalized:
                        continue

                    relation_key = (
                        unit_key,
                        exposure_candidate.start,
                        exposure_candidate.end,
                        outcome_candidate.start,
                        outcome_candidate.end,
                    )
                    if relation_key in relation_keys:
                        continue

                    exposure = _entity_for_candidate(
                        result,
                        entity_by_key,
                        unit_key,
                        unit,
                        exposure_candidate,
                    )
                    outcome = _entity_for_candidate(
                        result,
                        entity_by_key,
                        unit_key,
                        unit,
                        outcome_candidate,
                    )
                    relation = ExposureOutcomeRelation(
                        exposure=exposure,
                        outcome=outcome,
                        confidence=trigger.confidence,
                        effect_sign=trigger.effect_sign,
                    )
                    evidence = RelationEvidence(
                        relation=relation,
                        text_unit=unit,
                        evidence_text=sentence.text,
                        start_offset=sentence.start,
                        end_offset=sentence.end,
                    )

                    relation_keys.add(relation_key)
                    result.relations.append(relation)
                    result.evidence.append(evidence)

    return result


def _configured_terms(
    config: dict[str, Any],
    key: str,
    default_terms: tuple[str, ...],
) -> tuple[str, ...]:
    configured_terms = config.get(key)
    if configured_terms is None:
        return default_terms

    if isinstance(configured_terms, str):
        configured_terms = [configured_terms]

    custom_terms = tuple(str(term).strip() for term in configured_terms if str(term).strip())
    if config.get("use_default_terms", True):
        return (*default_terms, *custom_terms)
    return custom_terms


def _compile_term_patterns(terms: tuple[str, ...]) -> tuple[tuple[str, re.Pattern[str]], ...]:
    patterns = []
    seen_terms = set()
    for term in terms:
        normalized = _normalize(term)
        if not normalized or normalized in seen_terms:
            continue

        seen_terms.add(normalized)
        term_tokens = re.split(r"\s+", term.strip())
        term_pattern = r"\s+".join(re.escape(token) for token in term_tokens)
        patterns.append(
            (
                normalized,
                re.compile(rf"(?<![A-Za-z0-9]){term_pattern}(?![A-Za-z0-9])", re.IGNORECASE),
            )
        )

    return tuple(patterns)


def _sentence_spans(text: str) -> list[_Span]:
    spans = []
    for match in SENTENCE_RE.finditer(text):
        start, end = _trim_range(text, match.start(), match.end())
        if start < end:
            spans.append(_Span(start=start, end=end, text=text[start:end]))
    return spans


def _trim_range(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _find_candidates(
    sentence: _Span,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
) -> list[_Candidate]:
    candidates = []
    for _, pattern in patterns:
        for match in pattern.finditer(sentence.text):
            start = sentence.start + match.start()
            end = sentence.start + match.end()
            text = match.group(0)
            candidates.append(_Candidate(start=start, end=end, text=text, normalized=_normalize(text)))

    return _dedupe_overlapping_candidates(candidates)


def _dedupe_overlapping_candidates(candidates: list[_Candidate]) -> list[_Candidate]:
    selected = []
    for candidate in sorted(candidates, key=lambda item: (-(item.end - item.start), item.start)):
        if any(_overlaps(candidate, existing) for existing in selected):
            continue
        selected.append(candidate)

    return sorted(selected, key=lambda item: item.start)


def _overlaps(first: _Candidate, second: _Candidate) -> bool:
    return first.start < second.end and second.start < first.end


def _find_triggers(sentence: _Span) -> list[_Trigger]:
    triggers = []
    for label, pattern, confidence, effect_sign in TRIGGER_PATTERNS:
        for match in pattern.finditer(sentence.text):
            triggers.append(
                _Trigger(
                    start=sentence.start + match.start(),
                    end=sentence.start + match.end(),
                    label=label,
                    confidence=confidence,
                    effect_sign=effect_sign,
                )
            )

    return sorted(triggers, key=lambda trigger: (trigger.start, trigger.end))


def _directional_pairs(
    exposures: list[_Candidate],
    outcomes: list[_Candidate],
    trigger: _Trigger,
) -> list[tuple[_Candidate, _Candidate]]:
    exposure_candidates = [candidate for candidate in exposures if candidate.end <= trigger.start]
    outcome_candidates = [candidate for candidate in outcomes if candidate.start >= trigger.end]
    return [(exposure, outcome) for exposure in exposure_candidates for outcome in outcome_candidates]


def _entity_for_candidate(
    result: ExtractionResult,
    entity_by_key: dict[tuple[str, int, int, str], ExtractedEntity],
    unit_key: str,
    unit: TextUnit,
    candidate: _Candidate,
) -> ExtractedEntity:
    entity_key = (unit_key, candidate.start, candidate.end, candidate.normalized)
    entity = entity_by_key.get(entity_key)
    if entity is not None:
        return entity

    entity = ExtractedEntity(
        entity_text=candidate.text,
        normalized_name=candidate.normalized,
        ontology_id=None,
        ontology_source=None,
        start_offset=candidate.start,
        end_offset=candidate.end,
        confidence=ENTITY_CONFIDENCE,
        text_unit=unit,
    )
    entity_by_key[entity_key] = entity
    result.entities.append(entity)
    return entity


def _unit_key(unit_index: int, unit: TextUnit) -> str:
    if unit.section_id is not None:
        return f"section:{unit.section_id}"
    return f"transient:{unit_index}"


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())

"""Domain models for exposure/outcome extraction."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ExtractionRun:
    """Metadata for one persisted extraction run."""

    id: int
    config_id: int
    status: str
    started_at: str
    finished_at: str | None
    record_count: int


@dataclass(frozen=True)
class NormalizationRun:
    """Metadata for one persisted entity normalization run."""

    id: int
    extraction_run_id: int | None
    method_type: str
    normalizer_name: str
    normalizer_version: str | None
    status: str
    started_at: str
    finished_at: str | None
    entity_count: int


@dataclass(frozen=True)
class TextUnit:
    """A text span used as extraction input."""

    literature_id: int | None
    section_id: int | None
    label: str
    text: str


@dataclass
class ExtractedEntity:
    """A role-bearing mention found in extraction text."""

    entity_text: str
    start_offset: int
    end_offset: int
    confidence: float
    text_unit: TextUnit
    id: int | None = None


@dataclass
class EntityNormalization:
    """A normalizer result for one extracted entity mention."""

    entity: ExtractedEntity
    normalizer_name: str
    normalizer_version: str | None
    matched_text: str | None
    normalized_name: str | None
    ontology_source: str | None
    ontology_id: str | None
    score: float | None
    match_status: str
    selection_method: str | None = None
    reasoning_summary: str | None = None
    id: int | None = None


@dataclass(frozen=True)
class EntityNormalizationTarget:
    """An extracted entity plus local text context for normalization."""

    entity: ExtractedEntity
    context_text: str | None


@dataclass
class ExposureOutcomeRelation:
    """A directional exposure -> outcome candidate."""

    exposure: ExtractedEntity
    outcome: ExtractedEntity
    confidence: float
    effect_sign: str = "unknown"
    status: str = "candidate"
    id: int | None = None


@dataclass
class RelationEvidence:
    """Evidence span supporting a directional candidate relation."""

    relation: ExposureOutcomeRelation
    text_unit: TextUnit
    evidence_text: str
    start_offset: int
    end_offset: int
    id: int | None = None


@dataclass
class ExtractionResult:
    """Extraction output for one persisted or transient run."""

    run_id: int | None
    entities: list[ExtractedEntity] = field(default_factory=list)
    normalizations: list[EntityNormalization] = field(default_factory=list)
    relations: list[ExposureOutcomeRelation] = field(default_factory=list)
    evidence: list[RelationEvidence] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    status: str = "completed"

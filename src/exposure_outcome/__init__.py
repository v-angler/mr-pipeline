"""Exposure/outcome relation extraction workflow."""

from .extraction import extract_exposure_outcome_relations
from .normalization import normalize_extracted_entities
from .models import (
    EntityNormalization,
    EntityNormalizationTarget,
    ExtractedEntity,
    ExtractionResult,
    ExtractionRun,
    ExposureOutcomeRelation,
    NormalizationRun,
    RelationEvidence,
    TextUnit,
)

__all__ = [
    "EntityNormalization",
    "EntityNormalizationTarget",
    "ExtractedEntity",
    "ExtractionResult",
    "ExtractionRun",
    "ExposureOutcomeRelation",
    "NormalizationRun",
    "RelationEvidence",
    "TextUnit",
    "extract_exposure_outcome_relations",
    "normalize_extracted_entities",
]

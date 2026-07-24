"""Domain models for Mendelian randomization analysis."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

MRRunStatus = Literal["created", "running", "completed", "failed", "cancelled"]
GWASSelectionRole = Literal["exposure", "outcome"]


@dataclass
class GWASDataset:
    """A GWAS dataset candidate returned by OpenGWAS or another provider."""

    provider: str
    provider_dataset_id: str
    trait_name: str
    population: str | None = None
    sample_size: int | None = None
    case_count: int | None = None
    control_count: int | None = None
    genome_build: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    retrieved_at: str | None = None
    id: int | None = None


@dataclass(frozen=True)
class MRRun:
    """Metadata for one MR analysis run."""

    id: int
    relation_id: int | None
    status: str
    failure_reason: str | None
    failure_message: str | None
    config: dict[str, Any]
    started_at: str
    finished_at: str | None
    instrument_count: int
    harmonized_snp_count: int


@dataclass
class MRGWASDatasetSelection:
    """Selected GWAS dataset for either the exposure or outcome side of one run."""

    mr_run_id: int
    gwas_dataset_id: int
    role: GWASSelectionRole
    match_status: str
    confidence: float | None = None
    entity_normalization_id: int | None = None
    query: dict[str, Any] = field(default_factory=dict)
    ai_reasoning_summary: str | None = None
    id: int | None = None


@dataclass
class GWASSNPAssociation:
    """One SNP-trait summary association returned by a GWAS provider."""

    provider_dataset_id: str
    snp: str
    effect_allele: str
    other_allele: str
    beta: float
    standard_error: float
    p_value: float
    effect_allele_frequency: float | None = None
    chromosome: str | None = None
    position: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class MRInstrument:
    """One exposure-side genetic instrument used by an MR run."""

    mr_run_id: int
    snp: str
    effect_allele: str
    other_allele: str
    beta: float
    standard_error: float
    p_value: float
    effect_allele_frequency: float | None = None
    clumping_status: str = "not_clumped"
    id: int | None = None


@dataclass
class MRHarmonizedSNP:
    """One SNP after exposure and outcome associations have been harmonized."""

    mr_run_id: int
    snp: str
    exposure_beta: float
    exposure_standard_error: float
    outcome_beta: float
    outcome_standard_error: float
    effect_allele: str
    other_allele: str
    harmonization_status: str
    exposure_effect_allele_frequency: float | None = None
    outcome_effect_allele_frequency: float | None = None
    remove_reason: str | None = None
    id: int | None = None


@dataclass
class MRResult:
    """A method-specific MR estimate and diagnostics summary."""

    mr_run_id: int
    method_name: str
    estimate: float
    standard_error: float
    p_value: float
    snp_count: int
    diagnostics: dict[str, Any] = field(default_factory=dict)
    id: int | None = None


@dataclass
class MRSensitivityResult:
    """One persisted run-level or SNP-level sensitivity result."""

    mr_run_id: int
    analysis_type: str
    snp: str | None = None
    estimate: float | None = None
    standard_error: float | None = None
    p_value: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    id: int | None = None

"""Domain models for post-MR evidence context classification."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EvidenceContextCheckStatus(str, Enum):
    """Execution state for one evidence-context check."""

    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NOT_APPLICABLE_NO_MR_RESULT = "not_applicable_no_mr_result"


class EvidenceComparisonStatus(str, Enum):
    """Comparison between the current MR and one external evidence family."""

    NOT_FOUND_BY_CURRENT_SEARCH = "not_found_by_current_search"
    CONSISTENT = "consistent"
    CONFLICTING = "conflicting"
    MIXED = "mixed"
    INCONCLUSIVE = "inconclusive"
    NOT_COMPARABLE = "not_comparable"
    UNCERTAIN = "uncertain"


class SourceObservationAlignment(str, Enum):
    """Alignment between the current MR and its source observational claim."""

    ALIGNED = "aligned"
    CONFLICTING = "conflicting"
    MIXED = "mixed"
    UNAVAILABLE = "unavailable"
    UNCERTAIN = "uncertain"


class InterpretationCategory(str, Enum):
    """Overall post-MR interpretation derived from independent dimensions."""

    SUPPORTS_EXISTING_EVIDENCE = "supports_existing_evidence"
    CONFLICTS_WITH_EXISTING_EVIDENCE = "conflicts_with_existing_evidence"
    EXTENDS_EXISTING_EVIDENCE = "extends_existing_evidence"
    NULL_OR_INCONCLUSIVE = "null_or_inconclusive"
    INSUFFICIENT_CONTEXT = "insufficient_context"
    UNAVAILABLE = "unavailable"


class EvidenceType(str, Enum):
    """Evidence design represented by one literature record."""

    PRIOR_MR = "prior_mr"
    REVERSE_MR = "reverse_mr"
    BIDIRECTIONAL_MR = "bidirectional_mr"
    RANDOMIZED_CONTROLLED_TRIAL = "randomized_controlled_trial"
    SYSTEMATIC_REVIEW = "systematic_review"
    META_ANALYSIS = "meta_analysis"
    OBSERVATIONAL_STUDY = "observational_study"
    MECHANISTIC_STUDY = "mechanistic_study"
    OTHER = "other"
    UNCERTAIN = "uncertain"


class StudyDirection(str, Enum):
    """Causal or associational direction evaluated by a study."""

    EXPOSURE_TO_OUTCOME = "exposure_to_outcome"
    OUTCOME_TO_EXPOSURE = "outcome_to_exposure"
    BIDIRECTIONAL = "bidirectional"
    NOT_APPLICABLE = "not_applicable"
    UNCERTAIN = "uncertain"


class ReportedResult(str, Enum):
    """Direction and conclusiveness of an article's reported result."""

    POSITIVE_ASSOCIATION = "positive_association"
    NEGATIVE_ASSOCIATION = "negative_association"
    NULL = "null"
    MIXED = "mixed"
    INCONCLUSIVE = "inconclusive"
    UNCERTAIN = "uncertain"


class EvidenceRelevance(str, Enum):
    """Whether an article addresses the current exposure-outcome question."""

    RELEVANT = "relevant"
    IRRELEVANT = "irrelevant"
    UNCERTAIN = "uncertain"


class EvidenceComparability(str, Enum):
    """Whether an article can be compared with the current MR run."""

    COMPARABLE = "comparable"
    PARTIALLY_COMPARABLE = "partially_comparable"
    NOT_COMPARABLE = "not_comparable"
    UNCERTAIN = "uncertain"


@dataclass
class MREvidenceContextCheck:
    """One post-MR evidence-context evaluation."""

    mr_run_id: int
    status: EvidenceContextCheckStatus = EvidenceContextCheckStatus.CREATED
    prior_mr_status: EvidenceComparisonStatus | None = None
    rct_status: EvidenceComparisonStatus | None = None
    source_observation_alignment: SourceObservationAlignment | None = None
    interpretation_category: InterpretationCategory | None = None
    interpretation_summary: str | None = None
    queries: list[dict[str, Any]] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)
    failure_message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    id: int | None = None


@dataclass
class MREvidenceContextItem:
    """Classification of one literature record within an evidence check."""

    check_id: int
    literature_id: int
    evidence_type: EvidenceType = EvidenceType.UNCERTAIN
    study_direction: StudyDirection = StudyDirection.UNCERTAIN
    reported_result: ReportedResult = ReportedResult.UNCERTAIN
    relevance: EvidenceRelevance = EvidenceRelevance.UNCERTAIN
    comparability: EvidenceComparability = EvidenceComparability.UNCERTAIN
    rationale: str | None = None
    supporting_excerpt: str | None = None
    created_at: str | None = None
    id: int | None = None


@dataclass(frozen=True)
class MREvidenceContextDetail:
    """One evidence-context check and all literature classifications it contains."""

    check: MREvidenceContextCheck
    items: list[MREvidenceContextItem]

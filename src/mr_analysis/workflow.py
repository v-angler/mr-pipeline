"""Minimal workflow entry points for MR analysis."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .database import (
    create_mr_run,
    initialize_mr_schema,
    store_gwas_dataset_selection,
    upsert_gwas_dataset,
)
from .models import MRGWASDatasetSelection
from .trait_matching import (
    GWASTraitCandidate,
    TraitMatchTarget,
    TraitSearchClient,
    find_gwas_trait_candidates,
    generate_trait_queries,
)


@dataclass
class MRWorkflowTraitMatch:
    """GWAS trait candidates for one exposure or outcome target."""

    target: TraitMatchTarget
    queries: list[str]
    candidates: list[GWASTraitCandidate] = field(default_factory=list)

    @property
    def selected_candidate(self) -> GWASTraitCandidate | None:
        """Return the current best candidate, if one exists."""
        return self.candidates[0] if self.candidates else None


@dataclass
class MRWorkflowResult:
    """Result from the current minimal MR workflow stage."""

    exposure: MRWorkflowTraitMatch
    outcome: MRWorkflowTraitMatch
    status: str
    relation_id: int | None = None
    mr_run_id: int | None = None
    config: dict[str, Any] = field(default_factory=dict)


def run_mr_analysis(
    *,
    exposure: TraitMatchTarget,
    outcome: TraitMatchTarget,
    search_client: TraitSearchClient,
    relation_id: int | None = None,
    connection: sqlite3.Connection | None = None,
    config: dict[str, Any] | None = None,
    max_candidates: int = 20,
    max_results_per_query: int | None = None,
    population: str | None = None,
    use_cache: bool = True,
    persist: bool = False,
) -> MRWorkflowResult:
    """Run the minimal MR workflow through GWAS trait matching.

    This is intentionally limited to the first MR stage: generate trait search
    queries, search candidate GWAS datasets, and optionally persist the current
    top dataset for each role. Instrument selection, harmonization, and MR
    methods are handled by later workflow stages.
    """
    if persist and connection is None:
        raise ValueError("connection is required when persist=True")
    if persist and relation_id is None:
        raise ValueError("relation_id is required when persist=True")

    runtime_config = dict(config or {})
    if population is None:
        population = runtime_config.get("gwas", {}).get("population")

    exposure_match = _match_trait(
        exposure,
        search_client,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
    )
    outcome_match = _match_trait(
        outcome,
        search_client,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
    )

    status = (
        "trait_candidates_found"
        if exposure_match.candidates and outcome_match.candidates
        else "missing_trait_candidates"
    )
    result = MRWorkflowResult(
        relation_id=relation_id,
        exposure=exposure_match,
        outcome=outcome_match,
        status=status,
        config=runtime_config,
    )

    if persist:
        assert connection is not None
        assert relation_id is not None
        initialize_mr_schema(connection)
        result.mr_run_id = create_mr_run(
            connection,
            relation_id=relation_id,
            config=_mr_run_config(
                runtime_config,
                max_candidates=max_candidates,
                max_results_per_query=max_results_per_query,
                population=population,
                use_cache=use_cache,
            ),
            status="created",
        )
        _persist_selected_candidate(connection, result.mr_run_id, exposure_match)
        _persist_selected_candidate(connection, result.mr_run_id, outcome_match)

    return result


def _match_trait(
    target: TraitMatchTarget,
    search_client: TraitSearchClient,
    *,
    max_candidates: int,
    max_results_per_query: int | None,
    population: str | None,
    use_cache: bool,
) -> MRWorkflowTraitMatch:
    return MRWorkflowTraitMatch(
        target=target,
        queries=generate_trait_queries(target),
        candidates=find_gwas_trait_candidates(
            target,
            search_client,
            max_candidates=max_candidates,
            max_results_per_query=max_results_per_query,
            population=population,
            use_cache=use_cache,
        ),
    )


def _persist_selected_candidate(
    connection: sqlite3.Connection,
    mr_run_id: int,
    match: MRWorkflowTraitMatch,
) -> None:
    selected_candidate = match.selected_candidate
    if selected_candidate is None:
        return

    dataset_id = upsert_gwas_dataset(connection, selected_candidate.dataset)
    store_gwas_dataset_selection(
        connection,
        MRGWASDatasetSelection(
            mr_run_id=mr_run_id,
            gwas_dataset_id=dataset_id,
            role=match.target.role,
            match_status=selected_candidate.match_status,
            confidence=min(selected_candidate.score / 100.0, 1.0),
            query={
                "queries": match.queries,
                "selected_query": selected_candidate.query,
                "score": selected_candidate.score,
                "reasons": selected_candidate.reasons,
            },
        ),
    )


def _mr_run_config(
    config: dict[str, Any],
    *,
    max_candidates: int,
    max_results_per_query: int | None,
    population: str | None,
    use_cache: bool,
) -> dict[str, Any]:
    return {
        **config,
        "mr_analysis_stage": "trait_matching",
        "trait_matching": {
            "max_candidates": max_candidates,
            "max_results_per_query": max_results_per_query,
            "population": population,
            "use_cache": use_cache,
        },
    }

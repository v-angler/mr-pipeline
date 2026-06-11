"""Workflow entry points for MR analysis."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .database import (
    create_mr_run,
    finish_mr_run,
    initialize_mr_schema,
    store_gwas_dataset_selection,
    store_mr_harmonized_snps,
    store_mr_instruments,
    store_mr_results,
    upsert_gwas_dataset,
)
from .methods import MRMethodError, run_mr_methods
from .models import (
    GWASSNPAssociation,
    MRGWASDatasetSelection,
    MRHarmonizedSNP,
    MRInstrument,
    MRResult,
)
from .preparation import (
    MRPreparationClient,
    fetch_exposure_instruments,
    fetch_outcome_associations,
    harmonize_snp_associations,
    retained_harmonized_snps,
)
from .trait_matching import (
    GWASTraitCandidate,
    GWASTraitSelection,
    TraitMatchTarget,
    TraitSearchClient,
    find_gwas_trait_candidates,
    generate_trait_queries,
    select_gwas_trait_candidate,
)

from ai.clients import AIClient


@dataclass
class MRWorkflowTraitMatch:
    """GWAS trait candidates for one exposure or outcome target."""

    target: TraitMatchTarget
    queries: list[str]
    candidates: list[GWASTraitCandidate] = field(default_factory=list)
    selection: GWASTraitSelection | None = None

    @property
    def selected_candidate(self) -> GWASTraitCandidate | None:
        """Return the candidate that is safe to use for MR, if one exists."""
        if self.selection is not None:
            if self.selection.match_status == "selected":
                return self.selection.candidate
            if self.selection.selection_method == "score":
                return self.selection.candidate
            return None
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
    exposure_instruments: list[MRInstrument] = field(default_factory=list)
    outcome_associations: list[GWASSNPAssociation] = field(default_factory=list)
    harmonized_snps: list[MRHarmonizedSNP] = field(default_factory=list)
    mr_results: list[MRResult] = field(default_factory=list)
    failure_reason: str | None = None
    failure_message: str | None = None


def run_mr_analysis(
    *,
    exposure: TraitMatchTarget,
    outcome: TraitMatchTarget,
    search_client: TraitSearchClient,
    analysis_client: MRPreparationClient | None = None,
    ai_client: AIClient | None = None,
    relation_id: int | None = None,
    connection: sqlite3.Connection | None = None,
    config: dict[str, Any] | None = None,
    max_candidates: int | None = 20,
    max_results_per_query: int | None = None,
    population: str | None = None,
    use_cache: bool = True,
    persist: bool = False,
    run_methods: bool = False,
) -> MRWorkflowResult:
    """Run MR analysis through trait matching and optionally MR estimation.

    By default this stops after GWAS trait matching. When ``run_methods=True``
    it continues through instrument fetching, outcome association lookup,
    harmonization, and configured MR methods.
    """
    if persist and connection is None:
        raise ValueError("connection is required when persist=True")
    if persist and relation_id is None:
        raise ValueError("relation_id is required when persist=True")

    runtime_config = dict(config or {})

    exposure_match = _match_trait(
        exposure,
        search_client,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
        config=runtime_config,
        ai_client=ai_client,
    )
    outcome_match = _match_trait(
        outcome,
        search_client,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
        config=runtime_config,
        ai_client=ai_client,
    )

    status = _trait_matching_status(exposure_match, outcome_match)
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
                run_methods=run_methods,
            ),
            status="running" if run_methods else "created",
        )
        _persist_selected_candidate(connection, result.mr_run_id, exposure_match)
        _persist_selected_candidate(connection, result.mr_run_id, outcome_match)

    if run_methods:
        _run_mr_estimation_stage(
            result,
            analysis_client=analysis_client,
            connection=connection if persist else None,
            config=runtime_config,
            population=population,
            use_cache=use_cache,
        )

    return result


def _match_trait(
    target: TraitMatchTarget,
    search_client: TraitSearchClient,
    *,
    max_candidates: int | None,
    max_results_per_query: int | None,
    population: str | None,
    use_cache: bool,
    config: dict[str, Any],
    ai_client: AIClient | None,
) -> MRWorkflowTraitMatch:
    candidates = find_gwas_trait_candidates(
        target,
        search_client,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
        config=config,
    )
    return MRWorkflowTraitMatch(
        target=target,
        queries=generate_trait_queries(target),
        candidates=candidates,
        selection=select_gwas_trait_candidate(
            target,
            candidates,
            config=config,
            ai_client=ai_client,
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

    selection = match.selection
    dataset_id = upsert_gwas_dataset(connection, selected_candidate.dataset)
    store_gwas_dataset_selection(
        connection,
        MRGWASDatasetSelection(
            mr_run_id=mr_run_id,
            gwas_dataset_id=dataset_id,
            role=match.target.role,
            match_status=(
                selection.match_status
                if selection
                else _final_selection_status(selected_candidate)
            ),
            confidence=(
                selection.confidence
                if selection
                else min(selected_candidate.score / 100.0, 1.0)
            ),
            query={
                "queries": match.queries,
                "selected_query": selected_candidate.query,
                "score": selected_candidate.score,
                "reasons": selected_candidate.reasons,
                "selection_method": (
                    selection.selection_method if selection else "score"
                ),
                "accepted_candidate_ids": (
                    [
                        candidate.dataset.provider_dataset_id
                        for candidate in selection.accepted_candidates
                    ]
                    if selection
                    else [selected_candidate.dataset.provider_dataset_id]
                ),
                "preferred_candidate_id": selected_candidate.dataset.provider_dataset_id,
                "preferred_reasoning_summary": (
                    selection.preferred_reasoning_summary if selection else None
                ),
                "rejected_candidate_ids": (
                    selection.rejected_candidate_ids if selection else []
                ),
                "retry_queries": selection.retry_queries if selection else [],
            },
            ai_reasoning_summary=(
                selection.preferred_reasoning_summary
                or selection.reasoning_summary
                if selection
                else None
            ),
        ),
    )


def _final_selection_status(candidate: GWASTraitCandidate) -> str:
    return "selected" if candidate.match_status == "candidate" else "uncertain"


def _trait_matching_status(
    exposure_match: MRWorkflowTraitMatch,
    outcome_match: MRWorkflowTraitMatch,
) -> str:
    if exposure_match.selected_candidate and outcome_match.selected_candidate:
        return "trait_datasets_selected"
    if _has_uncertain_selection(exposure_match) or _has_uncertain_selection(
        outcome_match
    ):
        return "uncertain_trait_match"
    if exposure_match.candidates or outcome_match.candidates:
        return "no_trait_match"
    return "missing_trait_candidates"


def _has_uncertain_selection(match: MRWorkflowTraitMatch) -> bool:
    return (
        match.selection is not None
        and match.selection.selection_method == "ai"
        and match.selection.match_status == "uncertain"
    )


def _run_mr_estimation_stage(
    result: MRWorkflowResult,
    *,
    analysis_client: MRPreparationClient | None,
    connection: sqlite3.Connection | None,
    config: dict[str, Any],
    population: str | None,
    use_cache: bool,
) -> None:
    if analysis_client is None:
        _mark_failed(
            result,
            connection,
            failure_reason="missing_analysis_client",
            failure_message="analysis_client is required when run_methods=True.",
        )
        return

    exposure_candidate = result.exposure.selected_candidate
    outcome_candidate = result.outcome.selected_candidate
    if exposure_candidate is None or outcome_candidate is None:
        _mark_failed(
            result,
            connection,
            failure_reason="missing_trait_candidates",
            failure_message="Both exposure and outcome GWAS datasets are required.",
        )
        return

    mr_run_id = result.mr_run_id or 0
    mr_config = config.get("mr", {})
    clump_config = mr_config.get("clump", {})
    harmonization_config = mr_config.get("harmonization", {})
    outcome_config = mr_config.get("outcome_associations", {})
    min_instruments = int(mr_config.get("min_instruments", 3))
    p_value_threshold = float(mr_config.get("instrument_p_value_threshold", 5e-8))
    clump_enabled = bool(clump_config.get("enabled", True))
    clump_r2 = float(clump_config.get("r2", 0.001))
    clump_kb = int(clump_config.get("kb", 5000))
    population = population or config.get("gwas", {}).get("population") or "EUR"

    try:
        result.exposure_instruments = fetch_exposure_instruments(
            mr_run_id=mr_run_id,
            exposure_dataset=exposure_candidate.dataset,
            client=analysis_client,
            p_value_threshold=p_value_threshold,
            clump=clump_enabled,
            r2=clump_r2,
            kb=clump_kb,
            population=population,
            use_cache=use_cache,
        )
        if len(result.exposure_instruments) < min_instruments:
            _persist_preparation_outputs(result, connection)
            _mark_failed(
                result,
                connection,
                failure_reason="insufficient_instruments",
                failure_message=(
                    f"Only {len(result.exposure_instruments)} exposure instruments "
                    f"were found; {min_instruments} are required."
                ),
            )
            return

        result.outcome_associations = fetch_outcome_associations(
            outcome_dataset=outcome_candidate.dataset,
            instruments=result.exposure_instruments,
            client=analysis_client,
            proxies=bool(outcome_config.get("proxies", False)),
            population=population,
            r2=float(outcome_config.get("proxy_r2", 0.8)),
            align_alleles=bool(outcome_config.get("align_alleles", True)),
            palindromes=bool(outcome_config.get("palindromes", True)),
            maf_threshold=float(outcome_config.get("maf_threshold", 0.3)),
            use_cache=use_cache,
        )
        if not result.outcome_associations:
            _persist_preparation_outputs(result, connection)
            _mark_failed(
                result,
                connection,
                failure_reason="missing_outcome_associations",
                failure_message="No outcome associations were found for instruments.",
            )
            return

        result.harmonized_snps = harmonize_snp_associations(
            mr_run_id=mr_run_id,
            instruments=result.exposure_instruments,
            outcome_associations=result.outcome_associations,
            remove_palindromic=bool(
                harmonization_config.get("remove_palindromic", True)
            ),
        )
        retained_count = len(retained_harmonized_snps(result.harmonized_snps))
        if retained_count < min_instruments:
            _persist_preparation_outputs(result, connection)
            _mark_failed(
                result,
                connection,
                failure_reason="insufficient_harmonized_snps",
                failure_message=(
                    f"Only {retained_count} harmonized SNPs were retained; "
                    f"{min_instruments} are required."
                ),
            )
            return

        result.mr_results = run_mr_methods(
            result.harmonized_snps,
            mr_run_id=mr_run_id,
            method_names=mr_config.get("methods"),
            min_instruments=min_instruments,
        )
        result.status = "completed"
        _persist_preparation_outputs(result, connection)
        if connection is not None and result.mr_run_id is not None:
            finish_mr_run(
                connection,
                result.mr_run_id,
                status="completed",
                instrument_count=len(result.exposure_instruments),
                harmonized_snp_count=retained_count,
            )
    except (MRMethodError, ValueError) as error:
        _persist_preparation_outputs(result, connection)
        _mark_failed(
            result,
            connection,
            failure_reason="mr_analysis_error",
            failure_message=str(error),
        )


def _persist_preparation_outputs(
    result: MRWorkflowResult,
    connection: sqlite3.Connection | None,
) -> None:
    if connection is None:
        return
    if result.exposure_instruments:
        store_mr_instruments(connection, result.exposure_instruments)
    if result.harmonized_snps:
        store_mr_harmonized_snps(connection, result.harmonized_snps)
    if result.mr_results:
        store_mr_results(connection, result.mr_results)


def _mark_failed(
    result: MRWorkflowResult,
    connection: sqlite3.Connection | None,
    *,
    failure_reason: str,
    failure_message: str,
) -> None:
    result.status = "failed"
    result.failure_reason = failure_reason
    result.failure_message = failure_message
    if connection is not None and result.mr_run_id is not None:
        finish_mr_run(
            connection,
            result.mr_run_id,
            status="failed",
            failure_reason=failure_reason,
            failure_message=failure_message,
            instrument_count=len(result.exposure_instruments),
            harmonized_snp_count=len(retained_harmonized_snps(result.harmonized_snps)),
        )


def _mr_run_config(
    config: dict[str, Any],
    *,
    max_candidates: int | None,
    max_results_per_query: int | None,
    population: str | None,
    use_cache: bool,
    run_methods: bool,
) -> dict[str, Any]:
    return {
        **config,
        "mr_analysis_stage": "full" if run_methods else "trait_matching",
        "trait_matching": {
            "max_candidates": max_candidates,
            "max_results_per_query": max_results_per_query,
            "population": population,
            "use_cache": use_cache,
        },
    }

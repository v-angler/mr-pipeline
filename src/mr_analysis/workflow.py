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
    store_mr_sensitivity_results,
    upsert_gwas_dataset,
)
from .diagnostics import (
    instrument_strength_results,
    leave_one_out_results,
    steiger_directionality_result,
)
from .methods import run_mr_methods
from .models import (
    GWASSNPAssociation,
    MRGWASDatasetSelection,
    MRHarmonizedSNP,
    MRInstrument,
    MRResult,
    MRSensitivityResult,
)
from .preparation import (
    MRPreparationClient,
    fetch_exposure_instruments,
    fetch_outcome_associations,
    harmonize_snp_associations,
    retained_harmonized_snps,
)
from .query_generation import (
    GWASTraitQueryPlan,
    generate_gwas_trait_query_plan,
    query_plan_to_dict,
    refine_gwas_trait_query_plan,
)
from .trait_matching import (
    GWASTraitCandidate,
    GWASTraitQuerySearch,
    GWASTraitSelection,
    TraitMatchTarget,
    TraitSearchClient,
    find_gwas_trait_candidates_with_trace,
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
    query_generation: GWASTraitQueryPlan | None = None
    query_refinements: list[GWASTraitQueryPlan] = field(default_factory=list)
    query_searches: list["MRWorkflowQuerySearch"] = field(default_factory=list)
    selection_attempts: list[GWASTraitSelection] = field(default_factory=list)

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
class MRWorkflowQuerySearch:
    """Trace of one OpenGWAS query search inside MR trait matching."""

    query: str
    stage: str
    refinement_round: int | None = None
    candidates: list[GWASTraitCandidate] = field(default_factory=list)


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
    sensitivity_results: list[MRSensitivityResult] = field(default_factory=list)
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
        initialize_mr_schema(connection)
        result.mr_run_id = create_mr_run(
            connection,
            relation_id=relation_id,
            config=_mr_run_config(
                runtime_config,
                relation_id=relation_id,
                exposure=exposure,
                outcome=outcome,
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
    query_generation = generate_gwas_trait_query_plan(
        target,
        config=config,
        ai_client=ai_client,
    )
    queries = query_generation.search_queries
    candidates, query_searches = _search_trait_queries(
        target,
        search_client,
        queries=queries,
        stage="initial",
        refinement_round=None,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
        config=config,
    )
    selection = select_gwas_trait_candidate(
        target,
        candidates,
        config=config,
        ai_client=ai_client,
    )
    selection_attempts = [selection]
    refinements = []
    max_refinement_rounds = _max_refinement_rounds(config)
    for refinement_round in range(1, max_refinement_rounds + 1):
        if not _should_refine_trait_match(candidates, selection):
            break

        refinement = refine_gwas_trait_query_plan(
            target,
            previous_queries=queries,
            candidates=candidates,
            selection=selection,
            refinement_round=refinement_round,
            config=config,
            ai_client=ai_client,
        )
        if refinement is None:
            break
        refinements.append(refinement)

        new_queries = _new_queries(refinement.search_queries, queries)
        if not new_queries:
            break

        queries.extend(new_queries)
        refined_candidates, refined_searches = _search_trait_queries(
            target,
            search_client,
            queries=new_queries,
            stage="refinement",
            refinement_round=refinement_round,
            max_candidates=max_candidates,
            max_results_per_query=max_results_per_query,
            population=population,
            use_cache=use_cache,
            config=config,
        )
        query_searches.extend(refined_searches)
        candidates = _merge_trait_candidates(
            candidates,
            refined_candidates,
            max_candidates=max_candidates,
        )
        selection = select_gwas_trait_candidate(
            target,
            candidates,
            config=config,
            ai_client=ai_client,
        )
        selection_attempts.append(selection)

    return MRWorkflowTraitMatch(
        target=target,
        queries=queries,
        candidates=candidates,
        selection=selection,
        query_generation=query_generation,
        query_refinements=refinements,
        query_searches=query_searches,
        selection_attempts=selection_attempts,
    )


def _search_trait_queries(
    target: TraitMatchTarget,
    search_client: TraitSearchClient,
    *,
    queries: list[str],
    stage: str,
    refinement_round: int | None,
    max_candidates: int | None,
    max_results_per_query: int | None,
    population: str | None,
    use_cache: bool,
    config: dict[str, Any],
) -> tuple[list[GWASTraitCandidate], list[MRWorkflowQuerySearch]]:
    candidates, query_searches = find_gwas_trait_candidates_with_trace(
        target,
        search_client,
        queries=queries,
        max_candidates=max_candidates,
        max_results_per_query=max_results_per_query,
        population=population,
        use_cache=use_cache,
        config=config,
    )
    return candidates, [
        _workflow_query_search(
            query_search,
            stage=stage,
            refinement_round=refinement_round,
        )
        for query_search in query_searches
    ]


def _workflow_query_search(
    query_search: GWASTraitQuerySearch,
    *,
    stage: str,
    refinement_round: int | None,
) -> MRWorkflowQuerySearch:
    return MRWorkflowQuerySearch(
        query=query_search.query,
        stage=stage,
        refinement_round=refinement_round,
        candidates=query_search.candidates,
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
                "query_generation": query_plan_to_dict(match.query_generation),
                "query_refinements": [
                    query_plan_to_dict(refinement)
                    for refinement in match.query_refinements
                ],
                "query_searches": [
                    query_search_to_dict(query_search)
                    for query_search in match.query_searches
                ],
                "selection_attempts": [
                    selection_to_dict(selection)
                    for selection in match.selection_attempts
                ],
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


def query_search_to_dict(query_search: MRWorkflowQuerySearch) -> dict[str, Any]:
    """Convert one query search trace to JSON-safe metadata."""
    return {
        "query": query_search.query,
        "stage": query_search.stage,
        "refinement_round": query_search.refinement_round,
        "candidate_count": len(query_search.candidates),
        "top_candidates": [
            candidate_to_dict(candidate)
            for candidate in query_search.candidates[:5]
        ],
    }


def selection_to_dict(selection: GWASTraitSelection) -> dict[str, Any]:
    """Convert one trait selection attempt to JSON-safe metadata."""
    return {
        "match_status": selection.match_status,
        "selection_method": selection.selection_method,
        "confidence": selection.confidence,
        "reasoning_summary": selection.reasoning_summary,
        "preferred_reasoning_summary": selection.preferred_reasoning_summary,
        "accepted_candidate_ids": [
            candidate.dataset.provider_dataset_id
            for candidate in selection.accepted_candidates
        ],
        "preferred_candidate_id": (
            selection.candidate.dataset.provider_dataset_id
            if selection.candidate
            else None
        ),
        "rejected_candidate_ids": selection.rejected_candidate_ids,
        "retry_queries": selection.retry_queries,
    }


def candidate_to_dict(candidate: GWASTraitCandidate) -> dict[str, Any]:
    """Convert one GWAS trait candidate to JSON-safe metadata."""
    return {
        "provider_dataset_id": candidate.dataset.provider_dataset_id,
        "trait_name": candidate.dataset.trait_name,
        "population": candidate.dataset.population,
        "sample_size": candidate.dataset.sample_size,
        "query": candidate.query,
        "score": candidate.score,
        "match_status": candidate.match_status,
        "reasons": candidate.reasons,
    }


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


def _max_refinement_rounds(config: dict[str, Any]) -> int:
    raw_value = (
        config.get("gwas", {})
        .get("trait_search", {})
        .get("max_refinement_rounds", 0)
    )
    try:
        return max(0, int(raw_value))
    except (TypeError, ValueError):
        return 0


def _should_refine_trait_match(
    candidates: list[GWASTraitCandidate],
    selection: GWASTraitSelection | None,
) -> bool:
    if not candidates:
        return True
    return selection is not None and selection.match_status in {
        "no_match",
        "uncertain",
    }


def _new_queries(
    candidate_queries: list[str],
    previous_queries: list[str],
) -> list[str]:
    previous = {_normalize_query(query) for query in previous_queries}
    result = []
    for query in candidate_queries:
        normalized = _normalize_query(query)
        if normalized and normalized not in previous:
            result.append(query)
            previous.add(normalized)
    return result


def _merge_trait_candidates(
    existing_candidates: list[GWASTraitCandidate],
    new_candidates: list[GWASTraitCandidate],
    *,
    max_candidates: int | None,
) -> list[GWASTraitCandidate]:
    candidates_by_dataset_id = {
        candidate.dataset.provider_dataset_id: candidate
        for candidate in existing_candidates
    }
    for candidate in new_candidates:
        current = candidates_by_dataset_id.get(candidate.dataset.provider_dataset_id)
        if current is None or _candidate_sort_key(candidate) > _candidate_sort_key(
            current
        ):
            candidates_by_dataset_id[candidate.dataset.provider_dataset_id] = candidate

    candidates = list(candidates_by_dataset_id.values())
    candidates.sort(key=_candidate_sort_key, reverse=True)
    if max_candidates is None or max_candidates <= 0:
        return candidates
    return candidates[:max_candidates]


def _candidate_sort_key(candidate: GWASTraitCandidate) -> tuple[float, int, str]:
    return (
        candidate.score,
        candidate.dataset.sample_size or 0,
        candidate.dataset.trait_name.lower(),
    )


def _normalize_query(value: str) -> str:
    return " ".join(value.lower().strip().split())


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
        result.sensitivity_results = instrument_strength_results(
            result.exposure_instruments,
            mr_run_id=mr_run_id,
            weak_threshold=float(
                mr_config.get("sensitivity", {}).get(
                    "weak_instrument_f_threshold",
                    10.0,
                )
            ),
        )
        result.sensitivity_results.extend(
            leave_one_out_results(
                result.harmonized_snps,
                mr_run_id=mr_run_id,
            )
        )
        result.sensitivity_results.append(
            steiger_directionality_result(
                result.harmonized_snps,
                mr_run_id=mr_run_id,
                exposure_sample_size=exposure_candidate.dataset.sample_size,
                outcome_sample_size=outcome_candidate.dataset.sample_size,
                exposure_is_binary=bool(exposure_candidate.dataset.case_count),
                outcome_is_binary=bool(outcome_candidate.dataset.case_count),
            )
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
    except Exception as error:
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
    if result.sensitivity_results:
        store_mr_sensitivity_results(connection, result.sensitivity_results)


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
    relation_id: int | None,
    exposure: TraitMatchTarget,
    outcome: TraitMatchTarget,
    max_candidates: int | None,
    max_results_per_query: int | None,
    population: str | None,
    use_cache: bool,
    run_methods: bool,
) -> dict[str, Any]:
    return {
        **config,
        "mr_analysis_stage": "full" if run_methods else "trait_matching",
        "input": {
            "source_type": "relation" if relation_id is not None else "manual",
            "relation_id": relation_id,
            "exposure": {
                "entity_text": exposure.entity_text,
                "normalized_name": exposure.normalized_name,
                "evidence_text": exposure.evidence_text,
            },
            "outcome": {
                "entity_text": outcome.entity_text,
                "normalized_name": outcome.normalized_name,
                "evidence_text": outcome.evidence_text,
            },
        },
        "trait_matching": {
            "max_candidates": max_candidates,
            "max_results_per_query": max_results_per_query,
            "population": population,
            "use_cache": use_cache,
        },
    }

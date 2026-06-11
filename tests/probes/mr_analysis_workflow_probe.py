"""Run a real OpenGWAS-backed MR analysis workflow probe.

Run from the project root:

    python tests/probes/mr_analysis_workflow_probe.py \
        --exposure-text "body mass index" \
        --outcome-text "uric acid dysregulation" \
        --outcome-normalized-name "serum urate"

The first uncached run requires OpenGWAS authentication. Put the token in
`config/local.yml` under `gwas.opengwas_jwt` or export `OPENGWAS_JWT`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ai import create_ai_client  # noqa: E402
from mr_analysis import OpenGWASClient, OpenGWASError  # noqa: E402
from mr_analysis.workflow import run_mr_analysis  # noqa: E402
from mr_analysis.trait_matching import TraitMatchTarget  # noqa: E402
from pipeline_config import load_config  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a real OpenGWAS-backed MR workflow probe."
    )
    parser.add_argument(
        "--exposure-text",
        required=True,
        help="Exposure entity text, for example 'body mass index'.",
    )
    parser.add_argument(
        "--outcome-text",
        required=True,
        help="Outcome entity text, for example 'uric acid dysregulation'.",
    )
    parser.add_argument(
        "--exposure-normalized-name",
        help="Normalized exposure term, if available.",
    )
    parser.add_argument(
        "--outcome-normalized-name",
        help="Normalized outcome term, if available.",
    )
    parser.add_argument("--evidence-text", help="Relation evidence text.")
    parser.add_argument("--population", help="Preferred population such as EUR.")
    parser.add_argument(
        "--max-candidates",
        type=int,
        help="Maximum merged GWAS trait candidates per role.",
    )
    parser.add_argument(
        "--max-results-per-query",
        type=int,
        help="Maximum OpenGWAS trait results to inspect per generated query.",
    )
    parser.add_argument(
        "--min-instruments",
        type=int,
        help="Override mr.min_instruments for this probe.",
    )
    parser.add_argument(
        "--method",
        action="append",
        dest="methods",
        help=("MR method to run. Can be repeated. " "Defaults to configured methods."),
    )
    parser.add_argument(
        "--trait-only",
        action="store_true",
        help="Stop after GWAS trait matching without fetching instruments.",
    )
    parser.add_argument(
        "--no-clump",
        action="store_true",
        help="Disable provider-side clumping for this probe.",
    )
    parser.add_argument(
        "--keep-palindromic",
        action="store_true",
        help="Keep palindromic SNPs during harmonization.",
    )
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help="Fetch OpenGWAS responses even when cached data exists.",
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Ask the configured AI trait reviewer to select GWAS datasets.",
    )
    args = parser.parse_args()

    config = load_config(
        PROJECT_ROOT / "config" / "default.yml",
        PROJECT_ROOT / "config" / "local.yml",
    )
    _apply_probe_overrides(config, args)

    trait_search_config = config.get("gwas", {}).get("trait_search", {})
    max_candidates = args.max_candidates or int(
        trait_search_config.get("max_candidates_per_query", 20)
    )
    population = args.population or config.get("gwas", {}).get("population")

    exposure = TraitMatchTarget(
        role="exposure",
        entity_text=args.exposure_text,
        normalized_name=args.exposure_normalized_name,
        evidence_text=args.evidence_text,
    )
    outcome = TraitMatchTarget(
        role="outcome",
        entity_text=args.outcome_text,
        normalized_name=args.outcome_normalized_name,
        evidence_text=args.evidence_text,
    )
    client = OpenGWASClient.from_config(config, PROJECT_ROOT)
    ai_client = create_ai_client(config) if args.use_ai else None

    print("MR ANALYSIS WORKFLOW PROBE")
    print(f"  population: {population or 'NA'}")
    print(f"  cache: {'refresh' if args.refresh_cache else 'use when available'}")
    print(f"  ai_workflow_steps: {args.use_ai}")
    print(f"  run_methods: {not args.trait_only}")
    print("\nTARGETS")
    _print_target("exposure", exposure)
    _print_target("outcome", outcome)

    try:
        result = run_mr_analysis(
            exposure=exposure,
            outcome=outcome,
            search_client=client,
            analysis_client=client,
            ai_client=ai_client,
            config=config,
            max_candidates=max_candidates,
            max_results_per_query=args.max_results_per_query,
            population=population,
            use_cache=not args.refresh_cache,
            run_methods=not args.trait_only,
        )
    except OpenGWASError as error:
        print(f"\nERROR: {error}")
        _print_allowance(client)
        return

    print(f"\nSTATUS: {result.status}")
    if result.failure_reason:
        print(f"FAILURE_REASON: {result.failure_reason}")
    if result.failure_message:
        print(f"FAILURE_MESSAGE: {result.failure_message}")
    _print_allowance(client)

    print("\nTRAIT MATCHING")
    _print_trait_match("exposure", result.exposure)
    _print_trait_match("outcome", result.outcome)

    if args.trait_only:
        return

    print("\nMR INPUTS")
    print(f"  exposure instruments: {len(result.exposure_instruments)}")
    print(f"  outcome associations: {len(result.outcome_associations)}")
    retained = [
        snp for snp in result.harmonized_snps if snp.harmonization_status == "retained"
    ]
    removed = [
        snp for snp in result.harmonized_snps if snp.harmonization_status != "retained"
    ]
    print(f"  harmonized retained SNPs: {len(retained)}")
    print(f"  harmonized removed SNPs: {len(removed)}")
    _print_removed_reasons(removed)

    print("\nMR RESULTS")
    if not result.mr_results:
        print("  no MR results")
        return

    for mr_result in result.mr_results:
        diagnostics = ", ".join(
            f"{key}={value:.4g}" if isinstance(value, float) else f"{key}={value}"
            for key, value in mr_result.diagnostics.items()
        )
        diagnostics_text = f" diagnostics: {diagnostics}" if diagnostics else ""
        print(
            f"  {mr_result.method_name}: "
            f"estimate={mr_result.estimate:.6g} "
            f"se={mr_result.standard_error:.6g} "
            f"p={mr_result.p_value:.3g} "
            f"snps={mr_result.snp_count}"
            f"{diagnostics_text}"
        )


def _apply_probe_overrides(config: dict, args: argparse.Namespace) -> None:
    mr_config = config.setdefault("mr", {})
    clump_config = mr_config.setdefault("clump", {})
    harmonization_config = mr_config.setdefault("harmonization", {})

    if args.min_instruments is not None:
        mr_config["min_instruments"] = args.min_instruments
    if args.methods:
        mr_config["methods"] = args.methods
    if args.no_clump:
        clump_config["enabled"] = False
    if args.keep_palindromic:
        harmonization_config["remove_palindromic"] = False


def _print_target(label: str, target: TraitMatchTarget) -> None:
    print(f"  {label}.entity_text: {target.entity_text}")
    if target.normalized_name:
        print(f"  {label}.normalized_name: {target.normalized_name}")
    if target.evidence_text:
        print(f"  {label}.evidence_text: {target.evidence_text}")


def _print_trait_match(label: str, match) -> None:
    print(f"  {label} queries:")
    for index, query in enumerate(match.queries, start=1):
        print(f"    {index}. {query}")
    if match.query_generation and match.query_generation.generation_method != "rules":
        print(
            f"  {label} query generation: "
            f"{match.query_generation.generation_method} "
            f"confidence={match.query_generation.confidence}"
        )
        if match.query_generation.reasoning_summary:
            print(f"    reasoning: {match.query_generation.reasoning_summary}")
    if match.query_refinements:
        print(f"  {label} query refinements:")
        for refinement in match.query_refinements:
            print(
                f"    round={refinement.refinement_round} "
                f"method={refinement.generation_method} "
                f"confidence={refinement.confidence} "
                f"queries={', '.join(refinement.search_queries) or 'none'}"
            )
            if refinement.reasoning_summary:
                print(f"      reasoning: {refinement.reasoning_summary}")
    if match.query_searches:
        print(f"  {label} search results by query:")
        for search in match.query_searches:
            stage = search.stage
            if search.refinement_round is not None:
                stage = f"{stage} {search.refinement_round}"
            top = search.candidates[0] if search.candidates else None
            if top is None:
                top_text = "top=none"
            else:
                top_text = (
                    f"top={top.dataset.provider_dataset_id} "
                    f"{top.dataset.trait_name} score={top.score:.2f}"
                )
            print(
                f"    {stage}: query={search.query} "
                f"candidates={len(search.candidates)} {top_text}"
            )
    if len(match.selection_attempts) > 1:
        print(f"  {label} review rounds:")
        for index, attempt in enumerate(match.selection_attempts, start=1):
            preferred_id = (
                attempt.candidate.dataset.provider_dataset_id
                if attempt.candidate
                else "none"
            )
            retry_text = (
                ", ".join(attempt.retry_queries)
                if attempt.retry_queries
                else "none"
            )
            print(
                f"    {index}. status={attempt.match_status} "
                f"method={attempt.selection_method} "
                f"confidence={attempt.confidence} "
                f"preferred={preferred_id} "
                f"retry_queries={retry_text}"
            )

    selected = match.selected_candidate
    if match.selection:
        print(
            f"  {label} review: {match.selection.match_status} "
            f"via {match.selection.selection_method} "
            f"confidence={match.selection.confidence}"
        )
        if match.selection.reasoning_summary:
            print(f"    reasoning: {match.selection.reasoning_summary}")
        if match.selection.preferred_reasoning_summary:
            print(
                "    default_reason: "
                f"{match.selection.preferred_reasoning_summary}"
            )
        if match.selection.accepted_candidates:
            print(
                "    accepted: "
                + ", ".join(
                    candidate.dataset.provider_dataset_id
                    for candidate in match.selection.accepted_candidates
                )
            )
        if match.selection.retry_queries:
            print(f"    retry_queries: {', '.join(match.selection.retry_queries)}")

    if selected is None:
        print(f"  {label} selected: none")
    else:
        dataset = selected.dataset
        sample_size = dataset.sample_size if dataset.sample_size is not None else "NA"
        print(
            f"  {label} selected: "
            f"{dataset.provider_dataset_id} | {dataset.trait_name} | "
            f"population={dataset.population or 'NA'} | "
            f"n={sample_size} | score={selected.score:.2f} | "
            f"query={selected.query}"
        )
    print(f"  {label} top candidates:")
    if not match.candidates:
        print("    no candidates")
        return
    for index, candidate in enumerate(match.candidates[:5], start=1):
        dataset = candidate.dataset
        sample_size = dataset.sample_size if dataset.sample_size is not None else "NA"
        print(
            f"    {index}. score={candidate.score:.2f} "
            f"id={dataset.provider_dataset_id} "
            f"trait={dataset.trait_name} "
            f"population={dataset.population or 'NA'} "
            f"n={sample_size}"
        )


def _print_removed_reasons(removed_snps) -> None:
    if not removed_snps:
        return
    counts = {}
    for snp in removed_snps:
        reason = snp.remove_reason or "unknown"
        counts[reason] = counts.get(reason, 0) + 1
    print("  removed reasons:")
    for reason, count in sorted(counts.items()):
        print(f"    {reason}: {count}")


def _print_allowance(client: OpenGWASClient) -> None:
    if not client.last_allowance_headers:
        return
    print("\nOPENGWAS ALLOWANCE")
    for key, value in sorted(client.last_allowance_headers.items()):
        print(f"  {key}: {value}")


if __name__ == "__main__":
    main()

"""Probe GWAS trait matching candidates for one extracted entity.

Run from the project root:

    python tests/probes/gwas_trait_matching_probe.py \
        --role outcome \
        --entity-text "uric acid dysregulation" \
        --normalized-name "serum urate" \
        --population EUR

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
from mr_analysis.trait_matching import (  # noqa: E402
    TraitMatchTarget,
    find_gwas_trait_candidates,
    generate_trait_queries,
    select_gwas_trait_candidate,
)
from pipeline_config import load_config  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Inspect ranked GWAS trait candidates."
    )
    parser.add_argument(
        "--role",
        choices=["exposure", "outcome"],
        required=True,
        help="Entity role in the exposure-outcome relation.",
    )
    parser.add_argument(
        "--entity-text", required=True, help="Original extracted entity text."
    )
    parser.add_argument(
        "--normalized-name", help="Normalized entity name, if available."
    )
    parser.add_argument(
        "--ontology-source", help="Ontology source such as MESH or CHEBI."
    )
    parser.add_argument("--ontology-id", help="Ontology identifier.")
    parser.add_argument("--evidence-text", help="Evidence sentence or local context.")
    parser.add_argument("--population", help="Preferred GWAS population such as EUR.")
    parser.add_argument(
        "--max-candidates", type=int, help="Maximum merged candidates to show."
    )
    parser.add_argument(
        "--max-results-per-query",
        type=int,
        help="Maximum OpenGWAS search results to inspect per generated query.",
    )
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help="Fetch OpenGWAS metadata even when cached data exists.",
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Ask the configured AI trait reviewer to select among candidates.",
    )
    args = parser.parse_args()

    config = load_config(
        PROJECT_ROOT / "config" / "default.yml",
        PROJECT_ROOT / "config" / "local.yml",
    )
    trait_search_config = config.get("gwas", {}).get("trait_search", {})
    max_candidates = args.max_candidates or int(
        trait_search_config.get("max_candidates_per_query", 20)
    )
    population = args.population or config.get("gwas", {}).get("population")

    target = TraitMatchTarget(
        role=args.role,
        entity_text=args.entity_text,
        normalized_name=args.normalized_name,
        ontology_source=args.ontology_source,
        ontology_id=args.ontology_id,
        evidence_text=args.evidence_text,
    )
    client = OpenGWASClient.from_config(config, PROJECT_ROOT)

    print("TARGET")
    print(f"  role: {target.role}")
    print(f"  entity_text: {target.entity_text}")
    if target.normalized_name:
        print(f"  normalized_name: {target.normalized_name}")
    if target.ontology_source or target.ontology_id:
        print(
            f"  ontology: {target.ontology_source or 'NA'}:{target.ontology_id or 'NA'}"
        )
    if target.evidence_text:
        print(f"  evidence_text: {target.evidence_text}")
    print(f"  population: {population or 'NA'}")

    queries = generate_trait_queries(target)
    print("\nQUERIES")
    for index, query in enumerate(queries, start=1):
        print(f"  {index}. {query}")

    try:
        candidates = find_gwas_trait_candidates(
            target,
            client,
            max_candidates=max_candidates,
            max_results_per_query=args.max_results_per_query,
            population=population,
            use_cache=not args.refresh_cache,
        )
    except OpenGWASError as error:
        print(f"\nERROR: {error}")
        return

    print("\nCANDIDATES")
    if not candidates:
        print("  no matches")
        return

    for index, candidate in enumerate(candidates, start=1):
        dataset = candidate.dataset
        sample_size = dataset.sample_size if dataset.sample_size is not None else "NA"
        population_text = dataset.population or "NA"
        print(
            f"{index:>2}. score={candidate.score:.2f} "
            f"status={candidate.match_status} "
            f"id={dataset.provider_dataset_id} "
            f"trait={dataset.trait_name} "
            f"population={population_text} "
            f"n={sample_size} "
            f"query={candidate.query}"
        )
        if candidate.reasons:
            print(f"    reasons: {'; '.join(candidate.reasons)}")

    if args.use_ai:
        ai_client = create_ai_client(config)
        selection = select_gwas_trait_candidate(
            target,
            candidates,
            config=config,
            ai_client=ai_client,
        )
        print("\nAI REVIEW")
        print(
            f"  status={selection.match_status} "
            f"method={selection.selection_method} "
            f"confidence={selection.confidence}"
        )
        if selection.accepted_candidates:
            print(
                "  accepted="
                + ", ".join(
                    candidate.dataset.provider_dataset_id
                    for candidate in selection.accepted_candidates
                )
            )
        else:
            print("  accepted=none")
        if selection.candidate:
            print(
                "  default="
                f"{selection.candidate.dataset.provider_dataset_id} "
                f"trait={selection.candidate.dataset.trait_name}"
            )
        if selection.reasoning_summary:
            print(f"  reasoning={selection.reasoning_summary}")
        if selection.preferred_reasoning_summary:
            print(f"  default_reason={selection.preferred_reasoning_summary}")
        if selection.rejected_candidate_ids:
            print("  rejected=" + ", ".join(selection.rejected_candidate_ids))
        if selection.retry_queries:
            print("  retry_queries=" + ", ".join(selection.retry_queries))


if __name__ == "__main__":
    main()

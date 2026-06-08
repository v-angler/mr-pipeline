"""Probe OpenGWAS trait search candidates.

Run from the project root:

    python tests/probes/opengwas_trait_search_probe.py "serum urate"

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

from mr_analysis import OpenGWASClient, OpenGWASError  # noqa: E402
from pipeline_config import load_config  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Search OpenGWAS trait metadata.")
    parser.add_argument("queries", nargs="+", help="Trait search queries.")
    parser.add_argument("--max-results", type=int, default=10)
    parser.add_argument("--population", help="Preferred population such as EUR.")
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help="Fetch OpenGWAS metadata even when cached data exists.",
    )
    args = parser.parse_args()

    config = load_config(
        PROJECT_ROOT / "config" / "default.yml",
        PROJECT_ROOT / "config" / "local.yml",
    )
    client = OpenGWASClient.from_config(config, PROJECT_ROOT)

    for query in args.queries:
        print(f"\nQUERY: {query}")
        try:
            results = client.search_traits(
                query,
                max_results=args.max_results,
                population=args.population,
                use_cache=not args.refresh_cache,
            )
        except OpenGWASError as error:
            print(f"ERROR: {error}")
            continue

        if not results:
            print("  no matches")
            continue

        for index, dataset in enumerate(results, start=1):
            sample_size = (
                dataset.sample_size if dataset.sample_size is not None else "NA"
            )
            population = dataset.population or "NA"
            print(
                f"{index:>2}. {dataset.provider_dataset_id} | "
                f"{dataset.trait_name} | "
                f"population={population} | "
                f"n={sample_size}"
            )


if __name__ == "__main__":
    main()

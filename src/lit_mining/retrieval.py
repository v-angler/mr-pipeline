"""High-level biomedical literature retrieval workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from .entrez import enrich_with_pmc_full_text, fetch_pubmed_xml, parse_pubmed_records, search_pubmed_ids
from .models import LiteratureRecord
from storage.database import connect_database
from storage.literature import initialize_literature_schema, upsert_literature_record


def retrieve_literature(
    query: str,
    config: dict[str, Any],
    save_to_database: bool = True,
    project_root: Path | None = None,
) -> list[LiteratureRecord]:
    """Retrieve PubMed records, enrich with PMC full text, and optionally persist them."""
    literature_config = dict(config["literature"])
    literature_config["cache_dir"] = config["paths"]["cache_dir"]
    if project_root is not None:
        literature_config["project_root"] = str(project_root)
    pmids = search_pubmed_ids(query, literature_config)
    if not pmids:
        return []

    records: list[LiteratureRecord] = []
    batch_size = literature_config["batch_size"]
    for pmid_batch in _chunks(pmids, batch_size):
        # EFetch accepts many IDs at once; batching keeps requests within NCBI limits.
        pubmed_root = fetch_pubmed_xml(pmid_batch, literature_config)
        if pubmed_root is None:
            continue
        for record in parse_pubmed_records(pubmed_root):
            records.append(enrich_with_pmc_full_text(record, literature_config))

    if save_to_database:
        with connect_database(config, project_root) as connection:
            initialize_literature_schema(connection)
            for record in records:
                upsert_literature_record(connection, record)

    return records


def _chunks(values: list[str], size: int) -> Iterable[list[str]]:
    """Yield fixed-size slices without copying the whole collection repeatedly."""
    for start in range(0, len(values), size):
        yield values[start : start + size]

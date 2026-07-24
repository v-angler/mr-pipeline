"""Literature-retrieval service operations."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from lit_mining.retrieval import retrieve_literature
from storage.literature import (
    create_literature_retrieval_run,
    initialize_literature_schema,
)

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]
ExistingConnectionFactory = Callable[[], sqlite3.Connection | None]


def retrieve(
    project_root: Path,
    *,
    config: dict[str, Any],
    query: str,
    max_records: int,
    save_to_database: bool,
    connection_factory: ConnectionFactory,
    existing_connection_factory: ExistingConnectionFactory,
) -> dict[str, Any]:
    """Retrieve literature and persist a reviewable retrieval batch."""
    config["literature"]["max_records"] = max_records
    records = retrieve_literature(
        query=query,
        config=config,
        save_to_database=save_to_database,
        project_root=project_root,
    )
    literature_ids = (
        _stored_record_ids(existing_connection_factory, records)
        if save_to_database
        else []
    )
    retrieval_run_id = (
        _store_retrieval_run(
            connection_factory,
            query=query,
            max_records=max_records,
            literature_ids=literature_ids,
        )
        if save_to_database
        else None
    )
    return {
        "query": query,
        "record_count": len(records),
        "saved": save_to_database,
        "literature_ids": literature_ids,
        "literature_retrieval_run_id": retrieval_run_id,
        "records": [
            {
                "pmid": record.pmid,
                "pmcid": record.pmcid,
                "title": record.title,
                "publication_year": record.publication_year,
                "section_count": len(record.sections),
            }
            for record in records
        ],
    }


def _stored_record_ids(
    connection_factory: ExistingConnectionFactory,
    records: list[Any],
) -> list[int]:
    if not records:
        return []
    connection = connection_factory()
    if connection is None:
        return []
    try:
        ids = []
        seen = set()
        for record in records:
            clauses = []
            params = []
            for column in ("pmid", "pmcid", "doi"):
                value = getattr(record, column, None)
                if value:
                    clauses.append(f"{column} = ?")
                    params.append(value)
            if not clauses:
                continue
            row = connection.execute(
                f"""
                SELECT id FROM literature_records
                WHERE {' OR '.join(clauses)}
                LIMIT 1
                """,
                tuple(params),
            ).fetchone()
            if row is None:
                continue
            literature_id = int(row[0])
            if literature_id not in seen:
                seen.add(literature_id)
                ids.append(literature_id)
        return ids
    finally:
        connection.close()


def _store_retrieval_run(
    connection_factory: ConnectionFactory,
    *,
    query: str,
    max_records: int,
    literature_ids: list[int],
) -> int | None:
    if not literature_ids:
        return None
    with connection_factory() as connection:
        initialize_literature_schema(connection)
        return create_literature_retrieval_run(
            connection,
            query=query,
            max_records=max_records,
            literature_ids=literature_ids,
            source_type="webui",
        )

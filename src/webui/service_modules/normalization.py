"""Entity-normalization service operations."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from typing import Any, Callable

from exposure_outcome import normalize_extracted_entities
from exposure_outcome.database import initialize_extraction_schema

from .extraction import normalization_config

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]


def run(
    *,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
    extraction_run_id: int,
    method_type: str,
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Run persisted entity normalization for an extraction run."""
    with connection_factory() as connection:
        initialize_extraction_schema(connection)
        normalizations = normalize_extracted_entities(
            connection,
            run_id=extraction_run_id,
            method_type=method_type,
            normalization_config=normalization_config(
                config,
                method_type,
                max_workers=max_workers,
            ),
            persist=True,
        )
    return {
        "extraction_run_id": extraction_run_id,
        "method_type": method_type,
        "normalization_count": len(normalizations),
    }

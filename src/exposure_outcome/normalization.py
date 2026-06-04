"""High-level entity normalization workflow for extracted entities."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from pipeline_config import load_config
from storage.database import connect_database

from .database import (
    initialize_extraction_schema,
    latest_extraction_run_id,
    load_entities_for_normalization,
    store_entity_normalizations,
)
from .models import EntityNormalization
from .normalizers import Normalizer, run_normalizer


def normalize_extracted_entities(
    connection: sqlite3.Connection | None = None,
    *,
    run_id: int | None = None,
    method_type: str = "gilda",
    config: dict[str, Any] | None = None,
    normalization_config: dict[str, Any] | None = None,
    normalizer: Normalizer | None = None,
    persist: bool = True,
    project_root: Path | None = None,
) -> list[EntityNormalization]:
    """Normalize extracted entities for an extraction run."""
    runtime_config = config
    if runtime_config is None and (connection is None or normalization_config is None):
        runtime_config = load_config()

    method_config = normalization_config
    if method_config is None:
        method_config = (
            (runtime_config or {}).get("entity_normalization", {})
            .get(method_type, {})
        )

    if connection is None:
        if runtime_config is None:
            runtime_config = load_config()
        with connect_database(runtime_config, project_root) as default_connection:
            return _normalize_from_database(
                default_connection,
                run_id=run_id,
                method_type=method_type,
                normalization_config=method_config,
                normalizer=normalizer,
                persist=persist,
            )

    return _normalize_from_database(
        connection,
        run_id=run_id,
        method_type=method_type,
        normalization_config=method_config,
        normalizer=normalizer,
        persist=persist,
    )


def _normalize_from_database(
    connection: sqlite3.Connection,
    *,
    run_id: int | None,
    method_type: str,
    normalization_config: dict[str, Any] | None,
    normalizer: Normalizer | None,
    persist: bool,
) -> list[EntityNormalization]:
    """Run normalization against an open database connection."""
    initialize_extraction_schema(connection)
    selected_run_id = run_id or latest_extraction_run_id(connection)
    if selected_run_id is None:
        return []

    targets = load_entities_for_normalization(connection, selected_run_id)
    normalizations = run_normalizer(
        targets,
        method_type=method_type,
        config=normalization_config,
        normalizer=normalizer,
    )

    if persist:
        store_entity_normalizations(connection, normalizations)

    return normalizations

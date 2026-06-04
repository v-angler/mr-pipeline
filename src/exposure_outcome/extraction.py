"""High-level Stage 2 exposure/outcome extraction workflow."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from storage.database import connect_database
from pipeline_config import load_config

from .database import (
    create_extraction_run,
    finish_extraction_run,
    initialize_extraction_schema,
    load_extraction_records,
    store_extraction_results,
)
from .extractors import Extractor, run_extractor
from .normalization import normalize_extracted_entities
from .normalizers import Normalizer
from .models import ExtractionResult, TextUnit


def extract_exposure_outcome_relations(
    connection: sqlite3.Connection | None = None,
    *,
    plain_text: str | None = None,
    method_type: str = "rule_based",
    config: dict[str, Any] | None = None,
    extraction_config: dict[str, Any] | None = None,
    extractor: Extractor | None = None,
    normalize_entities: bool = False,
    normalization_method_type: str = "gilda",
    normalization_config: dict[str, Any] | None = None,
    normalizer: Normalizer | None = None,
    persist: bool = True,
    model_name: str | None = None,
    project_root: Path | None = None,
) -> ExtractionResult:
    """Extract directional exposure/outcome relations from database or plain text input."""
    if plain_text is not None:
        text_units = [TextUnit(literature_id=None, section_id=None, label="plain text", text=plain_text)]
        result = run_extractor(
            text_units,
            method_type=method_type,
            config=extraction_config,
            extractor=extractor,
        )
        result.run_id = None
        return result

    if connection is None:
        runtime_config = config or load_config()
        with connect_database(runtime_config, project_root) as default_connection:
            return _extract_from_database(
                default_connection,
                method_type=method_type,
                extraction_config=extraction_config,
                extractor=extractor,
                normalize_entities=normalize_entities,
                normalization_method_type=normalization_method_type,
                normalization_config=normalization_config,
                normalizer=normalizer,
                persist=persist,
                model_name=model_name,
            )

    return _extract_from_database(
        connection,
        method_type=method_type,
        extraction_config=extraction_config,
        extractor=extractor,
        normalize_entities=normalize_entities,
        normalization_method_type=normalization_method_type,
        normalization_config=normalization_config,
        normalizer=normalizer,
        persist=persist,
        model_name=model_name,
    )


def _extract_from_database(
    connection: sqlite3.Connection,
    *,
    method_type: str,
    extraction_config: dict[str, Any] | None,
    extractor: Extractor | None,
    normalize_entities: bool,
    normalization_method_type: str,
    normalization_config: dict[str, Any] | None,
    normalizer: Normalizer | None,
    persist: bool,
    model_name: str | None,
) -> ExtractionResult:
    """Run extraction against an open database connection."""
    initialize_extraction_schema(connection)
    text_units = load_extraction_records(connection)

    if not persist:
        result = run_extractor(
            text_units,
            method_type=method_type,
            config=extraction_config,
            extractor=extractor,
        )
        result.run_id = None
        return result

    try:
        run_id = create_extraction_run(
            connection,
            method_type=method_type,
            config=extraction_config,
            record_count=len({unit.literature_id for unit in text_units if unit.literature_id is not None}),
            model_name=model_name,
        )
        result = run_extractor(
            text_units,
            method_type=method_type,
            config=extraction_config,
            extractor=extractor,
        )
        result.run_id = run_id
        store_extraction_results(connection, run_id, result)
        if normalize_entities:
            result.normalizations = normalize_extracted_entities(
                connection,
                run_id=run_id,
                method_type=normalization_method_type,
                normalization_config=normalization_config,
                normalizer=normalizer,
                persist=True,
            )
        return result
    except Exception:
        if "run_id" in locals():
            finish_extraction_run(connection, run_id, "failed")
        raise

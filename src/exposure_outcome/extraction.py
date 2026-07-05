"""High-level Stage 2 exposure/outcome extraction workflow."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from ai.clients import AIClient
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
    ai_client: AIClient | None = None,
    persist: bool = True,
    model_name: str | None = None,
    literature_id: int | None = None,
    literature_ids: list[int] | None = None,
    project_root: Path | None = None,
) -> ExtractionResult:
    """Extract directional exposure/outcome relations from database or plain text input."""
    runtime_config = config or (
        _load_runtime_config(project_root)
        if connection is None or method_type in {"ai", "llm"}
        else {}
    )
    if plain_text is not None:
        text_units = _plain_text_units(plain_text, method_type)
        result = run_extractor(
            text_units,
            method_type=method_type,
            config=_extractor_config(
                method_type=method_type,
                extraction_config=extraction_config,
                runtime_config=runtime_config,
                ai_client=ai_client,
                project_root=project_root,
            ),
            extractor=extractor,
        )
        result.run_id = None
        return result

    if connection is None:
        with connect_database(runtime_config, project_root) as default_connection:
            return _extract_from_database(
                default_connection,
                method_type=method_type,
                extraction_config=extraction_config,
                extractor=extractor,
                runtime_config=runtime_config,
                ai_client=ai_client,
                project_root=project_root,
                normalize_entities=normalize_entities,
                normalization_method_type=normalization_method_type,
                normalization_config=normalization_config,
                normalizer=normalizer,
                persist=persist,
                model_name=model_name,
                literature_id=literature_id,
                literature_ids=literature_ids,
            )

    return _extract_from_database(
        connection,
        method_type=method_type,
        extraction_config=extraction_config,
        extractor=extractor,
        runtime_config=runtime_config,
        ai_client=ai_client,
        project_root=project_root,
        normalize_entities=normalize_entities,
        normalization_method_type=normalization_method_type,
        normalization_config=normalization_config,
        normalizer=normalizer,
        persist=persist,
        model_name=model_name,
        literature_id=literature_id,
        literature_ids=literature_ids,
    )


def _plain_text_units(plain_text: str, method_type: str) -> list[TextUnit]:
    """Build transient text units, splitting AI input into smaller pasted parts."""
    if method_type not in {"ai", "llm"}:
        return [
            TextUnit(
                literature_id=None,
                section_id=None,
                label="plain text",
                text=plain_text,
            )
        ]

    parts = [part.strip() for part in re.split(r"\n\s*\n+", plain_text) if part.strip()]
    if not parts:
        return [
            TextUnit(
                literature_id=None,
                section_id=None,
                label="plain text",
                text=plain_text,
            )
        ]

    return [
        TextUnit(
            literature_id=None,
            section_id=None,
            label=f"plain text part {index}",
            text=part,
        )
        for index, part in enumerate(parts, start=1)
    ]


def _extract_from_database(
    connection: sqlite3.Connection,
    *,
    method_type: str,
    extraction_config: dict[str, Any] | None,
    extractor: Extractor | None,
    runtime_config: dict[str, Any],
    ai_client: AIClient | None,
    project_root: Path | None,
    normalize_entities: bool,
    normalization_method_type: str,
    normalization_config: dict[str, Any] | None,
    normalizer: Normalizer | None,
    persist: bool,
    model_name: str | None,
    literature_id: int | None,
    literature_ids: list[int] | None,
) -> ExtractionResult:
    """Run extraction against an open database connection."""
    initialize_extraction_schema(connection)
    text_units = load_extraction_records(
        connection,
        literature_id=literature_id,
        literature_ids=literature_ids,
    )

    if not persist:
        result = run_extractor(
            text_units,
            method_type=method_type,
            config=_extractor_config(
                method_type=method_type,
                extraction_config=extraction_config,
                runtime_config=runtime_config,
                ai_client=ai_client,
                project_root=project_root,
            ),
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
            config=_extractor_config(
                method_type=method_type,
                extraction_config=extraction_config,
                runtime_config=runtime_config,
                ai_client=ai_client,
                project_root=project_root,
            ),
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


def _extractor_config(
    *,
    method_type: str,
    extraction_config: dict[str, Any] | None,
    runtime_config: dict[str, Any],
    ai_client: AIClient | None,
    project_root: Path | None,
) -> dict[str, Any] | None:
    """Return method config plus in-memory runtime dependencies for AI methods."""
    if method_type not in {"ai", "llm"}:
        return extraction_config

    extractor_config = dict(extraction_config or {})
    extractor_config["_runtime_config"] = runtime_config
    extractor_config["_project_root"] = project_root
    if ai_client is not None:
        extractor_config["_ai_client"] = ai_client
    return extractor_config


def _load_runtime_config(project_root: Path | None) -> dict[str, Any]:
    if project_root is None:
        return load_config()
    return load_config(
        default_path=project_root / "config/default.yml",
        local_path=project_root / "config/local.yml",
    )

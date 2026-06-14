"""High-level entity normalization workflow for extracted entities."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from pipeline_config import load_config
from storage.database import connect_database

from .database import (
    create_normalization_run,
    finish_normalization_run,
    initialize_extraction_schema,
    latest_extraction_run_id,
    load_entities_for_normalization,
    store_entity_normalizations,
)
from .models import EntityNormalization, EntityNormalizationTarget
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
        method_config = _method_config(runtime_config or {}, method_type)

    if connection is None:
        if runtime_config is None:
            runtime_config = load_config()
        with connect_database(runtime_config, project_root) as default_connection:
            return _normalize_from_database(
                default_connection,
                run_id=run_id,
                method_type=method_type,
                normalization_config=method_config,
                runtime_config=runtime_config,
                project_root=project_root,
                normalizer=normalizer,
                persist=persist,
            )

    return _normalize_from_database(
        connection,
        run_id=run_id,
        method_type=method_type,
        normalization_config=method_config,
        runtime_config=runtime_config,
        project_root=project_root,
        normalizer=normalizer,
        persist=persist,
    )


def _normalize_from_database(
    connection: sqlite3.Connection,
    *,
    run_id: int | None,
    method_type: str,
    normalization_config: dict[str, Any] | None,
    runtime_config: dict[str, Any] | None,
    project_root: Path | None,
    normalizer: Normalizer | None,
    persist: bool,
) -> list[EntityNormalization]:
    """Run normalization against an open database connection."""
    initialize_extraction_schema(connection)
    selected_run_id = run_id or latest_extraction_run_id(connection)
    if selected_run_id is None:
        return []

    targets = load_entities_for_normalization(connection, selected_run_id)
    normalizer_config = _normalizer_call_config(
        connection,
        run_id=selected_run_id,
        method_type=method_type,
        normalization_config=normalization_config,
        runtime_config=runtime_config,
        project_root=project_root,
        targets=targets,
    )
    normalization_run_id = None
    if persist:
        normalization_run_id = create_normalization_run(
            connection,
            extraction_run_id=selected_run_id,
            method_type=method_type,
            config=normalization_config,
            entity_count=len(targets),
        )

    try:
        normalizations = run_normalizer(
            targets,
            method_type=method_type,
            config=normalizer_config,
            normalizer=normalizer,
        )
    except Exception:
        if normalization_run_id is not None:
            finish_normalization_run(connection, normalization_run_id, status="failed")
        raise

    normalizer_name = normalizations[0].normalizer_name if normalizations else method_type
    normalizer_version = normalizations[0].normalizer_version if normalizations else None

    if normalization_run_id is not None:
        store_entity_normalizations(connection, normalizations, normalization_run_id)
        finish_normalization_run(
            connection,
            normalization_run_id,
            status="completed",
            normalizer_name=normalizer_name,
            normalizer_version=normalizer_version,
            entity_count=len(normalizations),
        )

    return normalizations


def _method_config(runtime_config: dict[str, Any], method_type: str) -> dict[str, Any]:
    entity_config = runtime_config.get("entity_normalization", {})
    if not isinstance(entity_config, dict):
        return {}

    method_config = dict(entity_config.get(method_type, {}) or {})
    if method_type == "ai_gilda" and "gilda" not in method_config:
        method_config["gilda"] = dict(entity_config.get("gilda", {}) or {})
    return method_config


def _normalizer_call_config(
    connection: sqlite3.Connection,
    *,
    run_id: int,
    method_type: str,
    normalization_config: dict[str, Any] | None,
    runtime_config: dict[str, Any] | None,
    project_root: Path | None,
    targets: list[EntityNormalizationTarget],
) -> dict[str, Any] | None:
    call_config = dict(normalization_config or {})
    if method_type != "ai_gilda":
        return call_config

    if runtime_config is not None:
        call_config["_runtime_config"] = runtime_config
    if project_root is not None:
        call_config["_project_root"] = project_root
    call_config["_previous_accepted_by_text"] = _previous_accepted_by_text(
        connection,
        _target_entity_texts(targets),
    )
    return call_config


def _previous_accepted_by_text(
    connection: sqlite3.Connection,
    entity_texts: list[str],
) -> dict[str, list[dict[str, Any]]]:
    keys = sorted({text.strip().lower() for text in entity_texts if text.strip()})
    if not keys:
        return {}

    rows = []
    for chunk in _chunks(keys, 500):
        placeholders = ", ".join("?" for _ in chunk)
        rows.extend(
            connection.execute(
                f"""
                SELECT
                    extracted_entities.entity_text,
                    entity_normalizations.id,
                    entity_normalizations.matched_text,
                    entity_normalizations.normalized_name,
                    entity_normalizations.ontology_source,
                    entity_normalizations.ontology_id,
                    entity_normalizations.score,
                    entity_normalizations.match_status,
                    entity_normalizations.selection_method,
                    entity_normalizations.reasoning_summary
                FROM entity_normalizations
                JOIN extracted_entities
                    ON extracted_entities.id = entity_normalizations.entity_id
                WHERE entity_normalizations.match_status = 'accepted'
                  AND entity_normalizations.normalized_name IS NOT NULL
                  AND TRIM(entity_normalizations.normalized_name) != ''
                  AND LOWER(TRIM(extracted_entities.entity_text)) IN ({placeholders})
                ORDER BY entity_normalizations.id DESC
                """,
                tuple(chunk),
            ).fetchall()
        )

    grouped: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        key = str(row[0] or "").strip().lower()
        if not key:
            continue
        concept_key = (key, str(row[4] or ""), str(row[5] or ""))
        if concept_key in seen:
            continue
        seen.add(concept_key)
        grouped.setdefault(key, []).append(
            {
                "id": row[1],
                "matched_text": row[2],
                "normalized_name": row[3],
                "ontology_source": row[4],
                "ontology_id": row[5],
                "score": row[6],
                "match_status": row[7],
                "selection_method": row[8],
                "reasoning_summary": row[9],
            }
        )
    return grouped


def _target_entity_texts(targets: list[EntityNormalizationTarget]) -> list[str]:
    return [target.entity.entity_text for target in targets]


def _chunks(values: list[str], size: int):
    for index in range(0, len(values), size):
        yield values[index : index + size]

"""SQLite persistence for exposure/outcome extraction."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .models import EntityNormalization, EntityNormalizationTarget, ExtractedEntity, ExtractionResult, TextUnit


def initialize_extraction_schema(connection: sqlite3.Connection) -> None:
    """Create extraction metadata and result tables if they do not already exist."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS extraction_configs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            method_type TEXT NOT NULL,
            model_name TEXT,
            config_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS extraction_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            config_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            record_count INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (config_id) REFERENCES extraction_configs(id) ON DELETE RESTRICT
        );

        CREATE TABLE IF NOT EXISTS extracted_entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            extraction_run_id INTEGER NOT NULL,
            section_id INTEGER NOT NULL,
            entity_text TEXT NOT NULL,
            start_offset INTEGER NOT NULL,
            end_offset INTEGER NOT NULL,
            confidence REAL NOT NULL,
            FOREIGN KEY (extraction_run_id) REFERENCES extraction_runs(id) ON DELETE CASCADE,
            FOREIGN KEY (section_id) REFERENCES literature_sections(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS normalization_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            extraction_run_id INTEGER,
            method_type TEXT NOT NULL,
            normalizer_name TEXT NOT NULL,
            normalizer_version TEXT,
            config_json TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            entity_count INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (extraction_run_id) REFERENCES extraction_runs(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS entity_normalizations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            normalization_run_id INTEGER NOT NULL,
            entity_id INTEGER NOT NULL,
            matched_text TEXT,
            normalized_name TEXT,
            ontology_source TEXT,
            ontology_id TEXT,
            score REAL,
            match_status TEXT NOT NULL,
            selection_method TEXT,
            reasoning_summary TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (normalization_run_id) REFERENCES normalization_runs(id) ON DELETE CASCADE,
            FOREIGN KEY (entity_id) REFERENCES extracted_entities(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS exposure_outcome_relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            extraction_run_id INTEGER NOT NULL,
            exposure_entity_id INTEGER NOT NULL,
            outcome_entity_id INTEGER NOT NULL,
            confidence REAL NOT NULL,
            effect_sign TEXT NOT NULL DEFAULT 'unknown',
            status TEXT NOT NULL,
            FOREIGN KEY (extraction_run_id) REFERENCES extraction_runs(id) ON DELETE CASCADE,
            FOREIGN KEY (exposure_entity_id) REFERENCES extracted_entities(id) ON DELETE CASCADE,
            FOREIGN KEY (outcome_entity_id) REFERENCES extracted_entities(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS relation_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            relation_id INTEGER NOT NULL,
            section_id INTEGER NOT NULL,
            evidence_text TEXT NOT NULL,
            start_offset INTEGER NOT NULL,
            end_offset INTEGER NOT NULL,
            FOREIGN KEY (relation_id) REFERENCES exposure_outcome_relations(id) ON DELETE CASCADE,
            FOREIGN KEY (section_id) REFERENCES literature_sections(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_extraction_configs_method_type
        ON extraction_configs(method_type);

        CREATE INDEX IF NOT EXISTS idx_extraction_runs_config_id
        ON extraction_runs(config_id);

        CREATE INDEX IF NOT EXISTS idx_extraction_runs_status
        ON extraction_runs(status);

        CREATE INDEX IF NOT EXISTS idx_extracted_entities_run_id
        ON extracted_entities(extraction_run_id);

        CREATE INDEX IF NOT EXISTS idx_extracted_entities_section_id
        ON extracted_entities(section_id);

        CREATE INDEX IF NOT EXISTS idx_normalization_runs_extraction_run_id
        ON normalization_runs(extraction_run_id);

        CREATE INDEX IF NOT EXISTS idx_normalization_runs_method_type
        ON normalization_runs(method_type);

        CREATE INDEX IF NOT EXISTS idx_normalization_runs_status
        ON normalization_runs(status);

        CREATE INDEX IF NOT EXISTS idx_entity_normalizations_run_id
        ON entity_normalizations(normalization_run_id);

        CREATE INDEX IF NOT EXISTS idx_entity_normalizations_entity_id
        ON entity_normalizations(entity_id);

        CREATE INDEX IF NOT EXISTS idx_entity_normalizations_match_status
        ON entity_normalizations(match_status);

        CREATE INDEX IF NOT EXISTS idx_relations_run_id
        ON exposure_outcome_relations(extraction_run_id);

        CREATE INDEX IF NOT EXISTS idx_relations_exposure_entity_id
        ON exposure_outcome_relations(exposure_entity_id);

        CREATE INDEX IF NOT EXISTS idx_relations_outcome_entity_id
        ON exposure_outcome_relations(outcome_entity_id);

        CREATE INDEX IF NOT EXISTS idx_relations_status
        ON exposure_outcome_relations(status);

        CREATE INDEX IF NOT EXISTS idx_relation_evidence_relation_id
        ON relation_evidence(relation_id);

        CREATE INDEX IF NOT EXISTS idx_relation_evidence_section_id
        ON relation_evidence(section_id);
        """
    )
    _ensure_column(
        connection,
        table_name="exposure_outcome_relations",
        column_name="effect_sign",
        column_definition="TEXT NOT NULL DEFAULT 'unknown'",
    )
    _ensure_column(
        connection,
        table_name="entity_normalizations",
        column_name="normalization_run_id",
        column_definition="INTEGER",
    )
    _ensure_column(
        connection,
        table_name="entity_normalizations",
        column_name="selection_method",
        column_definition="TEXT",
    )
    _ensure_column(
        connection,
        table_name="entity_normalizations",
        column_name="reasoning_summary",
        column_definition="TEXT",
    )
    connection.commit()


def load_extraction_records(
    connection: sqlite3.Connection,
    *,
    literature_id: int | None = None,
    literature_ids: list[int] | None = None,
) -> list[TextUnit]:
    """Load persisted literature sections as Stage 2 extraction text units."""
    where_clause = ""
    params: tuple[int, ...] = ()
    if literature_id is not None:
        if literature_ids is not None:
            raise ValueError("Use either literature_id or literature_ids, not both")
        where_clause = "WHERE literature_records.id = ?"
        params = (literature_id,)
    elif literature_ids is not None:
        selected_ids = [int(value) for value in literature_ids]
        if not selected_ids:
            return []
        placeholders = ", ".join("?" for _ in selected_ids)
        where_clause = f"WHERE literature_records.id IN ({placeholders})"
        params = tuple(selected_ids)

    rows = connection.execute(
        f"""
        SELECT
            literature_records.id,
            literature_sections.id,
            literature_records.title,
            literature_sections.section_title,
            literature_sections.section_text
        FROM literature_records
        JOIN literature_sections
            ON literature_sections.literature_id = literature_records.id
        {where_clause}
        ORDER BY literature_records.id, literature_sections.section_order
        """,
        params,
    ).fetchall()
    return [
        TextUnit(
            literature_id=int(row[0]),
            section_id=int(row[1]),
            label=_text_unit_label(row[2], row[3]),
            text=row[4],
        )
        for row in rows
        if row[4]
    ]


def latest_extraction_run_id(connection: sqlite3.Connection) -> int | None:
    """Return the newest extraction run id, if any exists."""
    row = connection.execute(
        """
        SELECT id
        FROM extraction_runs
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    return int(row[0])


def load_entities_for_normalization(
    connection: sqlite3.Connection,
    run_id: int,
) -> list[EntityNormalizationTarget]:
    """Load extracted entities and one evidence context for an extraction run."""
    rows = connection.execute(
        """
        SELECT
            extracted_entities.id,
            extracted_entities.extraction_run_id,
            extracted_entities.section_id,
            extracted_entities.entity_text,
            extracted_entities.start_offset,
            extracted_entities.end_offset,
            extracted_entities.confidence,
            literature_records.id,
            literature_records.title,
            literature_sections.section_title,
            MIN(relation_evidence.evidence_text) AS context_text
        FROM extracted_entities
        JOIN literature_sections
            ON literature_sections.id = extracted_entities.section_id
        JOIN literature_records
            ON literature_records.id = literature_sections.literature_id
        LEFT JOIN exposure_outcome_relations
            ON exposure_outcome_relations.extraction_run_id = extracted_entities.extraction_run_id
           AND extracted_entities.id IN (
                exposure_outcome_relations.exposure_entity_id,
                exposure_outcome_relations.outcome_entity_id
           )
        LEFT JOIN relation_evidence
            ON relation_evidence.relation_id = exposure_outcome_relations.id
        WHERE extracted_entities.extraction_run_id = ?
        GROUP BY extracted_entities.id
        ORDER BY extracted_entities.id
        """,
        (run_id,),
    ).fetchall()

    targets = []
    for row in rows:
        text_unit = TextUnit(
            literature_id=int(row[7]),
            section_id=int(row[2]),
            label=_text_unit_label(row[8], row[9]),
            text=row[10] or "",
        )
        entity = ExtractedEntity(
            entity_text=row[3],
            start_offset=int(row[4]),
            end_offset=int(row[5]),
            confidence=float(row[6]),
            text_unit=text_unit,
            id=int(row[0]),
        )
        targets.append(
            EntityNormalizationTarget(
                entity=entity,
                context_text=row[10],
            )
        )

    return targets


def create_extraction_run(
    connection: sqlite3.Connection,
    method_type: str,
    config: dict[str, Any] | None = None,
    record_count: int = 0,
    model_name: str | None = None,
) -> int:
    """Create configuration and run metadata rows for a persisted extraction."""
    now = datetime.now(timezone.utc).isoformat()
    config_json = json.dumps(config or {}, sort_keys=True)
    config_id = _find_or_create_extraction_config(
        connection,
        method_type=method_type,
        model_name=model_name,
        config_json=config_json,
        created_at=now,
    )
    run_cursor = connection.execute(
        """
        INSERT INTO extraction_runs (config_id, status, started_at, record_count)
        VALUES (?, ?, ?, ?)
        """,
        (config_id, "running", now, record_count),
    )
    connection.commit()
    return int(run_cursor.lastrowid)


def create_normalization_run(
    connection: sqlite3.Connection,
    *,
    extraction_run_id: int | None = None,
    method_type: str,
    config: dict[str, Any] | None = None,
    normalizer_name: str | None = None,
    normalizer_version: str | None = None,
    entity_count: int = 0,
) -> int:
    """Create metadata for one entity normalization run."""
    now = datetime.now(timezone.utc).isoformat()
    cursor = connection.execute(
        """
        INSERT INTO normalization_runs (
            extraction_run_id, method_type, normalizer_name, normalizer_version,
            config_json, status, started_at, entity_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            extraction_run_id,
            method_type,
            normalizer_name or method_type,
            normalizer_version,
            json.dumps(config or {}, sort_keys=True),
            "running",
            now,
            entity_count,
        ),
    )
    connection.commit()
    return int(cursor.lastrowid)


def finish_normalization_run(
    connection: sqlite3.Connection,
    run_id: int,
    *,
    status: str,
    normalizer_name: str | None = None,
    normalizer_version: str | None = None,
    entity_count: int | None = None,
) -> None:
    """Update normalization run completion status and optional method metadata."""
    connection.execute(
        """
        UPDATE normalization_runs
        SET status = ?,
            finished_at = ?,
            normalizer_name = COALESCE(?, normalizer_name),
            normalizer_version = COALESCE(?, normalizer_version),
            entity_count = COALESCE(?, entity_count)
        WHERE id = ?
        """,
        (
            status,
            datetime.now(timezone.utc).isoformat(),
            normalizer_name,
            normalizer_version,
            entity_count,
            run_id,
        ),
    )
    connection.commit()


def _find_or_create_extraction_config(
    connection: sqlite3.Connection,
    *,
    method_type: str,
    model_name: str | None,
    config_json: str,
    created_at: str,
) -> int:
    """Reuse an existing config row when the method settings are identical."""
    row = connection.execute(
        """
        SELECT id
        FROM extraction_configs
        WHERE method_type = ?
          AND model_name IS ?
          AND config_json = ?
        LIMIT 1
        """,
        (method_type, model_name, config_json),
    ).fetchone()
    if row:
        return int(row[0])

    cursor = connection.execute(
        """
        INSERT INTO extraction_configs (method_type, model_name, config_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (method_type, model_name, config_json, created_at),
    )
    return int(cursor.lastrowid)


def store_extraction_results(
    connection: sqlite3.Connection,
    run_id: int,
    result: ExtractionResult,
) -> None:
    """Persist entity, relation, evidence rows and mark the run completed."""
    if result.normalizations:
        raise ValueError(
            "Persist extraction results first, then store entity normalizations through a normalization run"
        )

    for entity in result.entities:
        if entity.text_unit.section_id is None:
            raise ValueError("Persisted extracted entities require section provenance")
        cursor = connection.execute(
            """
            INSERT INTO extracted_entities (
                extraction_run_id, section_id, entity_text,
                start_offset, end_offset, confidence
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                entity.text_unit.section_id,
                entity.entity_text,
                entity.start_offset,
                entity.end_offset,
                entity.confidence,
            ),
        )
        entity.id = int(cursor.lastrowid)

    for relation in result.relations:
        if relation.exposure.id is None or relation.outcome.id is None:
            raise ValueError("Persisted relations require persisted exposure and outcome entities")
        cursor = connection.execute(
            """
            INSERT INTO exposure_outcome_relations (
                extraction_run_id, exposure_entity_id, outcome_entity_id,
                confidence, effect_sign, status
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                relation.exposure.id,
                relation.outcome.id,
                relation.confidence,
                relation.effect_sign,
                relation.status,
            ),
        )
        relation.id = int(cursor.lastrowid)

    for evidence in result.evidence:
        if evidence.relation.id is None or evidence.text_unit.section_id is None:
            raise ValueError("Persisted relation evidence requires relation and section provenance")
        cursor = connection.execute(
            """
            INSERT INTO relation_evidence (
                relation_id, section_id, evidence_text, start_offset, end_offset
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                evidence.relation.id,
                evidence.text_unit.section_id,
                evidence.evidence_text,
                evidence.start_offset,
                evidence.end_offset,
            ),
        )
        evidence.id = int(cursor.lastrowid)

    finish_extraction_run(connection, run_id, result.status)


def store_entity_normalizations(
    connection: sqlite3.Connection,
    normalizations: list[EntityNormalization],
    normalization_run_id: int,
) -> None:
    """Persist entity normalization rows."""
    now = datetime.now(timezone.utc).isoformat()
    for normalization in normalizations:
        if normalization.entity.id is None:
            raise ValueError("Persisted normalizations require a persisted entity")
        cursor = connection.execute(
            """
            INSERT INTO entity_normalizations (
                normalization_run_id, entity_id, matched_text, normalized_name,
                ontology_source, ontology_id, score, match_status,
                selection_method, reasoning_summary, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                normalization_run_id,
                normalization.entity.id,
                normalization.matched_text,
                normalization.normalized_name,
                normalization.ontology_source,
                normalization.ontology_id,
                normalization.score,
                normalization.match_status,
                normalization.selection_method,
                normalization.reasoning_summary,
                now,
            ),
        )
        normalization.id = int(cursor.lastrowid)
    connection.commit()


def finish_extraction_run(connection: sqlite3.Connection, run_id: int, status: str) -> None:
    """Update run completion status and finish time."""
    connection.execute(
        """
        UPDATE extraction_runs
        SET status = ?, finished_at = ?
        WHERE id = ?
        """,
        (status, datetime.now(timezone.utc).isoformat(), run_id),
    )
    connection.commit()


def _ensure_column(
    connection: sqlite3.Connection,
    *,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    """Add a column when an existing local SQLite table predates the schema."""
    columns = {
        row[1]
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name not in columns:
        connection.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
        )


def _text_unit_label(title: str | None, section_title: str | None) -> str:
    title_part = title or "untitled"
    if section_title:
        return f"{title_part}: {section_title}"
    return title_part

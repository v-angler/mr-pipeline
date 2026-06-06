"""Application services for the local WebUI."""

from __future__ import annotations

import copy
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from exposure_outcome import (
    extract_exposure_outcome_relations,
    normalize_extracted_entities,
)
from exposure_outcome.database import initialize_extraction_schema
from lit_mining.retrieval import retrieve_literature
from pipeline_config import load_config
from storage.database import connect_database
from storage.literature import initialize_literature_schema

REVIEW_STATUSES = ("correct", "broad", "wrong", "unsure")
DEFAULT_DATASETTE_URL = "http://127.0.0.1:8001"


def load_runtime_config(project_root: Path) -> dict[str, Any]:
    """Load project configuration from the requested project root."""
    return load_config(
        default_path=project_root / "config/default.yml",
        local_path=project_root / "config/local.yml",
    )


def database_info(project_root: Path) -> dict[str, Any]:
    """Return configured SQLite database path information without opening it."""
    config = load_runtime_config(project_root)
    database_url = config["paths"]["database_url"]
    database_path = _resolve_sqlite_path(database_url, project_root)
    return {
        "database_url": database_url,
        "database_path": database_path,
        "database_exists": database_path.exists(),
    }


def dashboard_data(project_root: Path) -> dict[str, Any]:
    """Collect high-level project and database status for the dashboard."""
    info = database_info(project_root)
    stats = {
        "literature_records": 0,
        "literature_sections": 0,
        "extraction_runs": 0,
        "normalization_runs": 0,
        "relations": 0,
        "normalizations": 0,
        "reviews": 0,
    }
    recent_extraction_runs: list[dict[str, Any]] = []
    recent_normalization_runs: list[dict[str, Any]] = []

    connection = _connect_existing(project_root)
    if connection is not None:
        try:
            for table_name, key in [
                ("literature_records", "literature_records"),
                ("literature_sections", "literature_sections"),
                ("extraction_runs", "extraction_runs"),
                ("normalization_runs", "normalization_runs"),
                ("exposure_outcome_relations", "relations"),
                ("entity_normalizations", "normalizations"),
                ("entity_normalization_reviews", "reviews"),
            ]:
                stats[key] = _table_count(connection, table_name)
            recent_extraction_runs = list_extraction_runs(project_root, limit=5)
            recent_normalization_runs = list_normalization_runs(project_root, limit=5)
        finally:
            connection.close()

    return {
        **info,
        "stats": stats,
        "recent_extraction_runs": recent_extraction_runs,
        "recent_normalization_runs": recent_normalization_runs,
    }


def retrieve_literature_from_form(
    project_root: Path,
    *,
    query: str,
    max_records: int,
    save_to_database: bool,
) -> dict[str, Any]:
    """Run literature retrieval from WebUI form values."""
    config = copy.deepcopy(load_runtime_config(project_root))
    config["literature"]["max_records"] = max_records
    records = retrieve_literature(
        query=query,
        config=config,
        save_to_database=save_to_database,
        project_root=project_root,
    )
    return {
        "query": query,
        "record_count": len(records),
        "saved": save_to_database,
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


def list_literature_records(
    project_root: Path,
    *,
    query: str = "",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List stored literature records with optional title/identifier search."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "literature_records"):
            return []
        like_query = f"%{query.strip()}%"
        rows = _safe_fetchall(
            connection,
            """
            SELECT
                literature_records.id,
                literature_records.pmid,
                literature_records.pmcid,
                literature_records.doi,
                literature_records.title,
                literature_records.available_text_level,
                literature_records.journal,
                literature_records.publication_year,
                COUNT(literature_sections.id) AS section_count
            FROM literature_records
            LEFT JOIN literature_sections
                ON literature_sections.literature_id = literature_records.id
            WHERE ? = ''
               OR literature_records.title LIKE ?
               OR COALESCE(literature_records.pmid, '') LIKE ?
               OR COALESCE(literature_records.pmcid, '') LIKE ?
               OR COALESCE(literature_records.doi, '') LIKE ?
            GROUP BY literature_records.id
            ORDER BY literature_records.id DESC
            LIMIT ?
            """,
            (query.strip(), like_query, like_query, like_query, like_query, limit),
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def literature_record_detail(
    project_root: Path, record_id: int
) -> dict[str, Any] | None:
    """Load one stored literature record and its child rows."""
    connection = _connect_existing(project_root)
    if connection is None:
        return None
    try:
        record = _safe_fetchone(
            connection,
            """
            SELECT *
            FROM literature_records
            WHERE id = ?
            """,
            (record_id,),
        )
        if record is None:
            return None
        sections = _safe_fetchall(
            connection,
            """
            SELECT id, section_type, section_order, section_title, section_text
            FROM literature_sections
            WHERE literature_id = ?
            ORDER BY section_order
            """,
            (record_id,),
        )
        terms = _safe_fetchall(
            connection,
            """
            SELECT term_type, term
            FROM literature_terms
            WHERE literature_id = ?
            ORDER BY term_type, term
            """,
            (record_id,),
        )
        authors = _safe_fetchall(
            connection,
            """
            SELECT authors.normalized_name, authors.last_name, authors.fore_name,
                   literature_authorships.author_order
            FROM literature_authorships
            JOIN authors
                ON authors.id = literature_authorships.author_id
            WHERE literature_authorships.literature_id = ?
            ORDER BY literature_authorships.author_order
            """,
            (record_id,),
        )
        return {
            "record": _row_dict(record),
            "sections": [_section_preview(_row_dict(row)) for row in sections],
            "terms": [_row_dict(row) for row in terms],
            "authors": [_row_dict(row) for row in authors],
        }
    finally:
        connection.close()


def run_plain_text_extraction(
    *,
    plain_text: str,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str = "",
    outcome_terms: str = "",
) -> dict[str, Any]:
    """Run transient extraction against pasted text."""
    result = extract_exposure_outcome_relations(
        plain_text=plain_text,
        method_type=method_type,
        extraction_config=_extraction_config(
            min_confidence=min_confidence,
            use_default_terms=use_default_terms,
            exposure_terms=exposure_terms,
            outcome_terms=outcome_terms,
        ),
        persist=False,
    )
    return _extraction_result_summary(result)


def run_database_extraction(
    project_root: Path,
    *,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str = "",
    outcome_terms: str = "",
    normalize_entities: bool = False,
    normalization_method_type: str = "noop",
) -> dict[str, Any]:
    """Run persisted extraction against stored literature sections."""
    config = load_runtime_config(project_root)
    normalization_config = _normalization_config(config, normalization_method_type)
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        initialize_extraction_schema(connection)
        result = extract_exposure_outcome_relations(
            connection,
            method_type=method_type,
            extraction_config=_extraction_config(
                min_confidence=min_confidence,
                use_default_terms=use_default_terms,
                exposure_terms=exposure_terms,
                outcome_terms=outcome_terms,
            ),
            normalize_entities=normalize_entities,
            normalization_method_type=normalization_method_type,
            normalization_config=normalization_config,
            persist=True,
        )
    return {
        **_extraction_result_summary(result),
        "run_id": result.run_id,
        "normalization_method_type": (
            normalization_method_type if normalize_entities else None
        ),
    }


def run_entity_normalization(
    project_root: Path,
    *,
    extraction_run_id: int,
    method_type: str,
) -> dict[str, Any]:
    """Run persisted entity normalization for an extraction run."""
    config = load_runtime_config(project_root)
    with _write_connection(project_root) as connection:
        initialize_extraction_schema(connection)
        normalizations = normalize_extracted_entities(
            connection,
            run_id=extraction_run_id,
            method_type=method_type,
            normalization_config=_normalization_config(config, method_type),
            persist=True,
        )
    return {
        "extraction_run_id": extraction_run_id,
        "method_type": method_type,
        "normalization_count": len(normalizations),
    }


def list_extraction_runs(
    project_root: Path, *, limit: int = 50
) -> list[dict[str, Any]]:
    """List recent extraction runs."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "extraction_runs"):
            return []
        rows = _safe_fetchall(
            connection,
            """
            SELECT
                extraction_runs.id,
                extraction_runs.status,
                extraction_runs.started_at,
                extraction_runs.finished_at,
                extraction_runs.record_count,
                extraction_configs.method_type,
                extraction_configs.model_name,
                COUNT(DISTINCT exposure_outcome_relations.id) AS relation_count,
                COUNT(DISTINCT extracted_entities.id) AS entity_count
            FROM extraction_runs
            LEFT JOIN extraction_configs
                ON extraction_configs.id = extraction_runs.config_id
            LEFT JOIN exposure_outcome_relations
                ON exposure_outcome_relations.extraction_run_id = extraction_runs.id
            LEFT JOIN extracted_entities
                ON extracted_entities.extraction_run_id = extraction_runs.id
            GROUP BY extraction_runs.id
            ORDER BY extraction_runs.id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def list_normalization_runs(
    project_root: Path, *, limit: int = 50
) -> list[dict[str, Any]]:
    """List recent entity normalization runs."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "normalization_runs"):
            return []
        review_join = ""
        review_count = "0 AS review_count"
        if _table_exists(connection, "entity_normalization_reviews"):
            review_join = """
            LEFT JOIN entity_normalization_reviews
                ON entity_normalization_reviews.entity_normalization_id = entity_normalizations.id
            """
            review_count = (
                "COUNT(DISTINCT entity_normalization_reviews.id) AS review_count"
            )
        rows = _safe_fetchall(
            connection,
            f"""
            SELECT
                normalization_runs.id,
                normalization_runs.extraction_run_id,
                normalization_runs.method_type,
                normalization_runs.normalizer_name,
                normalization_runs.normalizer_version,
                normalization_runs.status,
                normalization_runs.started_at,
                normalization_runs.finished_at,
                normalization_runs.entity_count,
                COUNT(DISTINCT entity_normalizations.id) AS result_count,
                {review_count}
            FROM normalization_runs
            LEFT JOIN entity_normalizations
                ON entity_normalizations.normalization_run_id = normalization_runs.id
            {review_join}
            GROUP BY normalization_runs.id
            ORDER BY normalization_runs.id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def normalization_page_data(
    project_root: Path,
    *,
    normalization_run_id: int | None = None,
) -> dict[str, Any]:
    """Collect normalization page data and one pending review item."""
    extraction_runs = list_extraction_runs(project_root, limit=100)
    normalization_runs = list_normalization_runs(project_root, limit=100)
    selected_run_id = normalization_run_id
    if selected_run_id is None and normalization_runs:
        selected_run_id = int(normalization_runs[0]["id"])

    review_counts = normalization_review_counts(project_root, selected_run_id)
    review_item = next_normalization_review_item(project_root, selected_run_id)
    return {
        "extraction_runs": extraction_runs,
        "normalization_runs": normalization_runs,
        "selected_normalization_run_id": selected_run_id,
        "review_counts": review_counts,
        "review_item": review_item,
        "review_statuses": REVIEW_STATUSES,
    }


def normalization_review_counts(
    project_root: Path,
    normalization_run_id: int | None,
) -> dict[str, Any]:
    """Count reviewed and unreviewed normalization rows."""
    empty = {
        "total": 0,
        "reviewed": 0,
        "unreviewed": 0,
        "by_status": {status: 0 for status in REVIEW_STATUSES},
    }
    if normalization_run_id is None:
        return empty

    connection = _connect_existing(project_root)
    if connection is None:
        return empty
    try:
        if not _table_exists(connection, "entity_normalizations"):
            return empty
        initialize_review_schema(connection)
        total = _safe_fetchone(
            connection,
            "SELECT COUNT(*) AS count FROM entity_normalizations WHERE normalization_run_id = ?",
            (normalization_run_id,),
        )
        reviewed = _safe_fetchone(
            connection,
            """
            SELECT COUNT(*) AS count
            FROM entity_normalizations
            JOIN entity_normalization_reviews
                ON entity_normalization_reviews.entity_normalization_id = entity_normalizations.id
            WHERE entity_normalizations.normalization_run_id = ?
            """,
            (normalization_run_id,),
        )
        status_rows = _safe_fetchall(
            connection,
            """
            SELECT entity_normalization_reviews.review_status, COUNT(*) AS count
            FROM entity_normalization_reviews
            JOIN entity_normalizations
                ON entity_normalizations.id = entity_normalization_reviews.entity_normalization_id
            WHERE entity_normalizations.normalization_run_id = ?
            GROUP BY entity_normalization_reviews.review_status
            """,
            (normalization_run_id,),
        )
        data = dict(empty)
        data["by_status"] = dict(empty["by_status"])
        data["total"] = int(total["count"]) if total else 0
        data["reviewed"] = int(reviewed["count"]) if reviewed else 0
        data["unreviewed"] = data["total"] - data["reviewed"]
        for row in status_rows:
            data["by_status"][row["review_status"]] = int(row["count"])
        return data
    finally:
        connection.close()


def next_normalization_review_item(
    project_root: Path,
    normalization_run_id: int | None,
) -> dict[str, Any] | None:
    """Return the next unreviewed entity normalization in a run."""
    if normalization_run_id is None:
        return None

    connection = _connect_existing(project_root)
    if connection is None:
        return None
    try:
        if not _table_exists(connection, "entity_normalizations"):
            return None
        initialize_review_schema(connection)
        row = _safe_fetchone(
            connection,
            """
            SELECT
                entity_normalizations.id AS normalization_id,
                entity_normalizations.normalization_run_id,
                entity_normalizations.matched_text,
                entity_normalizations.normalized_name,
                entity_normalizations.ontology_source,
                entity_normalizations.ontology_id,
                entity_normalizations.score,
                entity_normalizations.match_status,
                extracted_entities.id AS entity_id,
                extracted_entities.entity_text,
                extracted_entities.start_offset,
                extracted_entities.end_offset,
                extracted_entities.confidence AS entity_confidence,
                literature_records.title,
                literature_sections.section_title,
                literature_sections.section_type,
                literature_sections.section_text,
                MIN(relation_evidence.evidence_text) AS evidence_text
            FROM entity_normalizations
            JOIN extracted_entities
                ON extracted_entities.id = entity_normalizations.entity_id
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
            LEFT JOIN entity_normalization_reviews
                ON entity_normalization_reviews.entity_normalization_id = entity_normalizations.id
            WHERE entity_normalizations.normalization_run_id = ?
              AND entity_normalization_reviews.id IS NULL
            GROUP BY entity_normalizations.id
            ORDER BY
                CASE entity_normalizations.match_status
                    WHEN 'needs_review' THEN 0
                    WHEN 'variant_match' THEN 1
                    WHEN 'accepted' THEN 2
                    ELSE 3
                END,
                entity_normalizations.id
            LIMIT 1
            """,
            (normalization_run_id,),
        )
        if row is None:
            return None
        data = _row_dict(row)
        data["context"] = _context_snippet(
            data["section_text"],
            int(data["start_offset"]),
            int(data["end_offset"]),
        )
        return data
    finally:
        connection.close()


def save_normalization_review(
    project_root: Path,
    *,
    entity_normalization_id: int,
    review_status: str,
    review_note: str = "",
    reviewer: str = "",
) -> None:
    """Create or update a human review for one normalization result."""
    if review_status not in REVIEW_STATUSES:
        raise ValueError(f"Unsupported review status: {review_status}")

    now = datetime.now(timezone.utc).isoformat()
    with _write_connection(project_root) as connection:
        initialize_review_schema(connection)
        cursor = connection.execute(
            """
            UPDATE entity_normalization_reviews
            SET review_status = ?, review_note = ?, reviewer = ?, updated_at = ?
            WHERE entity_normalization_id = ?
            """,
            (
                review_status,
                review_note.strip() or None,
                reviewer.strip() or None,
                now,
                entity_normalization_id,
            ),
        )
        if cursor.rowcount == 0:
            connection.execute(
                """
                INSERT INTO entity_normalization_reviews (
                    entity_normalization_id, review_status, review_note,
                    reviewer, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_normalization_id,
                    review_status,
                    review_note.strip() or None,
                    reviewer.strip() or None,
                    now,
                    now,
                ),
            )
        connection.commit()


def list_relations(
    project_root: Path,
    *,
    extraction_run_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List persisted exposure-outcome relations with evidence."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "exposure_outcome_relations"):
            return []
        where = ""
        params: tuple[Any, ...]
        if extraction_run_id is None:
            params = (limit,)
        else:
            where = "WHERE exposure_outcome_relations.extraction_run_id = ?"
            params = (extraction_run_id, limit)
        rows = _safe_fetchall(
            connection,
            f"""
            SELECT
                exposure_outcome_relations.id,
                exposure_outcome_relations.extraction_run_id,
                exposure_outcome_relations.confidence,
                exposure_outcome_relations.effect_sign,
                exposure_outcome_relations.status,
                exposure.entity_text AS exposure_text,
                outcome.entity_text AS outcome_text,
                relation_evidence.evidence_text,
                literature_records.title,
                literature_sections.section_title
            FROM exposure_outcome_relations
            JOIN extracted_entities AS exposure
                ON exposure.id = exposure_outcome_relations.exposure_entity_id
            JOIN extracted_entities AS outcome
                ON outcome.id = exposure_outcome_relations.outcome_entity_id
            LEFT JOIN relation_evidence
                ON relation_evidence.relation_id = exposure_outcome_relations.id
            LEFT JOIN literature_sections
                ON literature_sections.id = relation_evidence.section_id
            LEFT JOIN literature_records
                ON literature_records.id = literature_sections.literature_id
            {where}
            ORDER BY exposure_outcome_relations.id DESC
            LIMIT ?
            """,
            params,
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def config_page_data(project_root: Path) -> dict[str, Any]:
    """Return masked merged config and local config status."""
    config = load_runtime_config(project_root)
    local_path = project_root / "config/local.yml"
    example_path = project_root / "config/local.example.yml"
    local_config = _read_optional_yaml(local_path)
    example_config = _read_optional_yaml(example_path)
    missing_local_keys = sorted(
        set(_flatten_keys(example_config)) - set(_flatten_keys(local_config))
    )
    return {
        "local_path": local_path,
        "local_exists": local_path.exists(),
        "missing_local_keys": missing_local_keys,
        "merged_config_yaml": yaml.safe_dump(
            _mask_sensitive_values(config),
            sort_keys=True,
            allow_unicode=False,
        ),
    }


def database_page_data(project_root: Path) -> dict[str, Any]:
    """Return data for the embedded Datasette page."""
    info = database_info(project_root)
    datasette_url = os.environ.get("MR_PIPELINE_DATASETTE_URL", DEFAULT_DATASETTE_URL)
    return {
        **info,
        "datasette_url": datasette_url.rstrip("/"),
        "datasette_command": f"datasette {info['database_path']} -p 8001",
    }


def initialize_review_schema(connection: sqlite3.Connection) -> None:
    """Create human review storage for entity normalization results."""
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS entity_normalization_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_normalization_id INTEGER NOT NULL UNIQUE,
            review_status TEXT NOT NULL,
            review_note TEXT,
            reviewer TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (entity_normalization_id)
                REFERENCES entity_normalizations(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_entity_normalization_reviews_status
        ON entity_normalization_reviews(review_status);

        CREATE INDEX IF NOT EXISTS idx_entity_normalization_reviews_normalization_id
        ON entity_normalization_reviews(entity_normalization_id);
        """)
    connection.commit()


@contextmanager
def _write_connection(project_root: Path):
    config = load_runtime_config(project_root)
    connection = connect_database(config, project_root)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()


def _connect_existing(project_root: Path) -> sqlite3.Connection | None:
    info = database_info(project_root)
    if not info["database_exists"]:
        return None
    connection = sqlite3.connect(info["database_path"])
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _resolve_sqlite_path(database_url: str, project_root: Path) -> Path:
    if not database_url.startswith("sqlite:///"):
        raise ValueError(f"Only sqlite:/// database URLs are supported: {database_url}")
    database_path = Path(database_url.removeprefix("sqlite:///"))
    if not database_path.is_absolute():
        database_path = project_root / database_path
    return database_path


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        LIMIT 1
        """,
        (table_name,),
    ).fetchone()
    return row is not None


def _table_count(connection: sqlite3.Connection, table_name: str) -> int:
    if not _table_exists(connection, table_name):
        return 0
    row = connection.execute(f"SELECT COUNT(*) AS count FROM {table_name}").fetchone()
    return int(row["count"]) if row else 0


def _safe_fetchall(
    connection: sqlite3.Connection,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[sqlite3.Row]:
    try:
        return list(connection.execute(sql, params).fetchall())
    except sqlite3.OperationalError:
        return []


def _safe_fetchone(
    connection: sqlite3.Connection,
    sql: str,
    params: tuple[Any, ...] = (),
) -> sqlite3.Row | None:
    try:
        return connection.execute(sql, params).fetchone()
    except sqlite3.OperationalError:
        return None


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _section_preview(section: dict[str, Any], max_length: int = 900) -> dict[str, Any]:
    text = section.get("section_text") or ""
    preview = text if len(text) <= max_length else f"{text[:max_length].rstrip()}..."
    return {**section, "section_preview": preview}


def _context_snippet(
    text: str, start: int, end: int, radius: int = 260
) -> dict[str, str]:
    before_start = max(0, start - radius)
    after_end = min(len(text), end + radius)
    return {
        "before": text[before_start:start],
        "mention": text[start:end],
        "after": text[end:after_end],
    }


def _extraction_config(
    *,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str,
    outcome_terms: str,
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "min_confidence": min_confidence,
        "use_default_terms": use_default_terms,
    }
    exposure_values = _split_terms(exposure_terms)
    outcome_values = _split_terms(outcome_terms)
    if exposure_values:
        config["exposure_terms"] = exposure_values
    if outcome_values:
        config["outcome_terms"] = outcome_values
    return config


def _split_terms(value: str) -> list[str]:
    terms: list[str] = []
    for chunk in value.replace(",", "\n").splitlines():
        term = chunk.strip()
        if term:
            terms.append(term)
    return terms


def _normalization_config(config: dict[str, Any], method_type: str) -> dict[str, Any]:
    if method_type == "gilda":
        return dict(config.get("entity_normalization", {}).get("gilda", {}))
    return {}


def _extraction_result_summary(result) -> dict[str, Any]:
    evidence_by_relation = {
        id(evidence.relation): evidence for evidence in result.evidence
    }
    return {
        "run_id": result.run_id,
        "status": result.status,
        "entity_count": len(result.entities),
        "relation_count": len(result.relations),
        "evidence_count": len(result.evidence),
        "normalization_count": len(result.normalizations),
        "entities": [
            {
                "entity_text": entity.entity_text,
                "confidence": entity.confidence,
                "label": entity.text_unit.label,
            }
            for entity in result.entities[:50]
        ],
        "relations": [
            {
                "exposure_text": relation.exposure.entity_text,
                "outcome_text": relation.outcome.entity_text,
                "confidence": relation.confidence,
                "effect_sign": relation.effect_sign,
                "status": relation.status,
                "evidence_text": (
                    evidence_by_relation[id(relation)].evidence_text
                    if id(relation) in evidence_by_relation
                    else None
                ),
            }
            for relation in result.relations[:50]
        ],
    }


def _read_optional_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        return {}
    return data


def _flatten_keys(data: dict[str, Any], prefix: str = "") -> list[str]:
    keys = []
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            keys.extend(_flatten_keys(value, path))
        else:
            keys.append(path)
    return keys


def _mask_sensitive_values(data: Any) -> Any:
    if isinstance(data, dict):
        masked = {}
        for key, value in data.items():
            lowered = str(key).lower()
            if any(
                token in lowered
                for token in ["key", "token", "secret", "password", "jwt"]
            ):
                masked[key] = "***"
            else:
                masked[key] = _mask_sensitive_values(value)
        return masked
    if isinstance(data, list):
        return [_mask_sensitive_values(value) for value in data]
    return data

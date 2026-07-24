"""Application services for the local WebUI."""

from __future__ import annotations

import copy
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from ai import create_ai_client, load_ai_config
from exposure_outcome import (
    extract_exposure_outcome_relations,
    normalize_extracted_entities,
)
from exposure_outcome.database import initialize_extraction_schema
from lit_mining.retrieval import retrieve_literature
from mr_analysis import (
    OpenGWASClient,
    TraitMatchTarget,
    initialize_mr_schema,
    mark_stale_mr_runs_failed,
    run_mr_analysis,
    summarize_mr_sensitivity,
)
from mr_evidence_context import (
    EvidenceContextCheckStatus,
    MREvidenceContextCheck,
    create_evidence_context_check,
    initialize_evidence_context_schema,
    load_evidence_context_check,
    mark_stale_evidence_context_checks_failed,
    run_evidence_context_check,
    run_existing_evidence_context_check,
    update_evidence_context_check,
)
from pipeline_runner import (
    JobContext,
    LocalJobCoordinator,
    PipelineRun,
    PipelineStage,
    PipelineStageRun,
    create_pipeline_run,
    enqueue_job,
    initialize_job_schema,
    initialize_pipeline_schema,
    list_jobs,
    list_pipeline_runs,
    list_pipeline_stage_runs,
    load_pipeline_run,
    run_serial_pipeline,
    request_job_cancellation,
)
from pipeline_config import load_config
from reporting import (
    create_report_artifact,
    generate_report_bundle,
    initialize_reporting_schema,
    list_report_artifacts,
    load_report_artifact,
)
from storage.database import connect_database
from storage.literature import (
    create_literature_retrieval_run,
    initialize_literature_schema,
)

DEFAULT_DATASETTE_URL = "http://127.0.0.1:8001"
DEFAULT_MR_BATCH_RELATION_LIMIT = 0
DEFAULT_MR_BATCH_WORKERS = 4
DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS = 2
DEFAULT_PIPELINE_LITERATURE_MAX_RECORDS = 5
DEFAULT_PIPELINE_MR_LIMIT = 20
DEFAULT_PIPELINE_EVIDENCE_CONTEXT_LIMIT = 5
DEFAULT_PIPELINE_MAX_CANDIDATES = 20
DEFAULT_PIPELINE_MAX_RESULTS_PER_QUERY = 20
DEFAULT_ALLOW_UNNORMALIZED_RELATIONS = False
DEFAULT_SKIP_EXISTING_MR_RUNS = True
DEFAULT_STALE_RUNNING_HOURS = 6
MAX_MR_BATCH_WORKERS = 32
MAX_EVIDENCE_CONTEXT_BATCH_WORKERS = 8
MR_DATASET_PAIR_STRATEGIES = {
    "ai_best_match",
    "top_ranked_pair",
    "all_accepted_pairs",
    "same_population_pairs",
}
MR_DATASET_PAIR_STRATEGY_OPTIONS = [
    ("ai_best_match", "AI best match"),
    ("top_ranked_pair", "Top ranked pair"),
]


def enqueue_workflow_job(
    project_root: Path,
    job_type: str,
    payload: dict[str, Any],
) -> int:
    """Persist work for the local coordinator."""
    config = load_runtime_config(project_root)
    with _write_connection(project_root) as connection:
        initialize_job_schema(connection)
        return enqueue_job(
            connection,
            job_type=job_type,
            payload=payload,
            max_attempts=int(config.get("jobs", {}).get("max_attempts", 2)),
        )


def create_job_coordinator(project_root: Path) -> LocalJobCoordinator:
    """Create the single-workstation persisted job coordinator."""
    config = load_runtime_config(project_root)

    def evidence_single(payload: dict[str, Any], context: JobContext):
        context.update_progress(stage="evidence_context", completed=0, total=1)
        result = complete_mr_evidence_context_check(
            project_root,
            int(payload["check_id"]),
        )
        context.checkpoint()
        context.update_progress(completed=1)
        return result

    def evidence_batch(payload: dict[str, Any], context: JobContext):
        return run_mr_evidence_context_batch_checks(
            project_root,
            [int(value) for value in payload["check_ids"]],
            max_workers=int(payload["max_workers"]),
            progress_callback=context.update_progress,
            is_cancelled=context.is_cancelled,
        )

    def mr_batch(payload: dict[str, Any], context: JobContext):
        return run_mr_batch_from_relations(
            project_root,
            **payload,
            progress_callback=context.update_progress,
            is_cancelled=context.is_cancelled,
        )

    def full_pipeline(payload: dict[str, Any], context: JobContext):
        return complete_full_pipeline_run(
            project_root,
            int(payload["pipeline_run_id"]),
            progress_callback=context.update_progress,
            is_cancelled=context.is_cancelled,
        )

    handlers = {
        "evidence_context_single": evidence_single,
        "evidence_context_batch": evidence_batch,
        "mr_batch": mr_batch,
        "full_pipeline": full_pipeline,
    }
    return LocalJobCoordinator(
        connection_factory=lambda: _write_connection(project_root),
        handlers=handlers,
        poll_interval_seconds=float(
            config.get("jobs", {}).get("poll_interval_seconds", 0.5)
        ),
    )


def workflow_jobs_page_data(project_root: Path) -> dict[str, Any]:
    with _write_connection(project_root) as connection:
        return {"jobs": list_jobs(connection, limit=100)}


def cancel_workflow_job(project_root: Path, job_id: int) -> bool:
    with _write_connection(project_root) as connection:
        return request_job_cancellation(connection, job_id)


def load_runtime_config(project_root: Path) -> dict[str, Any]:
    """Load project configuration from the requested project root."""
    config = load_config(
        default_path=project_root / "config/default.yml",
        local_path=project_root / "config/local.yml",
    )
    config["_project_root"] = str(project_root.resolve())
    return config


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


def cleanup_stale_running_records(
    project_root: Path,
    *,
    stale_after_hours: int = DEFAULT_STALE_RUNNING_HOURS,
) -> dict[str, int]:
    """Mark old running workflow rows as failed."""
    info = database_info(project_root)
    if not info["database_exists"]:
        return {"mr_runs": 0, "evidence_context_checks": 0}

    cutoff = _stale_cutoff(stale_after_hours)
    with _write_connection(project_root) as connection:
        initialize_mr_schema(connection)
        initialize_evidence_context_schema(connection)
        mr_count = mark_stale_mr_runs_failed(
            connection,
            started_before=cutoff,
            failure_message=(
                "MR run was still running after the stale-run cutoff. "
                "This usually means the worker stopped or an uncaught provider "
                "error interrupted the run."
            ),
        )
        check_count = mark_stale_evidence_context_checks_failed(
            connection,
            started_before=cutoff,
        )
    return {"mr_runs": mr_count, "evidence_context_checks": check_count}


def dashboard_data(project_root: Path) -> dict[str, Any]:
    """Collect high-level project and database status for the dashboard."""
    cleanup_stale_running_records(project_root)
    info = database_info(project_root)
    stats = {
        "literature_records": 0,
        "literature_sections": 0,
        "extraction_runs": 0,
        "normalization_runs": 0,
        "mr_runs": 0,
        "relations": 0,
        "normalizations": 0,
    }
    recent_extraction_runs: list[dict[str, Any]] = []
    recent_normalization_runs: list[dict[str, Any]] = []
    recent_mr_runs: list[dict[str, Any]] = []

    connection = _connect_existing(project_root)
    if connection is not None:
        try:
            for table_name, key in [
                ("literature_records", "literature_records"),
                ("literature_sections", "literature_sections"),
                ("extraction_runs", "extraction_runs"),
                ("normalization_runs", "normalization_runs"),
                ("mr_runs", "mr_runs"),
                ("exposure_outcome_relations", "relations"),
                ("entity_normalizations", "normalizations"),
            ]:
                stats[key] = _table_count(connection, table_name)
            recent_extraction_runs = list_extraction_runs(project_root, limit=5)
            recent_normalization_runs = list_normalization_runs(project_root, limit=5)
            recent_mr_runs = list_mr_runs(project_root, limit=5)
        finally:
            connection.close()

    return {
        **info,
        "stats": stats,
        "recent_extraction_runs": recent_extraction_runs,
        "recent_normalization_runs": recent_normalization_runs,
        "recent_mr_runs": recent_mr_runs,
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
    literature_ids = (
        _stored_literature_ids_for_records(project_root, records)
        if save_to_database
        else []
    )
    literature_retrieval_run_id = (
        _store_literature_retrieval_run(
            project_root,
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
        "literature_retrieval_run_id": literature_retrieval_run_id,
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


def _stored_literature_ids_for_records(
    project_root: Path,
    records: list[Any],
) -> list[int]:
    """Return database IDs for literature records that were just retrieved."""
    if not records:
        return []
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        ids: list[int] = []
        seen: set[int] = set()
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
            row = _safe_fetchone(
                connection,
                f"""
                SELECT id
                FROM literature_records
                WHERE {' OR '.join(clauses)}
                LIMIT 1
                """,
                tuple(params),
            )
            if row is None:
                continue
            literature_id = int(row["id"])
            if literature_id in seen:
                continue
            seen.add(literature_id)
            ids.append(literature_id)
        return ids
    finally:
        connection.close()


def _store_literature_retrieval_run(
    project_root: Path,
    *,
    query: str,
    max_records: int,
    literature_ids: list[int],
) -> int | None:
    if not literature_ids:
        return None
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        return create_literature_retrieval_run(
            connection,
            query=query,
            max_records=max_records,
            literature_ids=literature_ids,
            source_type="webui",
        )


def list_literature_retrieval_runs(
    project_root: Path,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Return recent saved literature retrieval batches."""
    _sync_literature_retrieval_runs(project_root)
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "literature_retrieval_runs"):
            return []
        rows = _safe_fetchall(
            connection,
            """
            SELECT
                literature_retrieval_runs.id,
                literature_retrieval_runs.source_type,
                literature_retrieval_runs.source_id,
                literature_retrieval_runs.query,
                literature_retrieval_runs.max_records,
                literature_retrieval_runs.record_count,
                literature_retrieval_runs.created_at,
                COUNT(literature_retrieval_run_records.literature_id) AS saved_count
            FROM literature_retrieval_runs
            LEFT JOIN literature_retrieval_run_records
                ON literature_retrieval_run_records.retrieval_run_id =
                   literature_retrieval_runs.id
            GROUP BY literature_retrieval_runs.id
            ORDER BY literature_retrieval_runs.id DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def literature_ids_for_retrieval_run(
    project_root: Path,
    retrieval_run_id: int,
) -> list[int]:
    """Return literature IDs stored for one retrieval batch."""
    _sync_literature_retrieval_runs(project_root)
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "literature_retrieval_run_records"):
            return []
        rows = _safe_fetchall(
            connection,
            """
            SELECT literature_id
            FROM literature_retrieval_run_records
            WHERE retrieval_run_id = ?
            ORDER BY record_order
            """,
            (retrieval_run_id,),
        )
        return [int(row["literature_id"]) for row in rows]
    finally:
        connection.close()


def _sync_literature_retrieval_runs(project_root: Path) -> None:
    """Ensure retrieval-run tables exist and backfill legacy pipeline retrievals."""
    existing_connection = _connect_existing(project_root)
    if existing_connection is None:
        return
    existing_connection.close()
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        if not _table_exists(connection, "pipeline_stage_runs"):
            return
        stages = _safe_fetchall(
            connection,
            """
            SELECT
                id,
                pipeline_run_id,
                output_json,
                started_at,
                finished_at
            FROM pipeline_stage_runs
            WHERE stage_name = 'literature_retrieval'
              AND status = 'completed'
            ORDER BY id
            """,
        )
        for stage in stages:
            output = _json_loads_mapping(stage["output_json"])
            literature_ids = [
                int(value)
                for value in output.get("literature_ids", [])
                if value is not None
            ]
            if not literature_ids:
                continue
            query = str(output.get("query") or "pipeline literature retrieval")
            create_literature_retrieval_run(
                connection,
                query=query,
                max_records=int(output.get("record_count") or len(literature_ids)),
                literature_ids=literature_ids,
                source_type="pipeline_run",
                source_id=int(stage["pipeline_run_id"]),
                created_at=stage["finished_at"] or stage["started_at"],
            )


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


def literature_extraction_source(
    project_root: Path, record_id: int
) -> dict[str, Any] | None:
    """Build plain-text extraction input from one stored literature record."""
    connection = _connect_existing(project_root)
    if connection is None:
        return None
    try:
        if not _table_exists(connection, "literature_records"):
            return None
        record = _safe_fetchone(
            connection,
            """
            SELECT id, pmid, pmcid, doi, title
            FROM literature_records
            WHERE id = ?
            """,
            (record_id,),
        )
        if record is None:
            return None
        sections = [
            _row_dict(row)
            for row in _safe_fetchall(
                connection,
                """
                SELECT section_type, section_order, section_title, section_text
                FROM literature_sections
                WHERE literature_id = ?
                ORDER BY section_order
                """,
                (record_id,),
            )
        ]
        text_parts = []
        for section in sections:
            text = (section.get("section_text") or "").strip()
            if not text:
                continue
            heading = (
                section.get("section_title")
                or section.get("section_type")
                or f"Section {section['section_order']}"
            )
            text_parts.append(f"{heading}\n{text}")
        plain_text = "\n\n".join(text_parts)
        return {
            **_row_dict(record),
            "section_count": len(sections),
            "text_section_count": len(text_parts),
            "character_count": len(plain_text),
            "plain_text": plain_text,
        }
    finally:
        connection.close()


def run_plain_text_extraction(
    project_root: Path,
    *,
    plain_text: str,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str = "",
    outcome_terms: str = "",
) -> dict[str, Any]:
    """Run transient extraction against pasted text."""
    config = load_runtime_config(project_root)
    result = extract_exposure_outcome_relations(
        plain_text=plain_text,
        method_type=method_type,
        config=config,
        extraction_config=_extraction_config(
            method_type=method_type,
            min_confidence=min_confidence,
            use_default_terms=use_default_terms,
            exposure_terms=exposure_terms,
            outcome_terms=outcome_terms,
        ),
        persist=False,
        project_root=project_root,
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
    normalization_max_workers: int | None = None,
    literature_id: int | None = None,
    literature_retrieval_run_id: int | None = None,
    literature_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Run persisted extraction against stored literature sections."""
    if literature_retrieval_run_id is not None:
        if literature_id is not None or literature_ids is not None:
            raise ValueError(
                "Use either literature_id, literature_retrieval_run_id, "
                "or literature_ids."
            )
        literature_ids = literature_ids_for_retrieval_run(
            project_root,
            literature_retrieval_run_id,
        )
        if not literature_ids:
            raise ValueError(
                f"Literature retrieval run {literature_retrieval_run_id} "
                "has no saved literature records."
            )
    config = load_runtime_config(project_root)
    normalization_config = _normalization_config(
        config,
        normalization_method_type,
        max_workers=normalization_max_workers,
    )
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        initialize_extraction_schema(connection)
        result = extract_exposure_outcome_relations(
            connection,
            method_type=method_type,
            config=config,
            extraction_config=_extraction_config(
                method_type=method_type,
                min_confidence=min_confidence,
                use_default_terms=use_default_terms,
                exposure_terms=exposure_terms,
                outcome_terms=outcome_terms,
            ),
            normalize_entities=normalize_entities,
            normalization_method_type=normalization_method_type,
            normalization_config=normalization_config,
            persist=True,
            literature_id=literature_id,
            literature_ids=literature_ids,
            project_root=project_root,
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
    max_workers: int | None = None,
) -> dict[str, Any]:
    """Run persisted entity normalization for an extraction run."""
    config = load_runtime_config(project_root)
    with _write_connection(project_root) as connection:
        initialize_extraction_schema(connection)
        normalizations = normalize_extracted_entities(
            connection,
            run_id=extraction_run_id,
            method_type=method_type,
            normalization_config=_normalization_config(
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


def run_mr_analysis_from_form(
    project_root: Path,
    *,
    relation_id: int | None = None,
    exposure_text: str,
    outcome_text: str,
    exposure_normalized_name: str = "",
    outcome_normalized_name: str = "",
    evidence_text: str = "",
    dataset_pair_strategy: str = "ai_best_match",
    population: str = "",
    max_generated_queries: int | None = None,
    max_refinement_rounds: int | None = None,
    max_candidates: int | None = DEFAULT_PIPELINE_MAX_CANDIDATES,
    max_results_per_query: int | None = DEFAULT_PIPELINE_MAX_RESULTS_PER_QUERY,
    use_cache: bool = True,
    persist_mr_run: bool | None = None,
    run_methods: bool = False,
) -> dict[str, Any]:
    """Run transient MR analysis from WebUI form values."""
    if persist_mr_run is None:
        persist_mr_run = relation_id is not None

    config = copy.deepcopy(load_runtime_config(project_root))
    gwas_config = config.setdefault("gwas", {})
    trait_search_config = gwas_config.setdefault("trait_search", {})
    _apply_trait_search_override(
        trait_search_config,
        "max_generated_queries",
        max_generated_queries,
    )
    _apply_trait_search_override(
        trait_search_config,
        "max_refinement_rounds",
        max_refinement_rounds,
    )
    resolved_dataset_pair_strategy = _resolve_dataset_pair_strategy(
        dataset_pair_strategy,
        config,
    )
    mr_config = config.setdefault("mr", {})
    mr_config["dataset_pair_strategy"] = resolved_dataset_pair_strategy
    resolved_population = _resolve_population_preference(population)
    resolved_max_candidates = _resolve_candidate_limit(
        max_candidates,
        trait_search_config,
    )
    relation_context = None
    if relation_id is not None:
        with _write_connection(project_root) as connection:
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            relation_context = _relation_context(connection, relation_id)
        if relation_context is None:
            raise ValueError(f"Relation not found: {relation_id}")

        exposure_normalized_name = (
            exposure_normalized_name
            or relation_context.get("exposure_normalized_name")
            or ""
        )
        outcome_normalized_name = (
            outcome_normalized_name
            or relation_context.get("outcome_normalized_name")
            or ""
        )
        evidence_text = evidence_text or relation_context.get("evidence_text") or ""
        exposure_text = exposure_text or relation_context.get("exposure_text") or ""
        outcome_text = outcome_text or relation_context.get("outcome_text") or ""

    exposure = TraitMatchTarget(
        role="exposure",
        entity_text=exposure_text.strip(),
        normalized_name=exposure_normalized_name.strip() or None,
        evidence_text=evidence_text.strip() or None,
    )
    outcome = TraitMatchTarget(
        role="outcome",
        entity_text=outcome_text.strip(),
        normalized_name=outcome_normalized_name.strip() or None,
        evidence_text=evidence_text.strip() or None,
    )
    client = OpenGWASClient.from_config(config, project_root)
    ai_client = None
    if (
        resolved_dataset_pair_strategy == "ai_best_match"
        and config.get("ai", {}).get("enabled")
    ):
        ai_client = create_ai_client(config)
    if persist_mr_run:
        with _write_connection(project_root) as connection:
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            result = run_mr_analysis(
                relation_id=relation_id,
                connection=connection,
                exposure=exposure,
                outcome=outcome,
                search_client=client,
                analysis_client=client if run_methods else None,
                ai_client=ai_client,
                config=config,
                max_candidates=resolved_max_candidates,
                max_results_per_query=max_results_per_query,
                population=resolved_population,
                use_cache=use_cache,
                persist=True,
                run_methods=run_methods,
            )
    else:
        result = run_mr_analysis(
            relation_id=relation_id,
            exposure=exposure,
            outcome=outcome,
            search_client=client,
            analysis_client=client if run_methods else None,
            ai_client=ai_client,
            config=config,
            max_candidates=resolved_max_candidates,
            max_results_per_query=max_results_per_query,
            population=resolved_population,
            use_cache=use_cache,
            run_methods=run_methods,
        )
    return {
        **_mr_workflow_summary(result, client.last_allowance_headers),
        "relation": relation_context,
    }


def run_mr_batch_from_relations(
    project_root: Path,
    *,
    extraction_run_id: int | None = None,
    limit: int = DEFAULT_MR_BATCH_RELATION_LIMIT,
    allow_unnormalized_relations: bool = DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
    dataset_pair_strategy: str = "ai_best_match",
    population: str = "",
    max_generated_queries: int | None = None,
    max_refinement_rounds: int | None = None,
    max_candidates: int | None = None,
    max_results_per_query: int | None = None,
    use_cache: bool = True,
    run_methods: bool = False,
    max_workers: int = DEFAULT_MR_BATCH_WORKERS,
    skip_existing_mr_runs: bool = DEFAULT_SKIP_EXISTING_MR_RUNS,
    progress_callback: Callable[..., None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run persisted MR analysis for MR-ready relations."""
    relations = list_relations(
        project_root,
        extraction_run_id=extraction_run_id,
        limit=int(limit),
        allow_unnormalized_relations=allow_unnormalized_relations,
    )
    ready_relations = [
        relation for relation in relations if relation.get("mr_readiness") == "ready"
    ]
    existing_mr_run_ids_by_relation = (
        _latest_mr_run_ids_by_relation(
            project_root,
            [int(relation["id"]) for relation in ready_relations],
        )
        if skip_existing_mr_runs
        else {}
    )
    runnable_relations = [
        relation
        for relation in ready_relations
        if int(relation["id"]) not in existing_mr_run_ids_by_relation
    ]
    worker_count = _bounded_worker_count(max_workers)
    batch_config = {
        "extraction_run_id": extraction_run_id,
        "limit": limit,
        "allow_unnormalized_relations": allow_unnormalized_relations,
        "dataset_pair_strategy": dataset_pair_strategy,
        "population": population,
        "max_generated_queries": max_generated_queries,
        "max_refinement_rounds": max_refinement_rounds,
        "max_candidates": max_candidates,
        "max_results_per_query": max_results_per_query,
        "use_cache": use_cache,
        "run_methods": run_methods,
        "max_workers": worker_count,
        "skip_existing_mr_runs": skip_existing_mr_runs,
    }
    batch_run_id = _create_mr_batch_run(
        project_root,
        extraction_run_id=extraction_run_id,
        config=batch_config,
    )
    if progress_callback is not None:
        progress_callback(
            stage="mr_batch",
            completed=0,
            total=len(runnable_relations),
            batch_run_id=batch_run_id,
        )

    def run_one(relation: dict[str, Any]) -> dict[str, Any]:
        relation_id = int(relation["id"])
        item = {
            "relation_id": relation_id,
            "exposure_text": relation.get("exposure_text", ""),
            "outcome_text": relation.get("outcome_text", ""),
            "status": "pending",
            "workflow_status": None,
            "mr_run_id": None,
            "failure_reason": None,
            "failure_message": None,
        }
        try:
            result = run_mr_analysis_from_form(
                project_root,
                relation_id=relation_id,
                exposure_text="",
                outcome_text="",
                dataset_pair_strategy=dataset_pair_strategy,
                population=population,
                max_generated_queries=max_generated_queries,
                max_refinement_rounds=max_refinement_rounds,
                max_candidates=max_candidates,
                max_results_per_query=max_results_per_query,
                use_cache=use_cache,
                persist_mr_run=True,
                run_methods=run_methods,
            )
            workflow_status = result.get("status")
            item.update(
                {
                    "status": "failed" if workflow_status == "failed" else "success",
                    "workflow_status": workflow_status,
                    "mr_run_id": result.get("mr_run_id"),
                    "failure_reason": result.get("failure_reason"),
                    "failure_message": result.get("failure_message"),
                }
            )
        except Exception as error:
            item.update(
                {
                    "status": "failed",
                    "failure_reason": type(error).__name__,
                    "failure_message": str(error),
                }
            )
        return item

    runnable_items: list[dict[str, Any] | None] = [None] * len(runnable_relations)
    completed_count = 0
    cancelled = False
    if runnable_relations:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for start in range(0, len(runnable_relations), worker_count):
                if is_cancelled is not None and is_cancelled():
                    cancelled = True
                    break
                chunk = runnable_relations[start : start + worker_count]
                future_to_index = {
                    executor.submit(run_one, relation): start + offset
                    for offset, relation in enumerate(chunk)
                }
                for future in as_completed(future_to_index):
                    runnable_items[future_to_index[future]] = future.result()
                    completed_count += 1
                    if progress_callback is not None:
                        progress_callback(
                            completed=completed_count,
                            total=len(runnable_relations),
                        )

    runnable_items_by_relation = {
        int(item["relation_id"]): item for item in runnable_items if item is not None
    }
    completed_items: list[dict[str, Any]] = []
    for relation in ready_relations:
        relation_id = int(relation["id"])
        existing_mr_run_id = existing_mr_run_ids_by_relation.get(relation_id)
        if existing_mr_run_id is not None:
            completed_items.append(
                {
                    "relation_id": relation_id,
                    "exposure_text": relation.get("exposure_text", ""),
                    "outcome_text": relation.get("outcome_text", ""),
                    "status": "skipped",
                    "workflow_status": "existing_mr_run",
                    "mr_run_id": existing_mr_run_id,
                    "failure_reason": None,
                    "failure_message": None,
                }
            )
        elif relation_id in runnable_items_by_relation:
            completed_items.append(runnable_items_by_relation[relation_id])
        else:
            completed_items.append(
                {
                    "relation_id": relation_id,
                    "exposure_text": relation.get("exposure_text", ""),
                    "outcome_text": relation.get("outcome_text", ""),
                    "status": "cancelled",
                    "workflow_status": "cancelled",
                    "mr_run_id": None,
                    "failure_reason": "job_cancelled",
                    "failure_message": "MR batch was cancelled before this item.",
                }
            )

    success_count = sum(1 for item in completed_items if item["status"] == "success")
    failed_count = sum(1 for item in completed_items if item["status"] == "failed")
    workflow_completed_count = sum(
        1 for item in completed_items if item.get("workflow_status") == "completed"
    )
    workflow_failed_count = sum(
        1
        for item in completed_items
        if item["status"] == "failed" or item.get("workflow_status") == "failed"
    )

    not_ready_skipped_count = len(relations) - len(ready_relations)
    existing_mr_run_skipped_count = len(existing_mr_run_ids_by_relation)

    result = {
        "status": "cancelled" if cancelled else "completed",
        "batch_run_id": batch_run_id,
        "scope_relation_count": len(relations),
        "ready_count": len(ready_relations),
        "attempted_count": completed_count,
        "cancelled_count": sum(
            1 for item in completed_items if item["status"] == "cancelled"
        ),
        "not_ready_skipped_count": not_ready_skipped_count,
        "existing_mr_run_skipped_count": existing_mr_run_skipped_count,
        "skipped_count": not_ready_skipped_count + existing_mr_run_skipped_count,
        "success_count": success_count,
        "failed_count": failed_count,
        "workflow_completed_count": workflow_completed_count,
        "workflow_failed_count": workflow_failed_count,
        "items": completed_items,
        "extraction_run_id": extraction_run_id,
        "limit": limit,
        "allow_unnormalized_relations": allow_unnormalized_relations,
        "dataset_pair_strategy": dataset_pair_strategy,
        "population": population,
        "run_methods": run_methods,
        "max_workers": worker_count,
        "skip_existing_mr_runs": skip_existing_mr_runs,
    }
    _finish_mr_batch_run(project_root, batch_run_id, result)
    return result


def _latest_mr_run_ids_by_relation(
    project_root: Path,
    relation_ids: list[int],
) -> dict[int, int]:
    """Return a reusable persisted MR run ID for each relation."""
    if not relation_ids:
        return {}
    try:
        connection = _connect_existing(project_root)
    except (FileNotFoundError, KeyError, ValueError, sqlite3.Error):
        return {}
    if connection is None:
        return {}
    try:
        if not _table_exists(connection, "mr_runs"):
            return {}
        found: dict[int, int] = {}
        unique_relation_ids = sorted(set(relation_ids))
        chunk_size = 900
        for start in range(0, len(unique_relation_ids), chunk_size):
            chunk = unique_relation_ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            rows = _safe_fetchall(
                connection,
                f"""
                SELECT relation_id, id AS mr_run_id, status
                FROM mr_runs
                WHERE relation_id IN ({placeholders})
                ORDER BY
                    relation_id,
                    CASE WHEN status = 'completed' THEN 0 ELSE 1 END,
                    id DESC
                """,
                tuple(chunk),
            )
            for row in rows:
                if row["relation_id"] is None or row["mr_run_id"] is None:
                    continue
                relation_id = int(row["relation_id"])
                if relation_id not in found:
                    found[relation_id] = int(row["mr_run_id"])
        return found
    finally:
        connection.close()


def _initialize_mr_batch_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS mr_batch_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            extraction_run_id INTEGER,
            status TEXT NOT NULL,
            config_json TEXT NOT NULL,
            summary_json TEXT NOT NULL DEFAULT '{}',
            started_at TEXT NOT NULL,
            finished_at TEXT,
            FOREIGN KEY (extraction_run_id)
                REFERENCES extraction_runs(id)
                ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_mr_batch_runs_extraction_run_id
            ON mr_batch_runs(extraction_run_id);
        CREATE INDEX IF NOT EXISTS idx_mr_batch_runs_status
            ON mr_batch_runs(status);
        CREATE INDEX IF NOT EXISTS idx_mr_batch_runs_started_at
            ON mr_batch_runs(started_at);

        CREATE TABLE IF NOT EXISTS mr_batch_run_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mr_batch_run_id INTEGER NOT NULL,
            item_order INTEGER NOT NULL,
            relation_id INTEGER NOT NULL,
            mr_run_id INTEGER,
            status TEXT NOT NULL,
            workflow_status TEXT,
            failure_reason TEXT,
            failure_message TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (mr_batch_run_id)
                REFERENCES mr_batch_runs(id)
                ON DELETE CASCADE,
            FOREIGN KEY (relation_id)
                REFERENCES exposure_outcome_relations(id)
                ON DELETE CASCADE,
            FOREIGN KEY (mr_run_id)
                REFERENCES mr_runs(id)
                ON DELETE SET NULL,
            UNIQUE(mr_batch_run_id, item_order)
        );

        CREATE INDEX IF NOT EXISTS idx_mr_batch_run_items_batch
            ON mr_batch_run_items(mr_batch_run_id);
        CREATE INDEX IF NOT EXISTS idx_mr_batch_run_items_relation
            ON mr_batch_run_items(relation_id);
        CREATE INDEX IF NOT EXISTS idx_mr_batch_run_items_mr_run
            ON mr_batch_run_items(mr_run_id);
        CREATE INDEX IF NOT EXISTS idx_mr_batch_run_items_status
            ON mr_batch_run_items(status);
        """
    )
    connection.commit()


def _create_mr_batch_run(
    project_root: Path,
    *,
    extraction_run_id: int | None,
    config: dict[str, Any],
) -> int | None:
    try:
        with _write_connection(project_root) as connection:
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            _initialize_mr_batch_schema(connection)
            cursor = connection.execute(
                """
                INSERT INTO mr_batch_runs (
                    extraction_run_id, status, config_json, summary_json,
                    started_at
                )
                VALUES (?, 'running', ?, '{}', ?)
                """,
                (
                    extraction_run_id,
                    json.dumps(config, sort_keys=True),
                    _utc_now_iso(),
                ),
            )
            connection.commit()
            return int(cursor.lastrowid)
    except (FileNotFoundError, KeyError, ValueError, sqlite3.Error):
        return None


def _finish_mr_batch_run(
    project_root: Path,
    batch_run_id: int | None,
    result: dict[str, Any],
) -> None:
    if batch_run_id is None:
        return
    summary = {key: value for key, value in result.items() if key != "items"}
    try:
        with _write_connection(project_root) as connection:
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            _initialize_mr_batch_schema(connection)
            connection.execute(
                """
                UPDATE mr_batch_runs
                SET status = ?,
                    summary_json = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    str(result.get("status") or "completed"),
                    json.dumps(summary, sort_keys=True),
                    _utc_now_iso(),
                    batch_run_id,
                ),
            )
            for index, item in enumerate(result.get("items", []), start=1):
                connection.execute(
                    """
                    INSERT INTO mr_batch_run_items (
                        mr_batch_run_id, item_order, relation_id, mr_run_id,
                        status, workflow_status, failure_reason,
                        failure_message, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        batch_run_id,
                        index,
                        int(item["relation_id"]),
                        (
                            int(item["mr_run_id"])
                            if item.get("mr_run_id") is not None
                            else None
                        ),
                        str(item.get("status") or ""),
                        item.get("workflow_status"),
                        item.get("failure_reason"),
                        item.get("failure_message"),
                        _utc_now_iso(),
                    ),
                )
            connection.commit()
    except (FileNotFoundError, KeyError, ValueError, sqlite3.Error):
        return


def mr_analysis_page_data(
    project_root: Path,
    *,
    relation_id: int | None = None,
) -> dict[str, Any]:
    """Return optional relation context for the MR analysis form."""
    relation = None
    if relation_id is not None:
        connection = _connect_existing(project_root)
        if connection is not None:
            try:
                relation = _relation_context(connection, relation_id)
            finally:
                connection.close()
    return {
        "relation_id": relation_id if relation is not None else None,
        "relation": relation,
        "exposure_text": relation.get("exposure_text", "") if relation else "",
        "outcome_text": relation.get("outcome_text", "") if relation else "",
        "exposure_normalized_name": (
            relation.get("exposure_normalized_name", "") if relation else ""
        ),
        "outcome_normalized_name": (
            relation.get("outcome_normalized_name", "") if relation else ""
        ),
        "evidence_text": relation.get("evidence_text", "") if relation else "",
        "persist_mr_run": relation is not None,
    }


def list_gwas_population_options(project_root: Path) -> list[str]:
    """Return known GWAS dataset populations already stored locally."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "gwas_datasets"):
            return []
        rows = _safe_fetchall(
            connection,
            """
            SELECT DISTINCT population
            FROM gwas_datasets
            WHERE population IS NOT NULL
              AND TRIM(population) != ''
            ORDER BY population COLLATE NOCASE
            """,
        )
        return [str(row["population"]) for row in rows]
    finally:
        connection.close()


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
        rows = _safe_fetchall(
            connection,
            """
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
                COUNT(DISTINCT entity_normalizations.id) AS result_count
            FROM normalization_runs
            LEFT JOIN entity_normalizations
                ON entity_normalizations.normalization_run_id = normalization_runs.id
            GROUP BY normalization_runs.id
            ORDER BY normalization_runs.id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def list_mr_runs(project_root: Path, *, limit: int = 50) -> list[dict[str, Any]]:
    """List recent MR analysis runs."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "mr_runs"):
            return []
        rows = _safe_fetchall(
            connection,
            """
            SELECT
                mr_runs.id,
                mr_runs.relation_id,
                mr_runs.status,
                mr_runs.failure_reason,
                mr_runs.started_at,
                mr_runs.finished_at,
                mr_runs.instrument_count,
                mr_runs.harmonized_snp_count,
                COUNT(DISTINCT mr_results.id) AS result_count
            FROM mr_runs
            LEFT JOIN mr_results
                ON mr_results.mr_run_id = mr_runs.id
            GROUP BY mr_runs.id
            ORDER BY mr_runs.id DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [_row_dict(row) for row in rows]
    finally:
        connection.close()


def mr_run_detail(project_root: Path, run_id: int) -> dict[str, Any] | None:
    """Load one persisted MR run and its selected datasets/results."""
    connection = _connect_existing(project_root)
    if connection is None:
        return None
    try:
        if not _table_exists(connection, "mr_runs"):
            return None
        run = _safe_fetchone(
            connection,
            """
            SELECT
                id, relation_id, status, failure_reason, failure_message,
                config_json, started_at, finished_at, instrument_count,
                harmonized_snp_count
            FROM mr_runs
            WHERE id = ?
            """,
            (run_id,),
        )
        if run is None:
            return None

        selections = _safe_fetchall(
            connection,
            """
            SELECT
                mr_gwas_dataset_selections.id,
                mr_gwas_dataset_selections.role,
                mr_gwas_dataset_selections.match_status,
                mr_gwas_dataset_selections.confidence,
                mr_gwas_dataset_selections.query_json,
                mr_gwas_dataset_selections.ai_reasoning_summary,
                gwas_datasets.provider,
                gwas_datasets.provider_dataset_id,
                gwas_datasets.trait_name,
                gwas_datasets.population,
                gwas_datasets.sample_size,
                gwas_datasets.case_count,
                gwas_datasets.control_count,
                gwas_datasets.genome_build,
                gwas_datasets.metadata_json
            FROM mr_gwas_dataset_selections
            JOIN gwas_datasets
                ON gwas_datasets.id = mr_gwas_dataset_selections.gwas_dataset_id
            WHERE mr_gwas_dataset_selections.mr_run_id = ?
            ORDER BY mr_gwas_dataset_selections.role
            """,
            (run_id,),
        )
        instruments = _safe_fetchall(
            connection,
            """
            SELECT
                snp, effect_allele, other_allele, beta, standard_error,
                p_value, effect_allele_frequency, clumping_status
            FROM mr_instruments
            WHERE mr_run_id = ?
            ORDER BY p_value, snp
            """,
            (run_id,),
        )
        harmonized_snps = _safe_fetchall(
            connection,
            """
            SELECT
                snp, exposure_beta, exposure_standard_error, outcome_beta,
                outcome_standard_error, effect_allele, other_allele,
                harmonization_status, remove_reason
            FROM mr_harmonized_snps
            WHERE mr_run_id = ?
            ORDER BY harmonization_status DESC, snp
            """,
            (run_id,),
        )
        results = _safe_fetchall(
            connection,
            """
            SELECT
                method_name, estimate, standard_error, p_value,
                snp_count, diagnostics_json, created_at
            FROM mr_results
            WHERE mr_run_id = ?
            ORDER BY method_name
            """,
            (run_id,),
        )
        sensitivity_rows = (
            _safe_fetchall(
                connection,
                """
                SELECT analysis_type, snp, estimate, standard_error,
                       p_value, details_json, created_at
                FROM mr_sensitivity_results
                WHERE mr_run_id = ?
                ORDER BY analysis_type, snp
                """,
                (run_id,),
            )
            if _table_exists(connection, "mr_sensitivity_results")
            else []
        )
        evidence_context_checks, evidence_context = _evidence_context_detail(
            connection,
            run_id,
        )
        reports = (
            list_report_artifacts(connection, run_id)
            if _table_exists(connection, "report_artifacts")
            else []
        )

        harmonized = [_row_dict(row) for row in harmonized_snps]
        removed = [
            row for row in harmonized if row.get("harmonization_status") != "retained"
        ]
        result_details = [_mr_result_detail(row) for row in results]
        sensitivity_details = [
            {
                **_row_dict(row),
                "details": _json_loads_mapping(row["details_json"]),
            }
            for row in sensitivity_rows
        ]
        sensitivity_summary = summarize_mr_sensitivity(
            result_details,
            sensitivity_results=sensitivity_details,
            config=load_runtime_config(project_root),
        )
        return {
            "run": {
                **_row_dict(run),
                "config": _json_loads_mapping(run["config_json"]),
            },
            "relation": (
                _relation_context(connection, int(run["relation_id"]))
                if run["relation_id"] is not None
                else None
            ),
            "selections": [_selection_detail(row) for row in selections],
            "instruments": [_row_dict(row) for row in instruments],
            "harmonized_snps": harmonized,
            "retained_harmonized_count": len(harmonized) - len(removed),
            "removed_harmonized_count": len(removed),
            "removed_reasons": _removed_reason_counts_from_rows(removed),
            "sensitivity_results": sensitivity_details,
            "results": result_details,
            "sensitivity": _sensitivity_summary_detail(sensitivity_summary),
            "evidence_context_checks": evidence_context_checks,
            "evidence_context": evidence_context,
            "reports": reports,
        }
    finally:
        connection.close()


def generate_mr_report(project_root: Path, run_id: int) -> dict[str, Any]:
    """Generate and persist one immutable MR report bundle."""
    detail = mr_run_detail(project_root, run_id)
    if detail is None:
        raise ValueError(f"MR run {run_id} does not exist.")
    config = load_runtime_config(project_root)
    reports_dir = Path(config.get("paths", {}).get("reports_dir", "reports"))
    if not reports_dir.is_absolute():
        reports_dir = project_root / reports_dir
    manifest = generate_report_bundle(detail, reports_root=reports_dir)
    bundle_path = reports_dir / "mr_runs" / str(run_id) / manifest["content_hash"]
    with _write_connection(project_root) as connection:
        initialize_mr_schema(connection)
        initialize_reporting_schema(connection)
        artifact_id = create_report_artifact(
            connection,
            mr_run_id=run_id,
            content_hash=manifest["content_hash"],
            relative_path=str(bundle_path.relative_to(project_root)),
            manifest=manifest,
        )
    return {"id": artifact_id, **manifest}


def mr_report_download_path(
    project_root: Path,
    run_id: int,
    report_id: int,
) -> Path:
    """Resolve a report archive while keeping it inside the project root."""
    with _write_connection(project_root) as connection:
        initialize_reporting_schema(connection)
        artifact = load_report_artifact(connection, report_id)
    if artifact is None or artifact["mr_run_id"] != run_id:
        raise ValueError("Report artifact not found.")
    bundle = (project_root / artifact["relative_path"]).resolve()
    root = project_root.resolve()
    if root not in bundle.parents:
        raise ValueError("Invalid report artifact path.")
    archive = bundle / "report_bundle.zip"
    if not archive.is_file():
        raise ValueError("Report archive is missing.")
    return archive


def run_mr_evidence_context(project_root: Path, run_id: int) -> dict[str, Any]:
    """Run one persisted evidence-context check from the MR detail page."""
    config = load_runtime_config(project_root)
    ai_client = _evidence_context_ai_client(config)
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        initialize_extraction_schema(connection)
        initialize_mr_schema(connection)
        initialize_evidence_context_schema(connection)
        detail = run_evidence_context_check(
            connection,
            mr_run_id=run_id,
            config=config,
            ai_client=ai_client,
            project_root=project_root,
        )
    return {
        "check_id": detail.check.id,
        "status": detail.check.status.value,
        "item_count": len(detail.items),
    }


def start_mr_evidence_context(project_root: Path, run_id: int) -> dict[str, Any]:
    """Create or reuse a running evidence-context check for one MR run."""
    config = load_runtime_config(project_root)
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        initialize_extraction_schema(connection)
        initialize_mr_schema(connection)
        initialize_evidence_context_schema(connection)
        run = _safe_fetchone(
            connection,
            """
            SELECT id, status
            FROM mr_runs
            WHERE id = ?
            """,
            (run_id,),
        )
        if run is None:
            raise ValueError(f"MR run {run_id} does not exist")
        if run["status"] != "completed":
            raise ValueError(
                f"MR run {run_id} must be completed before checking evidence context"
            )
        existing = _safe_fetchone(
            connection,
            """
            SELECT id, status
            FROM mr_evidence_context_checks
            WHERE mr_run_id = ?
              AND status IN (?, ?)
            ORDER BY id DESC
            LIMIT 1
            """,
            (
                run_id,
                EvidenceContextCheckStatus.CREATED.value,
                EvidenceContextCheckStatus.RUNNING.value,
            ),
        )
        if existing is not None:
            return {
                "check_id": int(existing["id"]),
                "status": existing["status"],
                "started": False,
            }

        check = MREvidenceContextCheck(
            mr_run_id=run_id,
            status=EvidenceContextCheckStatus.RUNNING,
            config=copy.deepcopy(config.get("mr_evidence_context", {})),
        )
        create_evidence_context_check(connection, check)
        return {"check_id": check.id, "status": check.status.value, "started": True}


def complete_mr_evidence_context_check(
    project_root: Path,
    check_id: int,
) -> dict[str, Any]:
    """Complete a previously created evidence-context check."""
    try:
        config = load_runtime_config(project_root)
        ai_client = _evidence_context_ai_client(config)
        with _write_connection(project_root) as connection:
            initialize_literature_schema(connection)
            initialize_extraction_schema(connection)
            initialize_mr_schema(connection)
            initialize_evidence_context_schema(connection)
            detail = run_existing_evidence_context_check(
                connection,
                check_id=check_id,
                config=config,
                ai_client=ai_client,
                project_root=project_root,
            )
        return {
            "check_id": detail.check.id,
            "status": detail.check.status.value,
            "item_count": len(detail.items),
        }
    except Exception as error:
        _mark_evidence_context_check_failed(project_root, check_id, str(error))
        return {
            "check_id": check_id,
            "status": "failed",
            "item_count": 0,
            "failure_message": str(error),
        }


def evidence_context_batch_page_data(
    project_root: Path,
    *,
    limit: int = 50,
    max_workers: int = DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS,
    mr_batch_run_id: int | None = None,
) -> dict[str, Any]:
    """Return recent evidence-context checks and eligible MR runs."""
    cleanup_stale_running_records(project_root)
    connection = _connect_existing(project_root)
    if connection is None:
        return {
            "limit": limit,
            "max_workers": _bounded_evidence_context_worker_count(max_workers),
            "mr_batch_run_id": mr_batch_run_id,
            "mr_batch_runs": [],
            "eligible_runs": [],
            "recent_checks": [],
        }
    try:
        if not _table_exists(connection, "mr_runs"):
            return {
                "limit": limit,
                "max_workers": _bounded_evidence_context_worker_count(max_workers),
                "mr_batch_run_id": mr_batch_run_id,
                "mr_batch_runs": [],
                "eligible_runs": [],
                "recent_checks": [],
            }
        _initialize_mr_batch_schema(connection)
        initialize_evidence_context_schema(connection)
        mr_batch_runs = _list_mr_batch_runs(connection, limit=50)
        selected_mr_batch_run_id = _existing_mr_batch_run_id(
            connection,
            mr_batch_run_id,
        )
        eligible_runs = _eligible_evidence_context_runs(
            connection,
            limit,
            mr_batch_run_id=selected_mr_batch_run_id,
        )
        recent_checks = _recent_evidence_context_checks(
            connection,
            limit,
            mr_batch_run_id=selected_mr_batch_run_id,
        )
        return {
            "limit": limit,
            "max_workers": _bounded_evidence_context_worker_count(max_workers),
            "mr_batch_run_id": selected_mr_batch_run_id,
            "mr_batch_runs": mr_batch_runs,
            "eligible_runs": eligible_runs,
            "recent_checks": recent_checks,
        }
    finally:
        connection.close()


def start_mr_evidence_context_batch(
    project_root: Path,
    *,
    limit: int = 50,
    max_workers: int = DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS,
    mr_batch_run_id: int | None = None,
) -> dict[str, Any]:
    """Create evidence-context checks for eligible completed MR runs."""
    config = load_runtime_config(project_root)
    worker_count = _bounded_evidence_context_worker_count(max_workers)
    cleanup = cleanup_stale_running_records(project_root)
    with _write_connection(project_root) as connection:
        initialize_literature_schema(connection)
        initialize_extraction_schema(connection)
        initialize_mr_schema(connection)
        initialize_evidence_context_schema(connection)
        _initialize_mr_batch_schema(connection)
        selected_mr_batch_run_id = _existing_mr_batch_run_id(
            connection,
            mr_batch_run_id,
        )
        if mr_batch_run_id is not None and selected_mr_batch_run_id is None:
            raise ValueError(f"MR Batch #{mr_batch_run_id} does not exist.")
        eligible_runs = _eligible_evidence_context_runs(
            connection,
            limit,
            mr_batch_run_id=selected_mr_batch_run_id,
        )
        check_ids: list[int] = []
        for run in eligible_runs:
            check = MREvidenceContextCheck(
                mr_run_id=int(run["id"]),
                status=EvidenceContextCheckStatus.RUNNING,
                config=copy.deepcopy(config.get("mr_evidence_context", {})),
            )
            create_evidence_context_check(connection, check)
            if check.id is not None:
                check_ids.append(check.id)
    return {
        "queued_count": len(check_ids),
        "check_ids": check_ids,
        "max_workers": worker_count,
        "mr_batch_run_id": selected_mr_batch_run_id,
        "cleanup": cleanup,
    }


def run_mr_evidence_context_batch_checks(
    project_root: Path,
    check_ids: list[int],
    *,
    max_workers: int = DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS,
    progress_callback: Callable[..., None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Complete queued evidence-context checks in parallel."""
    worker_count = _bounded_evidence_context_worker_count(max_workers)

    def run_one(check_id: int) -> dict[str, Any]:
        try:
            return complete_mr_evidence_context_check(project_root, check_id)
        except Exception as error:
            return {
                "check_id": check_id,
                "status": "failed",
                "failure_message": str(error),
            }

    items: list[dict[str, Any] | None] = [None] * len(check_ids)
    completed_count = 0
    cancelled = False
    if progress_callback is not None:
        progress_callback(
            stage="evidence_context_batch",
            completed=0,
            total=len(check_ids),
        )
    if check_ids:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            for start in range(0, len(check_ids), worker_count):
                if is_cancelled is not None and is_cancelled():
                    cancelled = True
                    break
                chunk = check_ids[start : start + worker_count]
                future_to_index = {
                    executor.submit(run_one, check_id): start + offset
                    for offset, check_id in enumerate(chunk)
                }
                for future in as_completed(future_to_index):
                    items[future_to_index[future]] = future.result()
                    completed_count += 1
                    if progress_callback is not None:
                        progress_callback(
                            completed=completed_count,
                            total=len(check_ids),
                        )
    completed_items = [item for item in items if item is not None]
    if cancelled:
        for index, item in enumerate(items):
            if item is None:
                _mark_evidence_context_check_cancelled(
                    project_root,
                    check_ids[index],
                )
    return {
        "max_workers": worker_count,
        "status": "cancelled" if cancelled else "completed",
        "items": completed_items,
        "completed_count": sum(
            1 for item in completed_items if item.get("status") == "completed"
        ),
        "failed_count": sum(
            1 for item in completed_items if item.get("status") == "failed"
        ),
    }


def start_full_pipeline_run(
    project_root: Path,
    *,
    literature_query: str,
    literature_max_records: int,
    extraction_method_type: str = "rule_based",
    extraction_min_confidence: float = 0.5,
    extraction_use_default_terms: bool = True,
    extraction_exposure_terms: str = "",
    extraction_outcome_terms: str = "",
    normalize_entities: bool = True,
    normalization_method_type: str = "ai_gilda",
    normalization_max_workers: int | None = None,
    mr_limit: int = DEFAULT_PIPELINE_MR_LIMIT,
    allow_unnormalized_relations: bool = DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
    dataset_pair_strategy: str = "ai_best_match",
    population: str = "",
    max_generated_queries: int | None = None,
    max_refinement_rounds: int | None = None,
    max_candidates: int | None = None,
    max_results_per_query: int | None = None,
    use_cache: bool = True,
    run_methods: bool = True,
    run_evidence_context: bool = True,
    evidence_context_limit: int = DEFAULT_PIPELINE_EVIDENCE_CONTEXT_LIMIT,
) -> dict[str, Any]:
    """Create a persisted full-pipeline run ready for background execution."""
    cleaned_query = literature_query.strip()
    if not cleaned_query:
        raise ValueError("Literature query is required.")

    runtime_config = load_runtime_config(project_root)
    pipeline_config = {
        "literature": {
            "query": cleaned_query,
            "max_records": max(1, int(literature_max_records)),
            "save_to_database": True,
        },
        "extraction": {
            "method_type": extraction_method_type,
            "min_confidence": extraction_min_confidence,
            "use_default_terms": extraction_use_default_terms,
            "exposure_terms": extraction_exposure_terms,
            "outcome_terms": extraction_outcome_terms,
        },
        "normalization": {
            "enabled": bool(normalize_entities),
            "method_type": normalization_method_type,
            "max_workers": (
                max(1, int(normalization_max_workers))
                if normalization_max_workers is not None
                else _ai_gilda_max_workers(runtime_config)
            ),
        },
        "mr_batch": {
            "extraction_run_id": None,
            "limit": max(1, int(mr_limit)),
            "allow_unnormalized_relations": bool(allow_unnormalized_relations),
            "dataset_pair_strategy": dataset_pair_strategy,
            "population": population,
            "max_generated_queries": max_generated_queries,
            "max_refinement_rounds": max_refinement_rounds,
            "max_candidates": max_candidates,
            "max_results_per_query": max_results_per_query,
            "use_cache": use_cache,
            "run_methods": run_methods,
            "max_workers": 1,
        },
        "evidence_context_batch": {
            "enabled": bool(run_evidence_context),
            "limit": max(1, int(evidence_context_limit)),
            "max_workers": 1,
        },
    }

    with _write_connection(project_root) as connection:
        initialize_pipeline_schema(connection)
        pipeline_run_id = create_pipeline_run(connection, config=pipeline_config)
    return {"pipeline_run_id": pipeline_run_id, "status": "created"}


def complete_full_pipeline_run(
    project_root: Path,
    pipeline_run_id: int,
    *,
    progress_callback: Callable[..., None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run one persisted full-pipeline run to completion."""
    with _write_connection(project_root) as connection:
        initialize_pipeline_schema(connection)
        run = load_pipeline_run(connection, pipeline_run_id)
    if run is None:
        raise ValueError(f"Pipeline run {pipeline_run_id} does not exist")
    if run.status.value not in {"created", "running"}:
        return _pipeline_run_dict(run)

    completed = run_serial_pipeline(
        pipeline_run_id=pipeline_run_id,
        config=run.config,
        stages=_full_pipeline_stages(project_root, run.config),
        connection_factory=lambda: _write_connection(project_root),
        should_cancel=is_cancelled,
        progress_callback=(
            (lambda progress: progress_callback(**progress))
            if progress_callback is not None
            else None
        ),
    )
    return _pipeline_run_dict(completed)


def pipeline_runs_page_data(project_root: Path) -> dict[str, Any]:
    """Return defaults and recent full-pipeline runs for the WebUI page."""
    runtime_config = load_runtime_config(project_root)
    return {
        "literature_query": "",
        "literature_max_records": DEFAULT_PIPELINE_LITERATURE_MAX_RECORDS,
        "extraction_method_type": "rule_based",
        "extraction_min_confidence": 0.5,
        "extraction_use_default_terms": True,
        "extraction_exposure_terms": "",
        "extraction_outcome_terms": "",
        "normalize_entities": True,
        "normalization_method_type": "ai_gilda",
        "normalization_max_workers": _ai_gilda_max_workers(runtime_config),
        "mr_limit": DEFAULT_PIPELINE_MR_LIMIT,
        "allow_unnormalized_relations": DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
        "dataset_pair_strategy": runtime_config.get("mr", {}).get(
            "dataset_pair_strategy", "ai_best_match"
        ),
        "dataset_pair_strategy_options": MR_DATASET_PAIR_STRATEGY_OPTIONS,
        "population": "ALL",
        "population_options": list_gwas_population_options(project_root),
        "max_generated_queries": runtime_config.get("gwas", {})
        .get("trait_search", {})
        .get("max_generated_queries", 5),
        "max_refinement_rounds": runtime_config.get("gwas", {})
        .get("trait_search", {})
        .get("max_refinement_rounds", 3),
        "max_candidates": DEFAULT_PIPELINE_MAX_CANDIDATES,
        "max_results_per_query": DEFAULT_PIPELINE_MAX_RESULTS_PER_QUERY,
        "use_cache": True,
        "run_methods": True,
        "run_evidence_context": True,
        "evidence_context_limit": DEFAULT_PIPELINE_EVIDENCE_CONTEXT_LIMIT,
        "recent_pipeline_runs": list_full_pipeline_runs(project_root, limit=50),
    }


def list_full_pipeline_runs(
    project_root: Path,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List recent full-pipeline orchestration runs."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "pipeline_runs"):
            return []
        runs = []
        for run in list_pipeline_runs(connection, limit=limit):
            run_dict = _pipeline_run_dict(run)
            stages = list_pipeline_stage_runs(connection, pipeline_run_id=int(run.id or 0))
            run_dict["summary"] = _pipeline_summary_for_display(
                run.summary,
                stages,
            )
            runs.append(run_dict)
        return runs
    finally:
        connection.close()


def full_pipeline_run_detail(
    project_root: Path,
    pipeline_run_id: int,
) -> dict[str, Any] | None:
    """Load one full-pipeline run and its stage history."""
    connection = _connect_existing(project_root)
    if connection is None:
        return None
    try:
        if not _table_exists(connection, "pipeline_runs"):
            return None
        run = load_pipeline_run(connection, pipeline_run_id)
        if run is None:
            return None
        stages = list_pipeline_stage_runs(
            connection,
            pipeline_run_id=pipeline_run_id,
        )
        stage_dicts = [_pipeline_stage_dict(stage) for stage in stages]
        display_summary = _pipeline_summary_for_display(run.summary, stage_dicts)
        stage_outputs = _pipeline_stage_outputs(stage_dicts)
        run_dict = _pipeline_run_dict(run)
        run_dict["summary"] = display_summary
        return {
            "run": run_dict,
            "stages": stage_dicts,
            "final_result": _pipeline_final_result_for_display(
                run.status.value,
                display_summary,
                stage_outputs,
                run.failure_message,
            ),
            "mr_batch_items": _mr_batch_items_for_display(
                stage_outputs.get("mr_batch", {})
            ),
            "evidence_context_batch": stage_outputs.get("evidence_context_batch", {}),
        }
    finally:
        connection.close()


def _mark_evidence_context_check_failed(
    project_root: Path,
    check_id: int,
    failure_message: str,
) -> None:
    try:
        with _write_connection(project_root) as connection:
            initialize_evidence_context_schema(connection)
            check = load_evidence_context_check(connection, check_id)
            if check is None:
                return
            check.status = EvidenceContextCheckStatus.FAILED
            check.failure_message = failure_message
            update_evidence_context_check(connection, check)
    except Exception:
        return


def _mark_evidence_context_check_cancelled(
    project_root: Path,
    check_id: int,
) -> None:
    try:
        with _write_connection(project_root) as connection:
            initialize_evidence_context_schema(connection)
            check = load_evidence_context_check(connection, check_id)
            if check is None:
                return
            check.status = EvidenceContextCheckStatus.CANCELLED
            check.failure_message = "Cancelled before evidence processing started."
            update_evidence_context_check(connection, check)
    except Exception:
        return


def _eligible_evidence_context_runs(
    connection: sqlite3.Connection,
    limit: int,
    *,
    mr_batch_run_id: int | None = None,
) -> list[dict[str, Any]]:
    batch_join = ""
    batch_where = ""
    params: list[Any] = []
    order_by = "mr_runs.id DESC"
    if mr_batch_run_id is not None:
        batch_join = """
        JOIN mr_batch_run_items AS batch_item
            ON batch_item.mr_run_id = mr_runs.id
           AND batch_item.mr_batch_run_id = ?
        """
        batch_where = "AND batch_item.mr_run_id IS NOT NULL"
        params.append(mr_batch_run_id)
        order_by = "batch_item.item_order"
    rows = _safe_fetchall(
        connection,
        f"""
        SELECT
            mr_runs.id,
            mr_runs.relation_id,
            mr_runs.started_at,
            exposure.entity_text AS exposure_text,
            outcome.entity_text AS outcome_text,
            (
                SELECT mr_results.p_value
                FROM mr_results
                WHERE mr_results.mr_run_id = mr_runs.id
                ORDER BY CASE WHEN LOWER(method_name) = 'ivw' THEN 0 ELSE 1 END, id
                LIMIT 1
            ) AS p_value
        FROM mr_runs
        {batch_join}
        LEFT JOIN exposure_outcome_relations AS relation
            ON relation.id = mr_runs.relation_id
        LEFT JOIN extracted_entities AS exposure
            ON exposure.id = relation.exposure_entity_id
        LEFT JOIN extracted_entities AS outcome
            ON outcome.id = relation.outcome_entity_id
        WHERE mr_runs.status = 'completed'
          {batch_where}
          AND NOT EXISTS (
              SELECT 1
              FROM mr_evidence_context_checks AS check_row
              WHERE check_row.mr_run_id = mr_runs.id
                AND check_row.status IN ('created', 'running', 'completed')
          )
        ORDER BY {order_by}
        LIMIT ?
        """,
        (*params, max(1, int(limit))),
    )
    return [_row_dict(row) for row in rows]


def _recent_evidence_context_checks(
    connection: sqlite3.Connection,
    limit: int,
    *,
    mr_batch_run_id: int | None = None,
) -> list[dict[str, Any]]:
    batch_join = ""
    params: list[Any] = []
    order_by = "check_row.id DESC"
    if mr_batch_run_id is not None:
        batch_join = """
        JOIN mr_batch_run_items AS batch_item
            ON batch_item.mr_run_id = mr_runs.id
           AND batch_item.mr_batch_run_id = ?
        """
        params.append(mr_batch_run_id)
        order_by = "batch_item.item_order, check_row.id DESC"
    rows = _safe_fetchall(
        connection,
        f"""
        SELECT
            check_row.id,
            check_row.mr_run_id,
            check_row.status,
            check_row.prior_mr_status,
            check_row.rct_status,
            check_row.source_observation_alignment,
            check_row.interpretation_category,
            check_row.failure_message,
            check_row.started_at,
            check_row.finished_at,
            mr_runs.relation_id,
            exposure.entity_text AS exposure_text,
            outcome.entity_text AS outcome_text
        FROM mr_evidence_context_checks AS check_row
        JOIN mr_runs ON mr_runs.id = check_row.mr_run_id
        {batch_join}
        LEFT JOIN exposure_outcome_relations AS relation
            ON relation.id = mr_runs.relation_id
        LEFT JOIN extracted_entities AS exposure
            ON exposure.id = relation.exposure_entity_id
        LEFT JOIN extracted_entities AS outcome
            ON outcome.id = relation.outcome_entity_id
        ORDER BY {order_by}
        LIMIT ?
        """,
        (*params, max(1, int(limit))),
    )
    return [_row_dict(row) for row in rows]


def _list_mr_batch_runs(
    connection: sqlite3.Connection,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if not _table_exists(connection, "mr_batch_runs"):
        return []
    rows = _safe_fetchall(
        connection,
        """
        SELECT
            mr_batch_runs.id,
            mr_batch_runs.extraction_run_id,
            mr_batch_runs.status,
            mr_batch_runs.started_at,
            mr_batch_runs.finished_at,
            COUNT(mr_batch_run_items.id) AS item_count,
            SUM(CASE WHEN mr_batch_run_items.status = 'success' THEN 1 ELSE 0 END)
                AS success_count,
            SUM(CASE WHEN mr_batch_run_items.status = 'failed' THEN 1 ELSE 0 END)
                AS failed_count,
            SUM(CASE WHEN mr_batch_run_items.status = 'skipped' THEN 1 ELSE 0 END)
                AS skipped_count,
            SUM(CASE WHEN mr_runs.status = 'completed' THEN 1 ELSE 0 END)
                AS completed_mr_count
        FROM mr_batch_runs
        LEFT JOIN mr_batch_run_items
            ON mr_batch_run_items.mr_batch_run_id = mr_batch_runs.id
        LEFT JOIN mr_runs
            ON mr_runs.id = mr_batch_run_items.mr_run_id
        GROUP BY mr_batch_runs.id
        ORDER BY mr_batch_runs.id DESC
        LIMIT ?
        """,
        (max(1, int(limit)),),
    )
    return [_row_dict(row) for row in rows]


def _existing_mr_batch_run_id(
    connection: sqlite3.Connection,
    mr_batch_run_id: int | None,
) -> int | None:
    if mr_batch_run_id is None:
        return None
    if not _table_exists(connection, "mr_batch_runs"):
        return None
    row = _safe_fetchone(
        connection,
        "SELECT id FROM mr_batch_runs WHERE id = ?",
        (mr_batch_run_id,),
    )
    return int(row["id"]) if row is not None else None


def _full_pipeline_stages(
    project_root: Path,
    config: dict[str, Any],
) -> list[PipelineStage]:
    literature_config = dict(config.get("literature", {}) or {})
    extraction_config = dict(config.get("extraction", {}) or {})
    normalization_config = dict(config.get("normalization", {}) or {})
    mr_config = dict(config.get("mr_batch", {}) or {})
    evidence_config = dict(config.get("evidence_context_batch", {}) or {})

    def retrieve_stage(context) -> dict[str, Any]:
        return retrieve_literature_from_form(
            project_root,
            query=str(literature_config.get("query", "")).strip(),
            max_records=int(literature_config.get("max_records", 20)),
            save_to_database=bool(literature_config.get("save_to_database", True)),
        )

    def extraction_stage(context) -> dict[str, Any]:
        literature_ids = context.values.get("literature_retrieval", {}).get(
            "literature_ids",
            [],
        )
        return run_database_extraction(
            project_root,
            method_type=str(extraction_config.get("method_type", "rule_based")),
            min_confidence=float(extraction_config.get("min_confidence", 0.5)),
            use_default_terms=bool(
                extraction_config.get("use_default_terms", True)
            ),
            exposure_terms=str(extraction_config.get("exposure_terms", "") or ""),
            outcome_terms=str(extraction_config.get("outcome_terms", "") or ""),
            normalize_entities=False,
            literature_ids=[int(value) for value in literature_ids],
        )

    def normalization_stage(context) -> dict[str, Any]:
        extraction_run_id = _pipeline_extraction_run_id(context.values)
        if not normalization_config.get("enabled", True):
            return {
                "skipped": True,
                "reason": "normalization disabled",
                "extraction_run_id": extraction_run_id,
                "normalization_count": 0,
            }
        return run_entity_normalization(
            project_root,
            extraction_run_id=extraction_run_id,
            method_type=str(normalization_config.get("method_type", "ai_gilda")),
            max_workers=int(normalization_config.get("max_workers", 16)),
        )

    def mr_ready_stage(context) -> dict[str, Any]:
        extraction_run_id = _pipeline_extraction_run_id(context.values)
        relation_limit = int(mr_config.get("limit", DEFAULT_PIPELINE_MR_LIMIT))
        allow_unnormalized_relations = bool(
            mr_config.get(
                "allow_unnormalized_relations",
                DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
            )
        )
        relations = list_relations(
            project_root,
            extraction_run_id=extraction_run_id,
            limit=relation_limit,
            allow_unnormalized_relations=allow_unnormalized_relations,
        )
        ready_relations = [
            relation
            for relation in relations
            if relation.get("mr_readiness") == "ready"
        ]
        return {
            "extraction_run_id": extraction_run_id,
            "scope_relation_count": len(relations),
            "ready_count": len(ready_relations),
            "skipped_count": len(relations) - len(ready_relations),
            "ready_relation_ids": [relation["id"] for relation in ready_relations],
            "allow_unnormalized_relations": allow_unnormalized_relations,
        }

    def mr_batch_stage(context) -> dict[str, Any]:
        ready_summary = context.values.get("mr_ready_filtering", {})
        if int(ready_summary.get("ready_count", 0)) <= 0:
            return {
                "skipped": True,
                "reason": "no MR-ready relations",
                "success_count": 0,
                "failed_count": 0,
                "workflow_completed_count": 0,
                "workflow_failed_count": 0,
                "items": [],
            }
        return run_mr_batch_from_relations(
            project_root,
            extraction_run_id=_pipeline_extraction_run_id(context.values),
            limit=int(mr_config.get("limit", DEFAULT_PIPELINE_MR_LIMIT)),
            dataset_pair_strategy=str(
                mr_config.get("dataset_pair_strategy", "ai_best_match")
            ),
            population=str(mr_config.get("population", "") or ""),
            max_generated_queries=_optional_int_value(
                mr_config.get("max_generated_queries")
            ),
            max_refinement_rounds=_optional_int_value(
                mr_config.get("max_refinement_rounds")
            ),
            max_candidates=_optional_int_value(mr_config.get("max_candidates")),
            max_results_per_query=_optional_int_value(
                mr_config.get("max_results_per_query")
            ),
            allow_unnormalized_relations=bool(
                mr_config.get(
                    "allow_unnormalized_relations",
                    DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
                )
            ),
            use_cache=bool(mr_config.get("use_cache", True)),
            run_methods=bool(mr_config.get("run_methods", True)),
            max_workers=1,
        )

    def evidence_context_stage(context) -> dict[str, Any]:
        if not evidence_config.get("enabled", True):
            return {
                "skipped": True,
                "reason": "evidence context disabled",
                "queued_count": 0,
                "completed_count": 0,
                "failed_count": 0,
                "items": [],
            }
        return _run_pipeline_evidence_context_checks(
            project_root,
            context.values.get("mr_batch", {}),
            limit=int(
                evidence_config.get(
                    "limit",
                    DEFAULT_PIPELINE_EVIDENCE_CONTEXT_LIMIT,
                )
            ),
        )

    def final_summary_stage(context) -> dict[str, Any]:
        return _pipeline_final_summary(context.values)

    return [
        PipelineStage(
            name="literature_retrieval",
            input=literature_config,
            runner=retrieve_stage,
        ),
        PipelineStage(
            name="extraction",
            input=extraction_config,
            runner=extraction_stage,
        ),
        PipelineStage(
            name="normalization",
            input=normalization_config,
            runner=normalization_stage,
        ),
        PipelineStage(
            name="mr_ready_filtering",
            input={
                "limit": mr_config.get("limit", DEFAULT_PIPELINE_MR_LIMIT),
                "allow_unnormalized_relations": bool(
                    mr_config.get(
                        "allow_unnormalized_relations",
                        DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
                    )
                ),
            },
            runner=mr_ready_stage,
        ),
        PipelineStage(
            name="mr_batch",
            input={**mr_config, "max_workers": 1},
            runner=mr_batch_stage,
        ),
        PipelineStage(
            name="evidence_context_batch",
            input={**evidence_config, "max_workers": 1},
            runner=evidence_context_stage,
        ),
        PipelineStage(
            name="final_summary",
            input={},
            runner=final_summary_stage,
        ),
    ]


def _run_pipeline_evidence_context_checks(
    project_root: Path,
    mr_batch_result: dict[str, Any],
    *,
    limit: int,
) -> dict[str, Any]:
    completed_run_ids = [
        int(item["mr_run_id"])
        for item in mr_batch_result.get("items", [])
        if item.get("status") == "success"
        and item.get("workflow_status") == "completed"
        and item.get("mr_run_id") is not None
    ][: max(1, int(limit))]
    if not completed_run_ids:
        return {
            "skipped": True,
            "reason": "no completed MR runs",
            "queued_count": 0,
            "completed_count": 0,
            "failed_count": 0,
            "items": [],
        }
    items = []
    for mr_run_id in completed_run_ids:
        item = {"mr_run_id": mr_run_id, "check_id": None, "status": "pending"}
        try:
            queued = start_mr_evidence_context(project_root, mr_run_id)
            item.update(
                {
                    "check_id": queued["check_id"],
                    "queued_status": queued["status"],
                    "started": queued["started"],
                }
            )
            completed = complete_mr_evidence_context_check(
                project_root,
                int(queued["check_id"]),
            )
            item.update(completed)
        except Exception as error:
            item.update(
                {
                    "status": "failed",
                    "failure_message": str(error),
                }
            )
        items.append(item)

    return {
        "queued_count": len(completed_run_ids),
        "completed_count": sum(1 for item in items if item.get("status") == "completed"),
        "failed_count": sum(1 for item in items if item.get("status") == "failed"),
        "items": items,
    }


def _pipeline_extraction_run_id(values: dict[str, Any]) -> int:
    extraction = values.get("extraction", {})
    run_id = extraction.get("run_id")
    if run_id is None:
        raise ValueError("Extraction stage did not produce a persisted run id.")
    return int(run_id)


def _pipeline_final_summary(values: dict[str, Any]) -> dict[str, Any]:
    extraction = values.get("extraction", {})
    ready = values.get("mr_ready_filtering", {})
    mr_batch = values.get("mr_batch", {})
    evidence_context = values.get("evidence_context_batch", {})
    return {
        "literature_records": values.get("literature_retrieval", {}).get(
            "record_count", 0
        ),
        "extraction_run_id": extraction.get("run_id"),
        "relations": extraction.get("relation_count", 0),
        "normalizations": values.get("normalization", {}).get(
            "normalization_count", 0
        ),
        "mr_ready": ready.get("ready_count", 0),
        "mr_success": _mr_batch_completed_count(mr_batch),
        "mr_failed": _mr_batch_failed_count(mr_batch),
        "evidence_context_completed": evidence_context.get("completed_count", 0),
        "evidence_context_failed": evidence_context.get("failed_count", 0),
    }


def _pipeline_run_dict(run: PipelineRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "status": run.status.value,
        "config": run.config,
        "summary": run.summary,
        "failure_message": run.failure_message,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def _pipeline_stage_dict(stage: PipelineStageRun) -> dict[str, Any]:
    return {
        "id": stage.id,
        "pipeline_run_id": stage.pipeline_run_id,
        "stage_name": stage.stage_name,
        "stage_order": stage.stage_order,
        "status": stage.status.value,
        "input": stage.input,
        "output": stage.output,
        "failure_message": stage.failure_message,
        "started_at": stage.started_at,
        "finished_at": stage.finished_at,
    }


def _pipeline_stage_outputs(stages: list[Any]) -> dict[str, dict[str, Any]]:
    outputs: dict[str, dict[str, Any]] = {}
    for stage in stages:
        if isinstance(stage, dict):
            name = stage.get("stage_name")
            output = stage.get("output")
        else:
            name = getattr(stage, "stage_name", None)
            output = getattr(stage, "output", None)
        if isinstance(name, str) and isinstance(output, dict):
            outputs[name] = output
    return outputs


def _mr_batch_completed_count(mr_batch: dict[str, Any]) -> int:
    if "workflow_completed_count" in mr_batch:
        return int(mr_batch.get("workflow_completed_count") or 0)
    return sum(
        1
        for item in mr_batch.get("items", [])
        if item.get("workflow_status") == "completed"
    )


def _mr_batch_failed_count(mr_batch: dict[str, Any]) -> int:
    if "workflow_failed_count" in mr_batch:
        return int(mr_batch.get("workflow_failed_count") or 0)
    return sum(
        1
        for item in mr_batch.get("items", [])
        if item.get("status") == "failed" or item.get("workflow_status") == "failed"
    )


def _mr_batch_items_for_display(mr_batch: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for item in mr_batch.get("items", []):
        display_item = dict(item)
        if display_item.get("workflow_status") == "failed":
            display_item["status"] = "failed"
        items.append(display_item)
    return items


def _pipeline_summary_for_display(
    persisted_summary: dict[str, Any],
    stages: list[Any],
) -> dict[str, Any]:
    summary = dict(persisted_summary or {})
    outputs = _pipeline_stage_outputs(stages)
    mr_batch = outputs.get("mr_batch", {})
    if mr_batch:
        summary["mr_success"] = _mr_batch_completed_count(mr_batch)
        summary["mr_failed"] = _mr_batch_failed_count(mr_batch)
        summary["mr_attempted"] = len(mr_batch.get("items", []))
    evidence_context = outputs.get("evidence_context_batch", {})
    if evidence_context:
        summary["evidence_context_queued"] = evidence_context.get("queued_count", 0)
        summary["evidence_context_completed"] = evidence_context.get(
            "completed_count", 0
        )
        summary["evidence_context_failed"] = evidence_context.get("failed_count", 0)
    return summary


def _pipeline_final_result_for_display(
    run_status: str,
    summary: dict[str, Any],
    stage_outputs: dict[str, dict[str, Any]],
    failure_message: str | None,
) -> dict[str, str]:
    if run_status in {"created", "running"}:
        return {
            "status": "pending",
            "message": "The full pipeline is still running; final interpretation is not available yet.",
        }
    if run_status == "failed":
        return {
            "status": "failed",
            "message": failure_message or "The full pipeline failed before producing a final interpretation.",
        }

    mr_completed = int(summary.get("mr_success") or 0)
    mr_failed = int(summary.get("mr_failed") or 0)
    if mr_completed == 0:
        if mr_failed:
            return {
                "status": "unavailable",
                "message": "No final MR interpretation is available because no MR workflow completed. Check MR Attempts for failure details.",
            }
        return {
            "status": "unavailable",
            "message": "No final MR interpretation is available because the pipeline did not produce a completed MR run.",
        }

    evidence_context = stage_outputs.get("evidence_context_batch", {})
    if evidence_context.get("skipped"):
        return {
            "status": "partial",
            "message": f"MR completed, but Evidence Context was skipped: {evidence_context.get('reason', 'no reason recorded')}.",
        }
    if int(summary.get("evidence_context_completed") or 0) == 0:
        return {
            "status": "partial",
            "message": "MR completed, but no Evidence Context check completed for final contextual interpretation.",
        }
    return {
        "status": "available",
        "message": "MR and Evidence Context stages completed. Review the MR run and evidence checks for the final scientific interpretation.",
    }


def _optional_int_value(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return int(value)


def normalization_page_data(
    project_root: Path,
    *,
    normalization_run_id: int | None = None,
) -> dict[str, Any]:
    """Collect normalization page data and one pending review item."""
    extraction_runs = list_extraction_runs(project_root, limit=100)
    normalization_runs = list_normalization_runs(project_root, limit=100)
    return {
        "extraction_runs": extraction_runs,
        "normalization_runs": normalization_runs,
    }


def list_relations(
    project_root: Path,
    *,
    extraction_run_id: int | None = None,
    limit: int = 100,
    allow_unnormalized_relations: bool = DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
) -> list[dict[str, Any]]:
    """List persisted exposure-outcome relations with evidence."""
    connection = _connect_existing(project_root)
    if connection is None:
        return []
    try:
        if not _table_exists(connection, "exposure_outcome_relations"):
            return []
        normalization_select, normalization_joins = _relation_normalization_sql(
            connection
        )
        where = ""
        params: list[Any] = []
        if extraction_run_id is None:
            pass
        else:
            where = "WHERE exposure_outcome_relations.extraction_run_id = ?"
            params.append(extraction_run_id)
        limit_clause = ""
        if int(limit) > 0:
            limit_clause = "LIMIT ?"
            params.append(int(limit))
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
                {normalization_select}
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
            {normalization_joins}
            {where}
            ORDER BY exposure_outcome_relations.id DESC
            {limit_clause}
            """,
            tuple(params),
        )
        return [
            _relation_list_detail(
                row,
                allow_unnormalized_relations=allow_unnormalized_relations,
            )
            for row in rows
        ]
    finally:
        connection.close()


def _relation_normalization_sql(connection: sqlite3.Connection) -> tuple[str, str]:
    if not _table_exists(connection, "entity_normalizations"):
        return (
            """
                , NULL AS exposure_normalized_name
                , NULL AS exposure_ontology_source
                , NULL AS exposure_ontology_id
                , NULL AS exposure_normalization_score
                , NULL AS exposure_match_status
                , NULL AS outcome_normalized_name
                , NULL AS outcome_ontology_source
                , NULL AS outcome_ontology_id
                , NULL AS outcome_normalization_score
                , NULL AS outcome_match_status""",
            "",
        )
    return (
        """
                , exposure_normalization.normalized_name AS exposure_normalized_name
                , exposure_normalization.ontology_source AS exposure_ontology_source
                , exposure_normalization.ontology_id AS exposure_ontology_id
                , exposure_normalization.score AS exposure_normalization_score
                , exposure_normalization.match_status AS exposure_match_status
                , outcome_normalization.normalized_name AS outcome_normalized_name
                , outcome_normalization.ontology_source AS outcome_ontology_source
                , outcome_normalization.ontology_id AS outcome_ontology_id
                , outcome_normalization.score AS outcome_normalization_score
                , outcome_normalization.match_status AS outcome_match_status""",
        """
            LEFT JOIN entity_normalizations AS exposure_normalization
                ON exposure_normalization.id = (
                    SELECT MAX(entity_normalizations.id)
                    FROM entity_normalizations
                    WHERE entity_normalizations.entity_id = exposure.id
                )
            LEFT JOIN entity_normalizations AS outcome_normalization
                ON outcome_normalization.id = (
                    SELECT MAX(entity_normalizations.id)
                    FROM entity_normalizations
                    WHERE entity_normalizations.entity_id = outcome.id
                )""",
    )


def _relation_list_detail(
    row: sqlite3.Row,
    *,
    allow_unnormalized_relations: bool = DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
) -> dict[str, Any]:
    relation = _row_dict(row)
    missing = _mr_readiness_reasons(
        relation,
        allow_unnormalized_relations=allow_unnormalized_relations,
    )
    relation["mr_readiness"] = "ready" if not missing else "not_ready"
    relation["mr_readiness_reasons"] = missing
    relation["allow_unnormalized_relations"] = allow_unnormalized_relations
    return relation


def _mr_readiness_reasons(
    relation: dict[str, Any],
    *,
    allow_unnormalized_relations: bool = DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
) -> list[str]:
    missing: list[str] = []
    if (
        not allow_unnormalized_relations
        and not _has_text(relation.get("exposure_normalized_name"))
    ):
        missing.append("missing exposure normalization")
    if (
        not allow_unnormalized_relations
        and not _has_text(relation.get("outcome_normalized_name"))
    ):
        missing.append("missing outcome normalization")
    if _looks_like_intervention_or_drug(relation.get("exposure_text")):
        missing.append("exposure looks intervention/drug-like; run manually")
    if _looks_like_non_trait_phrase(relation.get("exposure_text")):
        missing.append("exposure is not a concise MR trait")
    if _looks_like_non_trait_phrase(relation.get("outcome_text")):
        missing.append("outcome is not a concise MR trait")
    return missing


def _looks_like_intervention_or_drug(value: Any) -> bool:
    text = str(value or "").casefold()
    if not text:
        return False
    patterns = [
        "therapy",
        "treatment",
        "treated",
        "administration",
        "supplementation",
        "dose reduction",
        "dose reductions",
        "oral ",
        "intravenous ",
        "subcutaneous ",
        "dialysis dependence",
        "etelcalcetide",
        "cinacalcet",
        "sevelamer",
        "calcitriol",
    ]
    return any(pattern in text for pattern in patterns)


def _looks_like_non_trait_phrase(value: Any) -> bool:
    text = " ".join(str(value or "").casefold().split())
    if not text:
        return False
    if len(text.split()) > 8:
        return True
    patterns = [
        "maintaining ",
        " above ",
        " below ",
        "decrease in ",
        "increase in ",
        "exacerbate ",
        "development and prognosis",
        "dose reduction",
        "dose reductions",
        "variant",
        "mutation",
        "polymorphism",
    ]
    return any(pattern in text for pattern in patterns)


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _relation_context(
    connection: sqlite3.Connection,
    relation_id: int,
) -> dict[str, Any] | None:
    if not _table_exists(connection, "exposure_outcome_relations"):
        return None
    row = _safe_fetchone(
        connection,
        """
        SELECT
            exposure_outcome_relations.id,
            exposure_outcome_relations.extraction_run_id,
            exposure_outcome_relations.confidence,
            exposure_outcome_relations.effect_sign,
            exposure_outcome_relations.status,
            exposure.id AS exposure_entity_id,
            exposure.entity_text AS exposure_text,
            outcome.id AS outcome_entity_id,
            outcome.entity_text AS outcome_text,
            relation_evidence.evidence_text,
            literature_records.title,
            literature_sections.section_title,
            (
                SELECT entity_normalizations.normalized_name
                FROM entity_normalizations
                WHERE entity_normalizations.entity_id = exposure.id
                  AND entity_normalizations.normalized_name IS NOT NULL
                  AND TRIM(entity_normalizations.normalized_name) != ''
                ORDER BY entity_normalizations.id DESC
                LIMIT 1
            ) AS exposure_normalized_name,
            (
                SELECT entity_normalizations.normalized_name
                FROM entity_normalizations
                WHERE entity_normalizations.entity_id = outcome.id
                  AND entity_normalizations.normalized_name IS NOT NULL
                  AND TRIM(entity_normalizations.normalized_name) != ''
                ORDER BY entity_normalizations.id DESC
                LIMIT 1
            ) AS outcome_normalized_name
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
        WHERE exposure_outcome_relations.id = ?
        ORDER BY relation_evidence.id
        LIMIT 1
        """,
        (relation_id,),
    )
    return _row_dict(row) if row is not None else None


def _selection_detail(row: sqlite3.Row) -> dict[str, Any]:
    selection = _row_dict(row)
    return {
        **selection,
        "query": _json_loads_mapping(selection.pop("query_json", "")),
        "metadata": _json_loads_mapping(selection.pop("metadata_json", "")),
    }


def _mr_result_detail(row: sqlite3.Row) -> dict[str, Any]:
    result = _row_dict(row)
    return {
        **result,
        "diagnostics": _json_loads_mapping(result.pop("diagnostics_json", "")),
    }


def _sensitivity_summary_detail(summary) -> dict[str, Any]:
    return {
        "mr_signal": summary.mr_signal,
        "method_consistency": summary.method_consistency,
        "heterogeneity_status": summary.heterogeneity_status,
        "pleiotropy_status": summary.pleiotropy_status,
        "outlier_status": summary.outlier_status,
        "steiger_direction": summary.steiger_direction,
        "evidence_strength": summary.evidence_strength,
        "interpretation": summary.interpretation,
        "summary": summary.summary,
        "diagnostics": summary.diagnostics,
    }


def _evidence_context_detail(
    connection: sqlite3.Connection,
    run_id: int,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    if not _table_exists(connection, "mr_evidence_context_checks"):
        return [], None
    check_columns = _table_columns(connection, "mr_evidence_context_checks")
    synthesis_select = (
        "synthesis_json"
        if "synthesis_json" in check_columns
        else "'{}' AS synthesis_json"
    )
    checks = _safe_fetchall(
        connection,
        f"""
        SELECT
            id, mr_run_id, status, prior_mr_status, rct_status,
            source_observation_alignment, interpretation_category,
            interpretation_summary, {synthesis_select}, query_json, config_json,
            failure_message, started_at, finished_at
        FROM mr_evidence_context_checks
        WHERE mr_run_id = ?
        ORDER BY id DESC
        """,
        (run_id,),
    )
    check_values = []
    for row in checks:
        value = _row_dict(row)
        value["synthesis"] = _json_loads_value(
            value.pop("synthesis_json", None),
            {},
        )
        value["queries"] = _json_loads_value(value.pop("query_json", None), [])
        value["config"] = _json_loads_value(value.pop("config_json", None), {})
        check_values.append(value)
    if not check_values:
        return [], None

    latest = check_values[0]
    item_columns = _table_columns(connection, "mr_evidence_context_items")

    def item_column(name: str, fallback: str) -> str:
        return name if name in item_columns else f"{fallback} AS {name}"

    items = _safe_fetchall(
        connection,
        f"""
        SELECT
            item.id, item.literature_id, item.evidence_type,
            item.study_direction, item.reported_result, item.relevance,
            item.comparability,
            {item_column('reported_exposure', 'NULL')},
            {item_column('reported_outcome', 'NULL')},
            {item_column('exposure_match', "'uncertain'")},
            {item_column('outcome_match', "'uncertain'")},
            {item_column('question_relationship', "'uncertain'")},
            {item_column('mechanistic_pathway', 'NULL')},
            item.rationale, item.supporting_excerpt, item.created_at,
            literature.pmid, literature.title,
            literature.journal, literature.publication_year
        FROM mr_evidence_context_items AS item
        JOIN literature_records AS literature ON literature.id = item.literature_id
        WHERE item.check_id = ?
        ORDER BY item.id
        """,
        (latest["id"],),
    )
    item_values = [_row_dict(row) for row in items]
    direct_items = [
        item for item in item_values if item["question_relationship"] == "direct"
    ]
    related_items = [
        item
        for item in item_values
        if item["question_relationship"] == "mechanistically_related"
    ]
    other_items = [
        item
        for item in item_values
        if item["question_relationship"] not in {"direct", "mechanistically_related"}
    ]
    cited_ids = set(latest["synthesis"].get("cited_literature_ids", []))
    return check_values, {
        "check": latest,
        "items": item_values,
        "direct_items": direct_items,
        "related_items": related_items,
        "other_items": other_items,
        "cited_items": [
            item for item in item_values if item["literature_id"] in cited_ids
        ],
    }


def _json_loads_mapping(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_loads_value(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _removed_reason_counts_from_rows(removed_snps: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for snp in removed_snps:
        reason = snp.get("remove_reason") or "unknown"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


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


def _table_columns(connection: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        str(row["name"])
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }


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


def _extraction_config(
    *,
    method_type: str,
    min_confidence: float,
    use_default_terms: bool,
    exposure_terms: str,
    outcome_terms: str,
) -> dict[str, Any]:
    if method_type in {"ai", "llm"}:
        return {}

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


def _normalization_config(
    config: dict[str, Any],
    method_type: str,
    *,
    max_workers: int | None = None,
) -> dict[str, Any]:
    if method_type == "gilda":
        return dict(config.get("entity_normalization", {}).get("gilda", {}))
    if method_type == "ai_gilda":
        entity_config = config.get("entity_normalization", {})
        method_config = dict(entity_config.get("ai_gilda", {}))
        method_config["gilda"] = dict(entity_config.get("gilda", {}))
        if max_workers is not None:
            method_config["max_workers"] = max(1, int(max_workers))
        return method_config
    return {}


def _bounded_worker_count(value: int | None) -> int:
    try:
        parsed = int(value if value is not None else DEFAULT_MR_BATCH_WORKERS)
    except (TypeError, ValueError):
        parsed = DEFAULT_MR_BATCH_WORKERS
    return max(1, min(parsed, MAX_MR_BATCH_WORKERS))


def _bounded_evidence_context_worker_count(value: int | None) -> int:
    try:
        parsed = int(
            value
            if value is not None
            else DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS
        )
    except (TypeError, ValueError):
        parsed = DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS
    return max(1, min(parsed, MAX_EVIDENCE_CONTEXT_BATCH_WORKERS))


def _ai_gilda_max_workers(config: dict[str, Any]) -> int:
    try:
        return int(
            config.get("entity_normalization", {})
            .get("ai_gilda", {})
            .get("max_workers", 16)
        )
    except (TypeError, ValueError):
        return 16


def _stale_cutoff(stale_after_hours: int) -> str:
    hours = max(1, int(stale_after_hours))
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _evidence_context_ai_client(config: dict[str, Any]):
    ai_config = load_ai_config(config)
    if not ai_config.enabled or ai_config.api_key is None:
        return None
    return create_ai_client(config)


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
        "diagnostics": result.diagnostics,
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


def _mr_workflow_summary(result, allowance_headers: dict[str, str]) -> dict[str, Any]:
    retained = [
        snp for snp in result.harmonized_snps if snp.harmonization_status == "retained"
    ]
    removed = [
        snp for snp in result.harmonized_snps if snp.harmonization_status != "retained"
    ]
    return {
        "status": result.status,
        "failure_reason": result.failure_reason,
        "failure_message": result.failure_message,
        "mr_run_id": result.mr_run_id,
        "dataset_pair_strategy": result.config.get("mr", {}).get(
            "dataset_pair_strategy"
        ),
        "allowance_headers": dict(allowance_headers),
        "exposure": _trait_match_summary(result.exposure),
        "outcome": _trait_match_summary(result.outcome),
        "exposure_instrument_count": len(result.exposure_instruments),
        "outcome_association_count": len(result.outcome_associations),
        "harmonized_retained_count": len(retained),
        "harmonized_removed_count": len(removed),
        "removed_reasons": _removed_reason_counts(removed),
        "mr_results": [
            {
                "method_name": mr_result.method_name,
                "estimate": mr_result.estimate,
                "standard_error": mr_result.standard_error,
                "p_value": mr_result.p_value,
                "snp_count": mr_result.snp_count,
                "diagnostics": mr_result.diagnostics,
            }
            for mr_result in result.mr_results
        ],
    }


def _trait_match_summary(match) -> dict[str, Any]:
    selected = match.selected_candidate
    return {
        "target": {
            "role": match.target.role,
            "entity_text": match.target.entity_text,
            "normalized_name": match.target.normalized_name,
            "evidence_text": match.target.evidence_text,
        },
        "queries": match.queries,
        "query_generation": _query_plan_summary(match.query_generation),
        "query_refinements": [
            _query_plan_summary(refinement)
            for refinement in match.query_refinements
        ],
        "query_searches": [
            _query_search_summary(query_search)
            for query_search in match.query_searches
        ],
        "selection_attempts": [
            _selection_attempt_summary(selection)
            for selection in match.selection_attempts
        ],
        "selected": _trait_candidate_summary(selected) if selected else None,
        "selection": (
            {
                "match_status": match.selection.match_status,
                "confidence": match.selection.confidence,
                "selection_method": match.selection.selection_method,
                "reasoning_summary": match.selection.reasoning_summary,
                "preferred_reasoning_summary": (
                    match.selection.preferred_reasoning_summary
                ),
                "accepted_candidate_ids": [
                    candidate.dataset.provider_dataset_id
                    for candidate in match.selection.accepted_candidates
                ],
                "rejected_candidate_ids": match.selection.rejected_candidate_ids,
                "retry_queries": match.selection.retry_queries,
            }
            if match.selection
            else None
        ),
        "candidates": [
            _trait_candidate_summary(candidate) for candidate in match.candidates[:10]
        ],
    }


def _query_search_summary(query_search) -> dict[str, Any]:
    return {
        "query": query_search.query,
        "stage": query_search.stage,
        "refinement_round": query_search.refinement_round,
        "candidate_count": len(query_search.candidates),
        "top_candidates": [
            _trait_candidate_summary(candidate)
            for candidate in query_search.candidates[:3]
        ],
    }


def _selection_attempt_summary(selection) -> dict[str, Any]:
    return {
        "match_status": selection.match_status,
        "confidence": selection.confidence,
        "selection_method": selection.selection_method,
        "reasoning_summary": selection.reasoning_summary,
        "preferred_reasoning_summary": selection.preferred_reasoning_summary,
        "accepted_candidate_ids": [
            candidate.dataset.provider_dataset_id
            for candidate in selection.accepted_candidates
        ],
        "preferred_candidate_id": (
            selection.candidate.dataset.provider_dataset_id
            if selection.candidate
            else None
        ),
        "rejected_candidate_ids": selection.rejected_candidate_ids,
        "retry_queries": selection.retry_queries,
    }


def _query_plan_summary(plan) -> dict[str, Any] | None:
    if plan is None:
        return None
    return {
        "queries": plan.queries,
        "broad_queries": plan.broad_queries,
        "excluded_queries": plan.excluded_queries,
        "confidence": plan.confidence,
        "reasoning_summary": plan.reasoning_summary,
        "generation_method": plan.generation_method,
        "task_type": plan.task_type,
        "refinement_round": plan.refinement_round,
    }


def _trait_candidate_summary(candidate) -> dict[str, Any]:
    dataset = candidate.dataset
    return {
        "provider_dataset_id": dataset.provider_dataset_id,
        "trait_name": dataset.trait_name,
        "population": dataset.population,
        "sample_size": dataset.sample_size,
        "score": candidate.score,
        "match_status": candidate.match_status,
        "query": candidate.query,
        "reasons": candidate.reasons,
    }


def _removed_reason_counts(removed_snps: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for snp in removed_snps:
        reason = snp.remove_reason or "unknown"
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _resolve_candidate_limit(
    max_candidates: int | None,
    trait_search_config: dict[str, Any],
) -> int | None:
    if max_candidates is None:
        return int(trait_search_config.get("max_candidates_per_query", 20))
    if max_candidates <= 0:
        return None
    return max_candidates


def _apply_trait_search_override(
    trait_search_config: dict[str, Any],
    key: str,
    value: int | None,
) -> None:
    if value is None:
        return
    trait_search_config[key] = max(0, value)


def _resolve_population_preference(population: str) -> str | None:
    value = population.strip()
    if not value or value.casefold() == "all":
        return None
    return value


def _resolve_dataset_pair_strategy(
    dataset_pair_strategy: str,
    config: dict[str, Any],
) -> str:
    value = dataset_pair_strategy.strip()
    if value in MR_DATASET_PAIR_STRATEGIES:
        return value
    configured = str(config.get("mr", {}).get("dataset_pair_strategy", "")).strip()
    if configured in MR_DATASET_PAIR_STRATEGIES:
        return configured
    return "ai_best_match"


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

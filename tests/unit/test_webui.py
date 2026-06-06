from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx

from exposure_outcome.database import initialize_extraction_schema
from storage.literature import initialize_literature_schema
from webui.app import create_app
from webui.services import dashboard_data, database_page_data, save_normalization_review


def test_webui_app_registers_expected_routes(tmp_path):
    _write_config(tmp_path)

    app = create_app(project_root=tmp_path, start_datasette=False)
    route_paths = {route.path for route in app.routes}

    assert "/" in route_paths
    assert "/normalization" in route_paths
    assert "/database" in route_paths
    assert app.state.project_root == tmp_path


def test_webui_dashboard_reports_missing_database(tmp_path):
    _write_config(tmp_path)

    data = dashboard_data(tmp_path)

    assert data["database_exists"] is False
    assert data["stats"]["literature_records"] == 0
    assert data["stats"]["normalization_runs"] == 0


def test_webui_database_page_data_has_datasette_fallback(tmp_path):
    _write_config(tmp_path)

    data = database_page_data(tmp_path)

    assert data["datasette_url"] == "http://127.0.0.1:8001"
    assert data["datasette_command"].startswith("datasette ")


def test_webui_primary_pages_render(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_pages():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            for path in [
                "/",
                "/literature",
                "/extraction",
                "/normalization",
                "/runs",
                "/relations",
                "/database",
                "/config",
            ]:
                response = await client.get(path)
                assert response.status_code == 200

    asyncio.run(request_pages())


def test_webui_saves_entity_normalization_review(tmp_path):
    database_path = _write_config(tmp_path)
    normalization_id = _seed_normalization_result(database_path)

    save_normalization_review(
        tmp_path,
        entity_normalization_id=normalization_id,
        review_status="broad",
        review_note="Too generic",
        reviewer="tester",
    )

    connection = sqlite3.connect(database_path)
    try:
        row = connection.execute("""
            SELECT entity_normalization_id, review_status, review_note, reviewer
            FROM entity_normalization_reviews
            """).fetchone()
    finally:
        connection.close()

    assert row == (normalization_id, "broad", "Too generic", "tester")


def _write_config(project_root: Path) -> Path:
    config_dir = project_root / "config"
    config_dir.mkdir()
    database_path = project_root / "data/pipeline.db"
    config_dir.joinpath("default.yml").write_text(
        f"""
paths:
  database_url: sqlite:///{database_path}
  cache_dir: .cache/mr-pipeline
literature:
  max_records: 5
entity_normalization:
  gilda:
    accept_score: 0.8
""",
        encoding="utf-8",
    )
    config_dir.joinpath("local.example.yml").write_text(
        """
literature:
  email: your.email@example.com
""",
        encoding="utf-8",
    )
    return database_path


def _seed_normalization_result(database_path: Path) -> int:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    now = datetime.now(timezone.utc).isoformat()

    literature_cursor = connection.execute(
        """
        INSERT INTO literature_records (
            pmid, pmcid, doi, title, available_text_level, source_database,
            retrieved_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("1", None, None, "Article", "abstract", "pubmed", now, now),
    )
    section_cursor = connection.execute(
        """
        INSERT INTO literature_sections (
            literature_id, section_type, section_order, section_title, section_text
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            literature_cursor.lastrowid,
            "abstract",
            1,
            "Abstract",
            "Uric acid production is regulated by gut microbiota.",
        ),
    )
    config_cursor = connection.execute(
        """
        INSERT INTO extraction_configs (method_type, model_name, config_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        ("rule_based", None, "{}", now),
    )
    run_cursor = connection.execute(
        """
        INSERT INTO extraction_runs (config_id, status, started_at, finished_at, record_count)
        VALUES (?, ?, ?, ?, ?)
        """,
        (config_cursor.lastrowid, "completed", now, now, 1),
    )
    entity_cursor = connection.execute(
        """
        INSERT INTO extracted_entities (
            extraction_run_id, section_id, entity_text, start_offset,
            end_offset, confidence
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            run_cursor.lastrowid,
            section_cursor.lastrowid,
            "uric acid production",
            0,
            20,
            0.8,
        ),
    )
    normalization_run_cursor = connection.execute(
        """
        INSERT INTO normalization_runs (
            extraction_run_id, method_type, normalizer_name, normalizer_version,
            config_json, status, started_at, finished_at, entity_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_cursor.lastrowid,
            "gilda",
            "gilda",
            "test",
            "{}",
            "completed",
            now,
            now,
            1,
        ),
    )
    normalization_cursor = connection.execute(
        """
        INSERT INTO entity_normalizations (
            normalization_run_id, entity_id, matched_text, normalized_name,
            ontology_source, ontology_id, score, match_status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            normalization_run_cursor.lastrowid,
            entity_cursor.lastrowid,
            "uric acid",
            "uric acid",
            "CHEBI",
            "CHEBI:27226",
            0.77,
            "needs_review",
            now,
        ),
    )
    connection.commit()
    connection.close()
    return int(normalization_cursor.lastrowid)

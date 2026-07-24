from __future__ import annotations

import ast
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from exposure_outcome.database import initialize_extraction_schema
from mr_analysis import initialize_mr_schema
from webui.service_modules import (
    evidence,
    extraction,
    jobs,
    literature,
    mr,
    normalization,
    reports,
)

SERVICE_ROOT = Path(__file__).parents[2] / "src" / "webui" / "service_modules"


def test_webui_workflows_have_explicit_domain_service_entrypoints():
    assert callable(literature.retrieve)
    assert callable(extraction.run_plain_text)
    assert callable(extraction.run_database)
    assert callable(normalization.run)
    assert callable(mr.run_from_form)
    assert callable(evidence.run)
    assert callable(evidence.start)
    assert callable(evidence.complete)
    assert callable(jobs.build_coordinator)
    assert callable(reports.generate)


def test_domain_services_do_not_import_the_compatibility_facade():
    for path in SERVICE_ROOT.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported_modules = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        }
        imported_modules.update(
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        )
        assert "webui.services" not in imported_modules, path.name


def test_evidence_domain_starts_reuses_and_marks_failed_checks(
    tmp_path,
    monkeypatch,
):
    database_path = tmp_path / "pipeline.db"

    @contextmanager
    def connection_factory():
        connection = sqlite3.connect(database_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    with connection_factory() as connection:
        initialize_extraction_schema(connection)
        initialize_mr_schema(connection)
        cursor = connection.execute("""
            INSERT INTO mr_runs (
                relation_id, status, config_json, started_at, finished_at,
                instrument_count, harmonized_snp_count
            ) VALUES (NULL, 'completed', '{}', '2025-01-01', '2025-01-01', 3, 3)
            """)
        connection.commit()
        run_id = int(cursor.lastrowid)

    first = evidence.start(
        run_id,
        config={},
        connection_factory=connection_factory,
    )
    second = evidence.start(
        run_id,
        config={},
        connection_factory=connection_factory,
    )

    assert first["started"] is True
    assert second == {
        "check_id": first["check_id"],
        "status": "running",
        "started": False,
    }

    monkeypatch.setattr(
        evidence,
        "run_existing_evidence_context_check",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("fixture failure")),
    )
    result = evidence.complete(
        tmp_path,
        int(first["check_id"]),
        config={},
        connection_factory=connection_factory,
    )

    assert result["status"] == "failed"
    with connection_factory() as connection:
        row = connection.execute(
            """
            SELECT status, failure_message
            FROM mr_evidence_context_checks
            WHERE id = ?
            """,
            (first["check_id"],),
        ).fetchone()
    assert tuple(row) == ("failed", "fixture failure")

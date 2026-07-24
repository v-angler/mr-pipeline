from __future__ import annotations

import sqlite3
from pathlib import Path

from mr_analysis import initialize_mr_schema
from storage.database import connect_database
from storage.literature import initialize_literature_schema

FIXTURES = Path(__file__).parents[1] / "fixtures"


def test_v1_0_database_upgrades_without_losing_existing_data(tmp_path):
    database_path = tmp_path / "data" / "pipeline.db"
    database_path.parent.mkdir()
    legacy = sqlite3.connect(database_path)
    legacy.executescript((FIXTURES / "v1_0_schema.sql").read_text(encoding="utf-8"))
    legacy.close()
    config = {"paths": {"database_url": "sqlite:///data/pipeline.db"}}

    connection = connect_database(config, tmp_path)
    initialize_literature_schema(connection)
    initialize_mr_schema(connection)

    assert connection.execute(
        "SELECT value FROM legacy_marker WHERE id = 1"
    ).fetchone() == ("preserve-me",)
    assert connection.execute(
        "SELECT query FROM literature_retrieval_runs WHERE id = 1"
    ).fetchone() == ("legacy query",)
    assert connection.execute(
        "SELECT relation_id, status FROM mr_runs WHERE id = 1"
    ).fetchone() == (7, "completed")
    assert connection.execute(
        "SELECT snp FROM mr_harmonized_snps WHERE id = 1"
    ).fetchone() == ("rs1",)
    assert _column_names(connection, "literature_retrieval_runs") >= {
        "source_type",
        "source_id",
    }
    assert _column_names(connection, "mr_harmonized_snps") >= {
        "exposure_effect_allele_frequency",
        "outcome_effect_allele_frequency",
    }
    relation_id_column = {
        row[1]: row for row in connection.execute("PRAGMA table_info(mr_runs)")
    }["relation_id"]
    assert relation_id_column[3] == 0
    assert connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 1100"
    ).fetchone() == ("v1.1 migration baseline",)
    connection.close()

    assert len(list(database_path.parent.glob("pipeline.db.*.bak"))) == 1


def _column_names(connection: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        str(row[1]) for row in connection.execute(f"PRAGMA table_info({table_name})")
    }

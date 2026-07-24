from __future__ import annotations

import sqlite3

from storage.database import connect_database


def test_connect_database_backs_up_legacy_database_once(tmp_path):
    database_path = tmp_path / "data" / "pipeline.db"
    database_path.parent.mkdir()
    legacy = sqlite3.connect(database_path)
    legacy.execute("CREATE TABLE legacy_data (id INTEGER PRIMARY KEY)")
    legacy.execute("INSERT INTO legacy_data VALUES (1)")
    legacy.commit()
    legacy.close()
    config = {"paths": {"database_url": "sqlite:///data/pipeline.db"}}

    connection = connect_database(config, tmp_path)
    assert connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 1100"
    ).fetchone() == ("v1.1 migration baseline",)
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    connection.close()

    backups = list(database_path.parent.glob("pipeline.db.*.bak"))
    assert len(backups) == 1
    second = connect_database(config, tmp_path)
    second.close()
    assert list(database_path.parent.glob("pipeline.db.*.bak")) == backups

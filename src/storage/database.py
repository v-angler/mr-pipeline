"""Shared SQLite connection helpers."""

from __future__ import annotations

import sqlite3
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def sqlite_path_from_config(config: dict[str, Any], project_root: Path | None = None) -> Path:
    """Resolve the configured sqlite:/// URL to a local database path."""
    database_url = config["paths"]["database_url"]
    if not database_url.startswith("sqlite:///"):
        raise ValueError(f"Only sqlite:/// database URLs are supported: {database_url}")

    path_text = database_url.removeprefix("sqlite:///")
    database_path = Path(path_text)
    if not database_path.is_absolute() and project_root is not None:
        database_path = project_root / database_path
    database_path.parent.mkdir(parents=True, exist_ok=True)
    return database_path


def connect_database(config: dict[str, Any], project_root: Path | None = None) -> sqlite3.Connection:
    """Open the configured SQLite database with foreign-key enforcement enabled."""
    database_path = sqlite_path_from_config(config, project_root)
    existing_database = database_path.exists() and database_path.stat().st_size > 0
    connection = sqlite3.connect(database_path, timeout=30)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    connection.execute("PRAGMA journal_mode = WAL")
    initialize_schema_migrations(connection)
    baseline = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 1100"
    ).fetchone()
    if baseline is None:
        if existing_database:
            backup_database(database_path)
        apply_migration(
            connection,
            version=1100,
            name="v1.1 migration baseline",
            statements="",
        )
    return connection


def initialize_schema_migrations(connection: sqlite3.Connection) -> None:
    """Create the ordered schema-migration ledger."""
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    connection.commit()


def apply_migration(
    connection: sqlite3.Connection,
    *,
    version: int,
    name: str,
    statements: str,
) -> bool:
    """Apply one idempotently tracked migration and return whether it ran."""
    initialize_schema_migrations(connection)
    if connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = ?",
        (version,),
    ).fetchone():
        return False
    with connection:
        connection.executescript(statements)
        connection.execute(
            """
            INSERT INTO schema_migrations (version, name, applied_at)
            VALUES (?, ?, ?)
            """,
            (version, name, datetime.now(timezone.utc).isoformat()),
        )
    return True


def backup_database(database_path: Path) -> Path | None:
    """Create a timestamped backup of an existing non-empty SQLite database."""
    if not database_path.exists() or database_path.stat().st_size == 0:
        return None
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = database_path.with_suffix(f"{database_path.suffix}.{timestamp}.bak")
    shutil.copy2(database_path, backup_path)
    return backup_path

"""Shared SQLite connection helpers."""

from __future__ import annotations

import sqlite3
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
    connection = sqlite3.connect(
        sqlite_path_from_config(config, project_root),
        timeout=30,
    )
    connection.execute("PRAGMA foreign_keys = ON")
    return connection

"""Compatibility exports for literature storage helpers."""

from storage.database import connect_database, sqlite_path_from_config
from storage.literature import initialize_literature_schema, upsert_literature_record

__all__ = [
    "connect_database",
    "initialize_literature_schema",
    "sqlite_path_from_config",
    "upsert_literature_record",
]

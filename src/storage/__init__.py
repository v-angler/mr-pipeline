"""Shared storage infrastructure for MR pipeline stages."""

from .database import connect_database, sqlite_path_from_config
from .literature import initialize_literature_schema, upsert_literature_record

__all__ = [
    "connect_database",
    "initialize_literature_schema",
    "sqlite_path_from_config",
    "upsert_literature_record",
]

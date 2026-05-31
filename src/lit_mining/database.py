"""SQLite persistence for biomedical literature records."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import LiteratureRecord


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
    connection = sqlite3.connect(sqlite_path_from_config(config, project_root))
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_literature_schema(connection: sqlite3.Connection) -> None:
    """Create literature tables and indexes if they do not already exist."""
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS literature_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pmid TEXT UNIQUE,
            pmcid TEXT UNIQUE,
            doi TEXT UNIQUE,
            title TEXT NOT NULL,
            abstract TEXT,
            available_text_level TEXT NOT NULL,
            source_database TEXT NOT NULL,
            journal TEXT,
            publication_year INTEGER,
            publication_date TEXT,
            retrieved_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS literature_sections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            literature_id INTEGER NOT NULL,
            section_order INTEGER NOT NULL,
            section_title TEXT,
            section_text TEXT NOT NULL,
            FOREIGN KEY (literature_id) REFERENCES literature_records(id) ON DELETE CASCADE,
            UNIQUE (literature_id, section_order)
        );

        CREATE TABLE IF NOT EXISTS authors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            orcid TEXT UNIQUE,
            last_name TEXT,
            fore_name TEXT,
            initials TEXT,
            normalized_name TEXT
        );

        CREATE TABLE IF NOT EXISTS literature_authorships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            literature_id INTEGER NOT NULL,
            author_id INTEGER NOT NULL,
            author_order INTEGER NOT NULL,
            FOREIGN KEY (literature_id) REFERENCES literature_records(id) ON DELETE CASCADE,
            FOREIGN KEY (author_id) REFERENCES authors(id) ON DELETE CASCADE,
            UNIQUE (literature_id, author_order),
            UNIQUE (literature_id, author_id)
        );

        CREATE TABLE IF NOT EXISTS literature_terms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            literature_id INTEGER NOT NULL,
            term_type TEXT NOT NULL,
            term TEXT NOT NULL,
            FOREIGN KEY (literature_id) REFERENCES literature_records(id) ON DELETE CASCADE,
            UNIQUE (literature_id, term_type, term)
        );

        CREATE INDEX IF NOT EXISTS idx_literature_sections_literature_id_order
        ON literature_sections(literature_id, section_order);

        CREATE INDEX IF NOT EXISTS idx_authors_normalized_name
        ON authors(normalized_name);

        CREATE INDEX IF NOT EXISTS idx_literature_authorships_literature_id_order
        ON literature_authorships(literature_id, author_order);

        CREATE INDEX IF NOT EXISTS idx_literature_authorships_author_id
        ON literature_authorships(author_id);

        CREATE INDEX IF NOT EXISTS idx_literature_terms_literature_id_type
        ON literature_terms(literature_id, term_type);
        """
    )
    connection.commit()


def upsert_literature_record(connection: sqlite3.Connection, record: LiteratureRecord) -> int:
    """Insert or update one literature record and replace its child rows."""
    now = datetime.now(timezone.utc).isoformat()
    existing_id = _find_existing_literature_id(connection, record)
    values = (
        record.pmid,
        record.pmcid,
        record.doi,
        record.title,
        record.abstract,
        record.available_text_level,
        record.source_database,
        record.journal,
        record.publication_year,
        record.publication_date,
        record.retrieved_at,
        now,
    )

    if existing_id is None:
        # New records preserve the retrieval timestamp from the parsed model.
        cursor = connection.execute(
            """
            INSERT INTO literature_records (
                pmid, pmcid, doi, title, abstract, available_text_level, source_database,
                journal, publication_year, publication_date, retrieved_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        literature_id = int(cursor.lastrowid)
    else:
        # Existing records are matched by PMID, PMCID, or DOI and get a fresh update time.
        literature_id = existing_id
        connection.execute(
            """
            UPDATE literature_records
            SET pmid = ?, pmcid = ?, doi = ?, title = ?, abstract = ?,
                available_text_level = ?, source_database = ?, journal = ?, publication_year = ?,
                publication_date = ?, retrieved_at = ?, updated_at = ?
            WHERE id = ?
            """,
            values + (literature_id,),
        )

    _replace_child_rows(connection, literature_id, record)
    connection.commit()
    return literature_id


def _find_existing_literature_id(
    connection: sqlite3.Connection,
    record: LiteratureRecord,
) -> int | None:
    """Find an existing article by any stable external identifier."""
    clauses = []
    values = []
    for column in ["pmid", "pmcid", "doi"]:
        value = getattr(record, column)
        if value:
            clauses.append(f"{column} = ?")
            values.append(value)

    if not clauses:
        return None

    row = connection.execute(
        f"SELECT id FROM literature_records WHERE {' OR '.join(clauses)} LIMIT 1",
        values,
    ).fetchone()
    return int(row[0]) if row else None


def _replace_child_rows(
    connection: sqlite3.Connection,
    literature_id: int,
    record: LiteratureRecord,
) -> None:
    """Replace one-to-many child rows after the parent article is upserted."""
    connection.execute("DELETE FROM literature_sections WHERE literature_id = ?", (literature_id,))
    connection.execute("DELETE FROM literature_authorships WHERE literature_id = ?", (literature_id,))
    connection.execute("DELETE FROM literature_terms WHERE literature_id = ?", (literature_id,))

    connection.executemany(
        """
        INSERT INTO literature_sections (literature_id, section_order, section_title, section_text)
        VALUES (?, ?, ?, ?)
        """,
        [(literature_id, section.order, section.title, section.text) for section in record.sections],
    )
    for author in record.authors:
        author_id = _upsert_author(connection, author)
        connection.execute(
            """
            INSERT INTO literature_authorships (literature_id, author_id, author_order)
            VALUES (?, ?, ?)
            """,
            (literature_id, author_id, author.order),
        )
    connection.executemany(
        """
        INSERT INTO literature_terms (literature_id, term_type, term)
        VALUES (?, ?, ?)
        """,
        [(literature_id, term.term_type, term.term) for term in record.terms],
    )


def _upsert_author(connection: sqlite3.Connection, author) -> int:
    """Insert or update a deduplicated author row."""
    existing_id = _find_existing_author_id(connection, author)
    values = (
        author.orcid,
        author.last_name,
        author.fore_name,
        author.initials,
        author.normalized_name,
    )

    if existing_id is None:
        cursor = connection.execute(
            """
            INSERT INTO authors (orcid, last_name, fore_name, initials, normalized_name)
            VALUES (?, ?, ?, ?, ?)
            """,
            values,
        )
        return int(cursor.lastrowid)

    connection.execute(
        """
        UPDATE authors
        SET orcid = ?, last_name = ?, fore_name = ?, initials = ?, normalized_name = ?
        WHERE id = ?
        """,
        values + (existing_id,),
    )
    return existing_id


def _find_existing_author_id(connection: sqlite3.Connection, author) -> int | None:
    """Find an existing author only when a stable ORCID is available."""
    if author.orcid:
        row = connection.execute(
            "SELECT id FROM authors WHERE orcid = ? LIMIT 1",
            (author.orcid,),
        ).fetchone()
        if row:
            return int(row[0])

    return None

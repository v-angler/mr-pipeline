"""SQLite persistence for biomedical literature records."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lit_mining.models import LiteratureRecord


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
            section_type TEXT NOT NULL,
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

        CREATE TABLE IF NOT EXISTS literature_retrieval_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_type TEXT,
            source_id INTEGER,
            query TEXT NOT NULL,
            max_records INTEGER NOT NULL,
            record_count INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (source_type, source_id)
        );

        CREATE TABLE IF NOT EXISTS literature_retrieval_run_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            retrieval_run_id INTEGER NOT NULL,
            literature_id INTEGER NOT NULL,
            record_order INTEGER NOT NULL,
            FOREIGN KEY (retrieval_run_id) REFERENCES literature_retrieval_runs(id) ON DELETE CASCADE,
            FOREIGN KEY (literature_id) REFERENCES literature_records(id) ON DELETE CASCADE,
            UNIQUE (retrieval_run_id, literature_id),
            UNIQUE (retrieval_run_id, record_order)
        );

        CREATE INDEX IF NOT EXISTS idx_literature_sections_literature_id_order
        ON literature_sections(literature_id, section_order);

        CREATE INDEX IF NOT EXISTS idx_literature_sections_section_type
        ON literature_sections(section_type);

        CREATE INDEX IF NOT EXISTS idx_authors_normalized_name
        ON authors(normalized_name);

        CREATE INDEX IF NOT EXISTS idx_literature_authorships_literature_id_order
        ON literature_authorships(literature_id, author_order);

        CREATE INDEX IF NOT EXISTS idx_literature_authorships_author_id
        ON literature_authorships(author_id);

        CREATE INDEX IF NOT EXISTS idx_literature_terms_literature_id_type
        ON literature_terms(literature_id, term_type);

        CREATE INDEX IF NOT EXISTS idx_literature_retrieval_runs_created_at
        ON literature_retrieval_runs(created_at);

        CREATE INDEX IF NOT EXISTS idx_literature_retrieval_run_records_run_id
        ON literature_retrieval_run_records(retrieval_run_id);

        CREATE INDEX IF NOT EXISTS idx_literature_retrieval_run_records_literature_id
        ON literature_retrieval_run_records(literature_id);
        """
    )
    _ensure_column(
        connection,
        table_name="literature_retrieval_runs",
        column_name="source_type",
        column_definition="TEXT",
    )
    _ensure_column(
        connection,
        table_name="literature_retrieval_runs",
        column_name="source_id",
        column_definition="INTEGER",
    )
    connection.commit()


def create_literature_retrieval_run(
    connection: sqlite3.Connection,
    *,
    query: str,
    max_records: int,
    literature_ids: list[int],
    source_type: str | None = None,
    source_id: int | None = None,
    created_at: str | None = None,
) -> int:
    """Persist the set of literature records returned by one retrieval request."""
    if source_type is not None and source_id is not None:
        existing = connection.execute(
            """
            SELECT id
            FROM literature_retrieval_runs
            WHERE source_type = ? AND source_id = ?
            """,
            (source_type, int(source_id)),
        ).fetchone()
        if existing is not None:
            return int(existing[0])
    now = created_at or datetime.now(timezone.utc).isoformat()
    cursor = connection.execute(
        """
        INSERT INTO literature_retrieval_runs (
            source_type, source_id, query, max_records, record_count, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            source_type,
            int(source_id) if source_id is not None else None,
            query,
            int(max_records),
            len(literature_ids),
            now,
        ),
    )
    run_id = int(cursor.lastrowid)
    connection.executemany(
        """
        INSERT INTO literature_retrieval_run_records (
            retrieval_run_id, literature_id, record_order
        ) VALUES (?, ?, ?)
        """,
        [
            (run_id, int(literature_id), index)
            for index, literature_id in enumerate(literature_ids, start=1)
        ],
    )
    connection.commit()
    return run_id


def upsert_literature_record(connection: sqlite3.Connection, record: LiteratureRecord) -> int:
    """Insert or update one literature record and replace its child rows."""
    now = datetime.now(timezone.utc).isoformat()
    existing_id = _find_existing_literature_id(connection, record)
    values = (
        record.pmid,
        record.pmcid,
        record.doi,
        record.title,
        record.available_text_level,
        record.source_database,
        record.journal,
        record.publication_year,
        record.publication_date,
        record.retrieved_at,
        now,
    )

    if existing_id is None:
        cursor = connection.execute(
            """
            INSERT INTO literature_records (
                pmid, pmcid, doi, title, available_text_level, source_database,
                journal, publication_year, publication_date, retrieved_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        literature_id = int(cursor.lastrowid)
    else:
        literature_id = existing_id
        connection.execute(
            """
            UPDATE literature_records
            SET pmid = ?, pmcid = ?, doi = ?, title = ?,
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


def _ensure_column(
    connection: sqlite3.Connection,
    *,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    columns = {
        row[1]
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name not in columns:
        connection.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
        )


def _replace_child_rows(
    connection: sqlite3.Connection,
    literature_id: int,
    record: LiteratureRecord,
) -> None:
    """Replace one-to-many child rows after the parent article is upserted."""
    connection.execute("DELETE FROM literature_authorships WHERE literature_id = ?", (literature_id,))
    connection.execute("DELETE FROM literature_terms WHERE literature_id = ?", (literature_id,))

    _upsert_sections(connection, literature_id, record)
    _delete_unreferenced_stale_sections(connection, literature_id, record)
    connection.executemany(
        """
        INSERT INTO literature_terms (literature_id, term_type, term)
        VALUES (?, ?, ?)
        """,
        [(literature_id, term.term_type, term.term) for term in record.terms],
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


def _upsert_sections(
    connection: sqlite3.Connection,
    literature_id: int,
    record: LiteratureRecord,
) -> None:
    """Update sections in place so extraction provenance keeps stable IDs."""
    connection.executemany(
        """
        INSERT INTO literature_sections (
            literature_id, section_type, section_order, section_title, section_text
        )
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(literature_id, section_order) DO UPDATE SET
            section_type = excluded.section_type,
            section_title = excluded.section_title,
            section_text = excluded.section_text
        """,
        [
            (literature_id, section.section_type, section.order, section.title, section.text)
            for section in record.sections
        ],
    )


def _delete_unreferenced_stale_sections(
    connection: sqlite3.Connection,
    literature_id: int,
    record: LiteratureRecord,
) -> None:
    """Remove obsolete sections only when no downstream provenance uses them."""
    incoming_orders = [section.order for section in record.sections]
    clauses = ["literature_id = ?"]
    values: list[int] = [literature_id]
    if incoming_orders:
        placeholders = ", ".join("?" for _ in incoming_orders)
        clauses.append(f"section_order NOT IN ({placeholders})")
        values.extend(incoming_orders)

    for table_name in ("extracted_entities", "relation_evidence"):
        if _table_exists(connection, table_name):
            clauses.append(
                f"NOT EXISTS (SELECT 1 FROM {table_name} "
                f"WHERE {table_name}.section_id = literature_sections.id)"
            )
    connection.execute(
        f"DELETE FROM literature_sections WHERE {' AND '.join(clauses)}",
        values,
    )


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (table_name,),
    ).fetchone()
    return row is not None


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

from __future__ import annotations

import sqlite3

from exposure_outcome.database import initialize_extraction_schema
from lit_mining.models import LiteratureAuthor, LiteratureRecord, LiteratureSection
from storage.literature import initialize_literature_schema, upsert_literature_record


def _record(pmid: str, author: LiteratureAuthor) -> LiteratureRecord:
    return LiteratureRecord(
        pmid=pmid,
        pmcid=None,
        doi=None,
        title=f"Article {pmid}",
        available_text_level="abstract",
        source_database="pubmed",
        sections=[
            LiteratureSection(
                title="Abstract",
                text=f"Abstract text {pmid}",
                order=1,
                section_type="abstract",
            )
        ],
        authors=[author],
    )


def test_authors_without_orcid_are_not_deduplicated_by_name():
    connection = sqlite3.connect(":memory:")
    initialize_literature_schema(connection)
    author = LiteratureAuthor(
        orcid=None,
        last_name="Zhang",
        fore_name="San",
        initials="S",
        normalized_name="zhang san",
        order=1,
    )

    upsert_literature_record(connection, _record("1", author))
    upsert_literature_record(connection, _record("2", author))

    author_count = connection.execute("SELECT COUNT(*) FROM authors").fetchone()[0]
    assert author_count == 2


def test_authors_with_same_orcid_are_deduplicated():
    connection = sqlite3.connect(":memory:")
    initialize_literature_schema(connection)

    upsert_literature_record(
        connection,
        _record(
            "1",
            LiteratureAuthor(
                orcid="0000-0001-2345-6789",
                last_name="Zhang",
                fore_name="San",
                initials="S",
                normalized_name="zhang san",
                order=1,
            ),
        ),
    )
    upsert_literature_record(
        connection,
        _record(
            "2",
            LiteratureAuthor(
                orcid="0000-0001-2345-6789",
                last_name="Zhang",
                fore_name="San",
                initials="S",
                normalized_name="zhang san",
                order=1,
            ),
        ),
    )

    author_count = connection.execute("SELECT COUNT(*) FROM authors").fetchone()[0]
    authorship_count = connection.execute("SELECT COUNT(*) FROM literature_authorships").fetchone()[0]
    assert author_count == 1
    assert authorship_count == 2


def test_literature_abstract_is_stored_as_section_not_record_column():
    connection = sqlite3.connect(":memory:")
    initialize_literature_schema(connection)
    author = LiteratureAuthor(
        orcid=None,
        last_name="Zhang",
        fore_name="San",
        initials="S",
        normalized_name="zhang san",
        order=1,
    )

    upsert_literature_record(connection, _record("1", author))

    record_columns = [row[1] for row in connection.execute("PRAGMA table_info(literature_records)")]
    section_row = connection.execute(
        "SELECT section_type, section_order, section_title, section_text FROM literature_sections"
    ).fetchone()
    assert "abstract" not in record_columns
    assert section_row == ("abstract", 1, "Abstract", "Abstract text 1")


def test_literature_upsert_preserves_section_id_used_by_extraction_provenance():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    author = LiteratureAuthor(
        orcid=None,
        last_name="Zhang",
        fore_name="San",
        initials="S",
        normalized_name="zhang san",
        order=1,
    )
    literature_id = upsert_literature_record(connection, _record("1", author))
    section_id = connection.execute(
        "SELECT id FROM literature_sections WHERE literature_id = ?",
        (literature_id,),
    ).fetchone()[0]
    config_id = connection.execute(
        """
        INSERT INTO extraction_configs (method_type, config_json, created_at)
        VALUES ('test', '{}', '2026-01-01T00:00:00Z')
        """
    ).lastrowid
    run_id = connection.execute(
        """
        INSERT INTO extraction_runs (config_id, status, started_at)
        VALUES (?, 'completed', '2026-01-01T00:00:00Z')
        """,
        (config_id,),
    ).lastrowid
    entity_id = connection.execute(
        """
        INSERT INTO extracted_entities (
            extraction_run_id, section_id, entity_text,
            start_offset, end_offset, confidence
        ) VALUES (?, ?, 'urate', 0, 5, 1.0)
        """,
        (run_id, section_id),
    ).lastrowid
    updated = _record("1", author)
    updated.sections = [
        LiteratureSection(
            title="Abstract",
            text="Updated abstract text",
            order=1,
            section_type="abstract",
        )
    ]

    upsert_literature_record(connection, updated)

    section = connection.execute(
        "SELECT id, section_text FROM literature_sections WHERE literature_id = ?",
        (literature_id,),
    ).fetchone()
    assert section == (section_id, "Updated abstract text")
    assert connection.execute(
        "SELECT section_id FROM extracted_entities WHERE id = ?",
        (entity_id,),
    ).fetchone() == (section_id,)

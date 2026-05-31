from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lit_mining.database import initialize_literature_schema, upsert_literature_record
from lit_mining.models import LiteratureAuthor, LiteratureRecord


def _record(pmid: str, author: LiteratureAuthor) -> LiteratureRecord:
    return LiteratureRecord(
        pmid=pmid,
        pmcid=None,
        doi=None,
        title=f"Article {pmid}",
        abstract=None,
        available_text_level="abstract",
        source_database="pubmed",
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

"""Domain models used by the biomedical literature retrieval workflow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass(frozen=True)
class LiteratureSection:
    """A parsed text section from PubMed or PMC XML."""

    title: str | None
    text: str
    order: int
    section_type: str = "full_text"


@dataclass(frozen=True)
class LiteratureAuthor:
    """An ordered author entry parsed from PubMed metadata."""

    orcid: str | None
    last_name: str | None
    fore_name: str | None
    initials: str | None
    normalized_name: str | None
    order: int


@dataclass(frozen=True)
class LiteratureTerm:
    """A searchable article term such as a keyword or MeSH descriptor."""

    term_type: str
    term: str


@dataclass
class LiteratureRecord:
    """Article-level literature record with optional full-text children."""

    pmid: str | None
    pmcid: str | None
    doi: str | None
    title: str
    available_text_level: str
    source_database: str
    journal: str | None = None
    publication_year: int | None = None
    publication_date: str | None = None
    sections: list[LiteratureSection] = field(default_factory=list)
    authors: list[LiteratureAuthor] = field(default_factory=list)
    terms: list[LiteratureTerm] = field(default_factory=list)
    retrieved_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def full_text(self) -> str | None:
        """Return full text reconstructed from stored sections when available."""
        text = "\n\n".join(section.text for section in self.sections if section.text)
        return text or None

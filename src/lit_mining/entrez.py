"""NCBI E-utilities adapter and XML parsers for PubMed/PMC records."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin

import requests

from .models import (
    LiteratureAuthor,
    LiteratureRecord,
    LiteratureSection,
    LiteratureTerm,
)

_REQUEST_RATE_LOCK = threading.Lock()
_LAST_REQUEST_AT: dict[str, float] = {}


def search_pubmed_ids(query: str, literature_config: dict[str, Any]) -> list[str]:
    """Search PubMed with ESearch and return matching PMIDs."""
    params = _request_params(
        literature_config,
        {
            "db": literature_config["database"],
            "term": query,
            "retmode": "json",
            "retmax": literature_config["max_records"],
        },
    )

    text = _get_text(
        _endpoint(literature_config["base_url"], literature_config["search_endpoint"]),
        params,
        literature_config,
    )
    return json.loads(text)["esearchresult"]["idlist"]


def fetch_pubmed_xml(
    pmids: list[str], literature_config: dict[str, Any]
) -> ET.Element | None:
    """Fetch PubMed metadata XML for a batch of PMIDs."""
    if not pmids:
        return None

    params = _request_params(
        literature_config,
        {
            "db": literature_config["database"],
            "id": ",".join(pmids),
            "retmode": literature_config["retmode"],
        },
    )
    text = _get_text(
        _endpoint(literature_config["base_url"], literature_config["fetch_endpoint"]),
        params,
        literature_config,
    )
    return ET.fromstring(text)


def fetch_pmc_xml(pmcid: str, literature_config: dict[str, Any]) -> ET.Element | None:
    """Fetch PMC full-text XML for a PMCID."""
    normalized_pmcid = pmcid.removeprefix("PMC")
    params = _request_params(
        literature_config,
        {
            "db": "pmc",
            "id": normalized_pmcid,
            "retmode": "xml",
        },
    )
    text = _get_text(
        _endpoint(literature_config["base_url"], literature_config["fetch_endpoint"]),
        params,
        literature_config,
    )
    return ET.fromstring(text)


def parse_pubmed_records(root: ET.Element) -> list[LiteratureRecord]:
    """Convert PubMed XML articles into standardized literature records."""
    records: list[LiteratureRecord] = []

    for article in root.findall(".//PubmedArticle"):
        pmid = _clean_text(article.findtext(".//PMID"))
        pmcid = _article_id(article, "pmc")
        doi = _article_id(article, "doi")
        title = _element_text(article.find(".//ArticleTitle")) or "Untitled"
        abstract_parts = [
            _element_text(part) for part in article.findall(".//Abstract/AbstractText")
        ]
        abstract = "\n".join(part for part in abstract_parts if part) or None
        publication_year, publication_date = _publication_date(article)
        sections = []
        if abstract:
            sections.append(
                LiteratureSection(
                    title="Abstract",
                    text=abstract,
                    order=1,
                    section_type="abstract",
                )
            )

        records.append(
            LiteratureRecord(
                pmid=pmid,
                pmcid=pmcid,
                doi=doi.lower() if doi else None,
                title=title,
                available_text_level="abstract",
                source_database="pubmed",
                journal=_clean_text(article.findtext(".//Journal/Title")),
                publication_year=publication_year,
                publication_date=publication_date,
                sections=sections,
                authors=_parse_pubmed_authors(article),
                terms=_parse_pubmed_terms(article),
            )
        )

    return records


def enrich_with_pmc_full_text(
    record: LiteratureRecord,
    literature_config: dict[str, Any],
) -> LiteratureRecord:
    """Attach parsed PMC sections to a PubMed record when full text is available."""
    if not record.pmcid:
        return record

    try:
        pmc_root = fetch_pmc_xml(record.pmcid, literature_config)
    except requests.RequestException as error:
        print(f"Failed to fetch PMC XML for {record.pmcid}: {error}")
        return record
    except ET.ParseError as error:
        print(f"Failed to parse PMC XML for {record.pmcid}: {error}")
        return record

    if pmc_root is None:
        return record

    sections = _parse_pmc_sections(pmc_root)
    if not sections:
        return record

    abstract_sections = [
        section for section in record.sections if section.section_type == "abstract"
    ]
    offset = len(abstract_sections)
    record.sections = abstract_sections + [
        LiteratureSection(
            title=section.title,
            text=section.text,
            order=offset + index,
            section_type=section.section_type,
        )
        for index, section in enumerate(sections, start=1)
    ]
    record.available_text_level = "full_text"
    record.source_database = "pubmed_pmc"
    return record


def _endpoint(base_url: str, endpoint: str) -> str:
    """Build an E-utilities endpoint URL from base URL and endpoint name."""
    return urljoin(base_url.rstrip("/") + "/", endpoint)


def _clean_text(value: str | None) -> str | None:
    """Normalize whitespace and convert empty strings to None."""
    if value is None:
        return None
    cleaned = re.sub(r"\s+", " ", value).strip()
    return cleaned or None


def _element_text(element: ET.Element | None) -> str | None:
    """Return normalized text from an XML element including descendants."""
    if element is None:
        return None
    return _clean_text(" ".join(element.itertext()))


def _local_name(element: ET.Element) -> str:
    """Return an XML tag name without its namespace."""
    return element.tag.rsplit("}", 1)[-1]


def _children_named(element: ET.Element, name: str) -> list[ET.Element]:
    """Return direct children whose local tag name matches name."""
    return [child for child in list(element) if _local_name(child) == name]


def _first_child_named(element: ET.Element, name: str) -> ET.Element | None:
    """Return the first direct child with a matching local tag name."""
    matches = _children_named(element, name)
    return matches[0] if matches else None


def _request_params(
    literature_config: dict[str, Any], params: dict[str, Any]
) -> dict[str, Any]:
    """Attach optional NCBI email and API key settings to request parameters."""
    email = literature_config.get("email")
    if email and email != "your.email@example.com":
        params["email"] = email

    api_key = literature_config.get("ncbi_api_key")
    if api_key and api_key != "replace-me":
        params["api_key"] = api_key

    return params


def _get_text(
    endpoint: str, params: dict[str, Any], literature_config: dict[str, Any]
) -> str:
    """Return an E-utilities response body, using optional cache and retry settings."""
    cache_path = _cache_path(endpoint, params, literature_config)
    if cache_path is not None and cache_path.exists():
        cached_text = cache_path.read_text(encoding="utf-8")
        try:
            _validate_response_text(cached_text, params)
        except requests.RequestException:
            cache_path.unlink()
        else:
            return cached_text

    text = _request_text(endpoint, params, literature_config)
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(text, encoding="utf-8")
    return text


def _request_text(
    endpoint: str, params: dict[str, Any], literature_config: dict[str, Any]
) -> str:
    """Execute an HTTP GET request with configured retry attempts."""
    timeout_seconds = literature_config["timeout_seconds"]
    retries = max(0, int(literature_config["retries"]))
    last_error: requests.RequestException | None = None

    for attempt in range(retries + 1):
        response = None
        try:
            _respect_request_interval(endpoint, literature_config)
            response = requests.get(endpoint, params=params, timeout=timeout_seconds)
            response.raise_for_status()
            _validate_response_text(response.text, params)
            return response.text
        except requests.RequestException as error:
            last_error = error
            if attempt == retries:
                break
            time.sleep(_retry_delay(response, attempt, literature_config))

    raise last_error or requests.RequestException("NCBI request failed")


def _respect_request_interval(
    endpoint: str,
    literature_config: dict[str, Any],
) -> None:
    interval = max(
        0.0,
        float(literature_config.get("min_request_interval_seconds", 0.0)),
    )
    if interval <= 0:
        return
    provider_key = endpoint.split("/entrez/", 1)[0]
    with _REQUEST_RATE_LOCK:
        now = time.monotonic()
        previous = _LAST_REQUEST_AT.get(provider_key)
        if previous is not None:
            remaining = interval - (now - previous)
            if remaining > 0:
                time.sleep(remaining)
        _LAST_REQUEST_AT[provider_key] = time.monotonic()


def _retry_delay(
    response: Any,
    attempt: int,
    literature_config: dict[str, Any],
) -> float:
    headers = getattr(response, "headers", None)
    retry_after = headers.get("Retry-After") if isinstance(headers, dict) else None
    if retry_after is not None:
        try:
            return min(max(0.0, float(retry_after)), 60.0)
        except (TypeError, ValueError):
            pass
    base = max(0.0, float(literature_config.get("retry_backoff_seconds", 1.0)))
    maximum = max(0.0, float(literature_config.get("max_retry_delay_seconds", 8.0)))
    return min(base * (2**attempt), maximum)


def _validate_response_text(text: str, params: dict[str, Any]) -> None:
    """Reject HTTP-200 E-utilities error bodies before caching or parsing."""
    if str(params.get("retmode", "")).lower() != "xml":
        return
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise requests.RequestException(
            f"NCBI returned invalid XML: {error}"
        ) from error

    error_node = root.find(".//ERROR")
    if error_node is not None:
        message = _clean_text(" ".join(error_node.itertext())) or "unknown error"
        raise requests.RequestException(f"NCBI returned an XML error: {message}")


def _cache_path(
    endpoint: str, params: dict[str, Any], literature_config: dict[str, Any]
) -> Path | None:
    """Build a stable cache file path for a request when caching is enabled."""
    if not literature_config["cache_api_responses"]:
        return None

    cache_dir = Path(literature_config["cache_dir"])
    project_root = literature_config.get("project_root")
    if project_root and not cache_dir.is_absolute():
        cache_dir = Path(project_root) / cache_dir

    request_key = f"{endpoint}?{urlencode(sorted(params.items()), doseq=True)}"
    digest = hashlib.sha256(request_key.encode("utf-8")).hexdigest()
    return cache_dir / "literature" / f"{digest}.txt"


def _article_id(article: ET.Element, id_type: str) -> str | None:
    """Find a PubMed ArticleId value by IdType."""
    for article_id in article.findall(".//ArticleId"):
        if article_id.attrib.get("IdType") == id_type:
            return _clean_text(article_id.text)
    return None


def _publication_date(article: ET.Element) -> tuple[int | None, str | None]:
    """Extract publication year and best-effort date text from PubMed metadata."""
    pub_date = article.find(".//JournalIssue/PubDate")
    if pub_date is None:
        pub_date = article.find(".//PubDate")
    if pub_date is None:
        return None, None

    year_text = pub_date.findtext("Year")
    if not year_text:
        medline_date = pub_date.findtext("MedlineDate")
        year_text = medline_date[:4] if medline_date else None

    publication_year = int(year_text) if year_text and year_text.isdigit() else None
    month = pub_date.findtext("Month")
    day = pub_date.findtext("Day")
    publication_date = "-".join(part for part in [year_text, month, day] if part)
    return publication_year, publication_date or None


def _parse_pubmed_authors(article: ET.Element) -> list[LiteratureAuthor]:
    """Parse ordered PubMed authors from an article."""
    authors: list[LiteratureAuthor] = []
    for index, author in enumerate(article.findall(".//AuthorList/Author"), start=1):
        last_name = _clean_text(author.findtext("LastName"))
        fore_name = _clean_text(author.findtext("ForeName"))
        initials = _clean_text(author.findtext("Initials"))
        authors.append(
            LiteratureAuthor(
                orcid=_parse_orcid(author),
                last_name=last_name,
                fore_name=fore_name,
                initials=initials,
                normalized_name=_normalize_author_name(last_name, fore_name, initials),
                order=index,
            )
        )
    return authors


def _parse_orcid(author: ET.Element) -> str | None:
    """Extract an ORCID identifier from a PubMed author entry."""
    for identifier in author.findall(".//Identifier"):
        if identifier.attrib.get("Source", "").upper() == "ORCID":
            value = _clean_text(identifier.text)
            if value:
                return value.removeprefix("https://orcid.org/").removeprefix(
                    "http://orcid.org/"
                )
    return None


def _normalize_author_name(
    last_name: str | None,
    fore_name: str | None,
    initials: str | None,
) -> str | None:
    """Build a lower-cased fallback key for author deduplication."""
    parts = [last_name, fore_name or initials]
    normalized = " ".join(part.lower() for part in parts if part)
    return _clean_text(normalized)


def _parse_pubmed_terms(article: ET.Element) -> list[LiteratureTerm]:
    """Parse keyword, MeSH, and publication-type terms from PubMed metadata."""
    terms: list[LiteratureTerm] = []
    for keyword in article.findall(".//KeywordList/Keyword"):
        text = _element_text(keyword)
        if text:
            terms.append(LiteratureTerm(term_type="keyword", term=text))

    for descriptor in article.findall(".//MeshHeading/DescriptorName"):
        text = _element_text(descriptor)
        if text:
            terms.append(LiteratureTerm(term_type="mesh", term=text))

    for publication_type in article.findall(".//PublicationTypeList/PublicationType"):
        text = _element_text(publication_type)
        if text:
            terms.append(LiteratureTerm(term_type="publication_type", term=text))

    return terms


def _parse_pmc_sections(root: ET.Element) -> list[LiteratureSection]:
    """Parse body sections from PMC full-text XML."""
    body = next(
        (element for element in root.iter() if _local_name(element) == "body"), None
    )
    if body is None:
        return []

    sections: list[LiteratureSection] = []
    for section in [
        element for element in body.iter() if _local_name(element) == "sec"
    ]:
        title = _element_text(_first_child_named(section, "title"))
        paragraph_texts = [
            _element_text(child) for child in _children_named(section, "p")
        ]
        text = "\n".join(part for part in paragraph_texts if part)
        if text:
            sections.append(
                LiteratureSection(
                    title=title,
                    text=text,
                    order=len(sections) + 1,
                    section_type="full_text",
                )
            )

    return sections

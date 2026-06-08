"""OpenGWAS metadata search and cache helpers for MR analysis."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Protocol

import requests

from .models import GWASDataset


def opengwas_cache_dir(
    config: dict[str, Any], project_root: Path | None = None
) -> Path:
    """Resolve and create the configured OpenGWAS cache directory."""
    gwas_config = config.get("gwas", {})
    cache_dir = Path(gwas_config.get("cache_dir", ".cache/mr-pipeline/opengwas"))
    if not cache_dir.is_absolute() and project_root is not None:
        cache_dir = project_root / cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


class OpenGWASCache:
    """Small JSON cache keyed by endpoint and request parameters."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any],
        project_root: Path | None = None,
    ) -> "OpenGWASCache":
        """Build an OpenGWAS cache from pipeline configuration."""
        return cls(opengwas_cache_dir(config, project_root))

    def response_path(self, endpoint: str, params: dict[str, Any]) -> Path:
        """Return the stable JSON file path for one request signature."""
        cache_key = json.dumps(
            {"endpoint": endpoint, "params": params},
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()
        safe_endpoint = endpoint.strip("/").replace("/", "_") or "root"
        return self.cache_dir / f"{safe_endpoint}-{digest}.json"

    def read_json(self, endpoint: str, params: dict[str, Any]) -> Any | None:
        """Read a cached JSON response, if present."""
        path = self.response_path(endpoint, params)
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as file:
            return json.load(file)

    def write_json(self, endpoint: str, params: dict[str, Any], payload: Any) -> Path:
        """Write one JSON response into the cache and return its path."""
        path = self.response_path(endpoint, params)
        with path.open("w", encoding="utf-8") as file:
            json.dump(payload, file, sort_keys=True)
        return path


class HTTPSession(Protocol):
    """Minimal requests-compatible session used by the OpenGWAS client."""

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: int | float | None = None,
    ) -> Any:
        """Send a GET request."""


class OpenGWASError(RuntimeError):
    """Raised when OpenGWAS metadata cannot be fetched or parsed."""


class OpenGWASClient:
    """Client for searching OpenGWAS dataset metadata.

    OpenGWAS does not expose a dedicated fuzzy trait-search endpoint in the
    public API. This client fetches `/gwasinfo`, caches the metadata response,
    and performs a lightweight local search over trait names.
    """

    def __init__(
        self,
        *,
        base_url: str = "https://api.opengwas.io/api",
        jwt: str | None = None,
        timeout_seconds: int = 60,
        cache: OpenGWASCache | None = None,
        session: HTTPSession | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.jwt = _clean_optional_string(jwt) or _clean_optional_string(
            os.environ.get("OPENGWAS_JWT")
        )
        self.timeout_seconds = timeout_seconds
        self.cache = cache
        self.session = session or requests.Session()

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any],
        project_root: Path | None = None,
        *,
        session: HTTPSession | None = None,
    ) -> "OpenGWASClient":
        """Build an OpenGWAS client from pipeline configuration."""
        gwas_config = config.get("gwas", {})
        return cls(
            base_url=str(gwas_config.get("base_url", "https://api.opengwas.io/api")),
            jwt=_clean_optional_string(gwas_config.get("opengwas_jwt")),
            timeout_seconds=int(gwas_config.get("timeout_seconds", 60)),
            cache=OpenGWASCache.from_config(config, project_root),
            session=session,
        )

    def search_traits(
        self,
        query: str,
        *,
        max_results: int = 20,
        population: str | None = None,
        use_cache: bool = True,
    ) -> list[GWASDataset]:
        """Search cached OpenGWAS metadata for datasets matching a trait query."""
        query_text = query.strip()
        if not query_text:
            return []

        datasets = [
            gwas_dataset_from_metadata(row)
            for row in self.gwasinfo(use_cache=use_cache)
        ]
        ranked = [
            (_trait_match_score(query_text, dataset, population), dataset)
            for dataset in datasets
        ]
        matches = [(score, dataset) for score, dataset in ranked if score > 0]
        matches.sort(
            key=lambda item: (
                item[0],
                item[1].sample_size or 0,
                item[1].trait_name.lower(),
            ),
            reverse=True,
        )
        return [dataset for _, dataset in matches[:max_results]]

    def gwasinfo(self, *, use_cache: bool = True) -> list[dict[str, Any]]:
        """Fetch all accessible GWAS metadata rows from OpenGWAS."""
        endpoint = "gwasinfo"
        params = {"scope": "all"}

        if use_cache and self.cache is not None:
            cached = self.cache.read_json(endpoint, params)
            if cached is not None:
                return normalize_gwasinfo_payload(cached)

        payload = self._get_json(endpoint)
        if self.cache is not None:
            self.cache.write_json(endpoint, params, payload)
        return normalize_gwasinfo_payload(payload)

    def _get_json(self, endpoint: str) -> Any:
        url = f"{self.base_url}/{endpoint.strip('/')}"
        headers = {}
        if self.jwt:
            headers["Authorization"] = f"Bearer {self.jwt}"

        response = self.session.get(
            url,
            headers=headers or None,
            timeout=self.timeout_seconds,
        )
        status_code = getattr(response, "status_code", None)
        if status_code == 401:
            raise OpenGWASError(
                "OpenGWAS returned 401 Unauthorized. Set gwas.opengwas_jwt "
                "in config/local.yml or export OPENGWAS_JWT."
            )
        if hasattr(response, "raise_for_status"):
            try:
                response.raise_for_status()
            except requests.HTTPError as error:
                raise OpenGWASError(f"OpenGWAS request failed: {error}") from error
        return response.json()


def normalize_gwasinfo_payload(payload: Any) -> list[dict[str, Any]]:
    """Normalize `/gwasinfo` payload variants into a list of metadata mappings."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]

    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            return [row for row in payload["data"] if isinstance(row, dict)]
        rows = []
        for key, value in payload.items():
            if isinstance(value, dict):
                row = dict(value)
                row.setdefault("id", key)
                rows.append(row)
        return rows

    raise OpenGWASError("OpenGWAS `/gwasinfo` response must be a list or mapping.")


def gwas_dataset_from_metadata(row: dict[str, Any]) -> GWASDataset:
    """Convert an OpenGWAS metadata row into a project GWASDataset."""
    provider_dataset_id = _first_present(row, "id", "gwas_id", "study_id")
    trait_name = _first_present(row, "trait", "trait_name", "phenotype")
    if provider_dataset_id is None or trait_name is None:
        raise OpenGWASError(f"OpenGWAS metadata row lacks id or trait: {row}")

    return GWASDataset(
        provider="opengwas",
        provider_dataset_id=str(provider_dataset_id),
        trait_name=str(trait_name),
        population=_clean_optional_string(row.get("population")),
        sample_size=_optional_int(_first_present(row, "sample_size", "n", "total_n")),
        case_count=_optional_int(_first_present(row, "ncase", "case_count")),
        control_count=_optional_int(_first_present(row, "ncontrol", "control_count")),
        genome_build=_clean_optional_string(
            _first_present(row, "build", "genome_build")
        ),
        metadata=dict(row),
    )


def _trait_match_score(
    query: str,
    dataset: GWASDataset,
    population: str | None,
) -> float:
    query_normalized = _normalize_text(query)
    trait_normalized = _normalize_text(dataset.trait_name)
    if not query_normalized or not trait_normalized:
        return 0.0

    score = 0.0
    if query_normalized == trait_normalized:
        score = 100.0
    elif query_normalized in trait_normalized or trait_normalized in query_normalized:
        score = 80.0
    else:
        query_tokens = set(query_normalized.split())
        trait_tokens = set(trait_normalized.split())
        overlap = len(query_tokens & trait_tokens)
        if overlap:
            score = 40.0 * overlap / len(query_tokens)

    if score and population and _population_matches(population, dataset.population):
        score += 5.0
    return score


def _population_matches(expected: str, observed: str | None) -> bool:
    if not observed:
        return False
    expected_normalized = _normalize_text(expected)
    observed_normalized = _normalize_text(observed)
    aliases = {
        "eur": "european",
        "eas": "east asian",
        "afr": "african",
        "amr": "american",
        "sas": "south asian",
    }
    expected_normalized = aliases.get(expected_normalized, expected_normalized)
    return expected_normalized in observed_normalized


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value.lower())).strip()


def _first_present(row: dict[str, Any], *keys: str) -> Any | None:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _optional_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _clean_optional_string(value: Any) -> str | None:
    if not value or value == "replace-me":
        return None
    return str(value)

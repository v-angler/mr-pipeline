"""OpenGWAS metadata search and cache helpers for MR analysis."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol

import requests

from .models import GWASDataset, GWASSNPAssociation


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

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        timeout: int | float | None = None,
    ) -> Any:
        """Send a POST request."""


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
        retries: int = 3,
        retry_backoff_seconds: float = 1.0,
        min_request_interval_seconds: float = 0.0,
        association_batch_size: int = 64,
        cache: OpenGWASCache | None = None,
        session: HTTPSession | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.jwt = _clean_optional_string(jwt) or _clean_optional_string(
            os.environ.get("OPENGWAS_JWT")
        )
        self.timeout_seconds = timeout_seconds
        self.retries = max(0, int(retries))
        self.retry_backoff_seconds = max(0.0, float(retry_backoff_seconds))
        self.min_request_interval_seconds = max(
            0.0,
            float(min_request_interval_seconds),
        )
        self.association_batch_size = max(1, association_batch_size)
        self.cache = cache
        self.session = session or requests.Session()
        self.last_allowance_headers: dict[str, str] = {}
        self._allowance_retry_after_until: datetime | None = None
        self._request_lock = threading.Lock()
        self._last_request_monotonic: float | None = None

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
        cache = None
        if bool(gwas_config.get("cache_api_responses", True)):
            cache = OpenGWASCache.from_config(config, project_root)
        return cls(
            base_url=str(gwas_config.get("base_url", "https://api.opengwas.io/api")),
            jwt=_clean_optional_string(gwas_config.get("opengwas_jwt")),
            timeout_seconds=int(gwas_config.get("timeout_seconds", 60)),
            retries=int(gwas_config.get("retries", 3)),
            retry_backoff_seconds=float(gwas_config.get("retry_backoff_seconds", 1.0)),
            min_request_interval_seconds=float(
                gwas_config.get("min_request_interval_seconds", 0.0)
            ),
            association_batch_size=int(gwas_config.get("association_batch_size", 64)),
            cache=cache,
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

    def fetch_top_hits(
        self,
        dataset_id: str,
        *,
        p_value_threshold: float = 5e-8,
        preclumped: bool = True,
        clump: bool = True,
        r2: float = 0.001,
        kb: int = 5000,
        population: str = "EUR",
        use_cache: bool = True,
    ) -> list[GWASSNPAssociation]:
        """Fetch genome-wide significant top hits for one GWAS dataset."""
        params = {
            "id": [dataset_id],
            "pval": p_value_threshold,
            "preclumped": int(preclumped),
            "clump": int(clump),
            "r2": r2,
            "kb": kb,
            "pop": population,
        }
        rows = self._post_json_with_cache("tophits", params, use_cache=use_cache)
        return [
            gwas_snp_association_from_metadata(row, default_dataset_id=dataset_id)
            for row in normalize_opengwas_record_payload(rows)
        ]

    def fetch_associations(
        self,
        variants: list[str],
        dataset_id: str,
        *,
        proxies: bool = False,
        population: str = "EUR",
        r2: float = 0.8,
        align_alleles: bool = True,
        palindromes: bool = True,
        maf_threshold: float = 0.3,
        use_cache: bool = True,
    ) -> list[GWASSNPAssociation]:
        """Fetch SNP associations for one outcome GWAS dataset."""
        unique_variants = _unique_non_empty_strings(variants)
        if not unique_variants:
            return []

        associations = []
        for variant_batch in _batched(
            unique_variants,
            batch_size=self.association_batch_size,
        ):
            params = {
                "variant": variant_batch,
                "id": [dataset_id],
                "proxies": int(proxies),
                "population": population,
                "r2": r2,
                "align_alleles": int(align_alleles),
                "palindromes": int(palindromes),
                "maf_threshold": maf_threshold,
            }
            rows = self._post_json_with_cache(
                "associations",
                params,
                use_cache=use_cache,
            )
            associations.extend(
                gwas_snp_association_from_metadata(
                    row,
                    default_dataset_id=dataset_id,
                )
                for row in normalize_opengwas_record_payload(rows)
            )
        return associations

    def clump_variants(
        self,
        variants: list[str],
        p_values: list[float],
        *,
        p_value_threshold: float = 5e-8,
        r2: float = 0.001,
        kb: int = 5000,
        population: str = "EUR",
        use_cache: bool = True,
    ) -> list[str]:
        """Return rsids retained by the OpenGWAS LD clumping endpoint."""
        if not variants:
            return []
        params = {
            "rsid": variants,
            "pval": p_values,
            "pthresh": p_value_threshold,
            "r2": r2,
            "kb": kb,
            "pop": population,
        }
        payload = self._post_json_with_cache("ld/clump", params, use_cache=use_cache)
        return clumped_rsids_from_payload(payload)

    def _get_json(self, endpoint: str) -> Any:
        url = f"{self.base_url}/{endpoint.strip('/')}"
        return self._request_json(
            lambda: self.session.get(
                url,
                headers=self._headers(),
                timeout=self.timeout_seconds,
            )
        )

    def _post_json_with_cache(
        self,
        endpoint: str,
        params: dict[str, Any],
        *,
        use_cache: bool,
    ) -> Any:
        if use_cache and self.cache is not None:
            cached = self.cache.read_json(endpoint, params)
            if cached is not None:
                return cached

        payload = self._post_json(endpoint, params)
        if self.cache is not None:
            self.cache.write_json(endpoint, params, payload)
        return payload

    def _post_json(self, endpoint: str, params: dict[str, Any]) -> Any:
        url = f"{self.base_url}/{endpoint.strip('/')}"
        return self._request_json(
            lambda: self.session.post(
                url,
                headers=self._headers(),
                json=params,
                timeout=self.timeout_seconds,
            )
        )

    def _request_json(self, request: Any) -> Any:
        """Execute one provider request with throttling and transient retries."""
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            self._raise_if_allowance_wait_active()
            self._respect_request_interval()
            try:
                response = request()
                status_code = getattr(response, "status_code", None)
                if status_code == 429:
                    return self._response_json(response)
                if status_code is not None and 500 <= int(status_code) < 600:
                    raise OpenGWASError(
                        f"OpenGWAS returned transient HTTP {status_code}."
                    )
                return self._response_json(response)
            except (requests.RequestException, OpenGWASError) as error:
                last_error = error
                if attempt >= self.retries or not _is_transient_error(error):
                    raise
                time.sleep(self.retry_backoff_seconds * (2**attempt))
        raise OpenGWASError(f"OpenGWAS request failed: {last_error}")

    def _respect_request_interval(self) -> None:
        if self.min_request_interval_seconds <= 0:
            return
        with self._request_lock:
            now = time.monotonic()
            if self._last_request_monotonic is not None:
                elapsed = now - self._last_request_monotonic
                remaining = self.min_request_interval_seconds - elapsed
                if remaining > 0:
                    time.sleep(remaining)
            self._last_request_monotonic = time.monotonic()

    def _headers(self) -> dict[str, str] | None:
        if not self.jwt:
            return None
        return {"Authorization": f"Bearer {self.jwt}"}

    def _response_json(self, response: Any) -> Any:
        self._record_allowance_headers(response)
        status_code = getattr(response, "status_code", None)
        if status_code == 401:
            raise OpenGWASError(
                "OpenGWAS returned 401 Unauthorized. Set gwas.opengwas_jwt "
                "in config/local.yml or export OPENGWAS_JWT."
            )
        if status_code == 429:
            retry_after = self.last_allowance_headers.get("retry-after")
            self._allowance_retry_after_until = _retry_after_until(retry_after)
            detail = (
                f" Retry after {retry_after} seconds."
                if retry_after and retry_after.isdigit()
                else f" Retry after {retry_after}." if retry_after else ""
            )
            raise OpenGWASError(
                "OpenGWAS returned 429 Too Many Requests; allowance is exhausted."
                f"{detail} Wait for the allowance window to reset before retrying. "
                "Repeated 429 requests can temporarily block the account or IP."
            )
        if hasattr(response, "raise_for_status"):
            try:
                response.raise_for_status()
            except requests.HTTPError as error:
                raise OpenGWASError(f"OpenGWAS request failed: {error}") from error
        return response.json()

    def _record_allowance_headers(self, response: Any) -> None:
        headers = getattr(response, "headers", None) or {}
        allowance_headers = {
            str(key).lower(): str(value)
            for key, value in headers.items()
            if str(key).lower().startswith("x-allowance-")
            or str(key).lower() == "retry-after"
        }
        if allowance_headers:
            self.last_allowance_headers = allowance_headers

    def _raise_if_allowance_wait_active(self) -> None:
        if self._allowance_retry_after_until is None:
            return
        now = datetime.now(timezone.utc)
        if now >= self._allowance_retry_after_until:
            self._allowance_retry_after_until = None
            return
        seconds = int((self._allowance_retry_after_until - now).total_seconds())
        raise OpenGWASError(
            "OpenGWAS allowance is exhausted. "
            f"Retry after about {max(1, seconds)} seconds; "
            "the client is blocking another request to avoid repeated 429 errors."
        )


def _is_transient_error(error: Exception) -> bool:
    if isinstance(error, requests.RequestException):
        return True
    return isinstance(error, OpenGWASError) and "transient HTTP" in str(error)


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


def normalize_opengwas_record_payload(payload: Any) -> list[dict[str, Any]]:
    """Normalize list-like OpenGWAS result payloads into metadata mappings."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]

    if isinstance(payload, dict):
        for key in ("data", "results", "hits", "associations"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
        rows = []
        for key, value in payload.items():
            if isinstance(value, list):
                rows.extend(row for row in value if isinstance(row, dict))
            elif isinstance(value, dict):
                row = dict(value)
                row.setdefault("id", key)
                rows.append(row)
        return rows

    raise OpenGWASError("OpenGWAS record response must be a list or mapping.")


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


def gwas_snp_association_from_metadata(
    row: dict[str, Any],
    *,
    default_dataset_id: str | None = None,
) -> GWASSNPAssociation:
    """Convert one OpenGWAS association row into a GWASSNPAssociation."""
    provider_dataset_id = _first_present(row, "id", "gwas_id", "study_id")
    snp = _first_present(row, "rsid", "snp", "SNP", "variant")
    effect_allele = _first_present(row, "ea", "effect_allele", "EA")
    other_allele = _first_present(row, "nea", "other_allele", "OA", "oa")
    beta = _first_present(row, "beta", "b")
    standard_error = _first_present(row, "se", "standard_error")
    p_value = _first_present(row, "p", "pval", "p_value")

    required_values = [snp, effect_allele, other_allele, beta, standard_error, p_value]
    if any(value in (None, "") for value in required_values):
        raise OpenGWASError(f"OpenGWAS association row lacks required fields: {row}")

    return GWASSNPAssociation(
        provider_dataset_id=str(provider_dataset_id or default_dataset_id or ""),
        snp=str(snp),
        effect_allele=str(effect_allele).upper(),
        other_allele=str(other_allele).upper(),
        beta=float(beta),
        standard_error=float(standard_error),
        p_value=float(p_value),
        effect_allele_frequency=_optional_float(
            _first_present(row, "eaf", "effect_allele_frequency")
        ),
        chromosome=_clean_optional_string(_first_present(row, "chr", "chromosome")),
        position=_optional_int(_first_present(row, "position", "pos")),
        metadata=dict(row),
    )


def clumped_rsids_from_payload(payload: Any) -> list[str]:
    """Extract retained rsids from an OpenGWAS `/ld/clump` response."""
    records = normalize_opengwas_record_payload(payload)
    rsids = []
    for row in records:
        rsid = _first_present(row, "rsid", "snp", "SNP", "variant")
        if rsid and str(rsid) not in rsids:
            rsids.append(str(rsid))
    return rsids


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
    elif _safe_phrase_contains(query_normalized, trait_normalized):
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


def _safe_phrase_contains(left_text: str, right_text: str) -> bool:
    """Return true when either text contains the other as a token phrase."""
    left_tokens = left_text.split()
    right_tokens = right_text.split()
    if not left_tokens or not right_tokens:
        return False
    if len(left_tokens) == 1 and len(left_tokens[0]) < 4:
        return False
    if len(right_tokens) == 1 and len(right_tokens[0]) < 4:
        return False
    return _contains_token_sequence(
        left_tokens, right_tokens
    ) or _contains_token_sequence(
        right_tokens,
        left_tokens,
    )


def _contains_token_sequence(
    haystack_tokens: list[str],
    needle_tokens: list[str],
) -> bool:
    if len(needle_tokens) > len(haystack_tokens):
        return False
    last_start = len(haystack_tokens) - len(needle_tokens)
    for start in range(last_start + 1):
        if haystack_tokens[start : start + len(needle_tokens)] == needle_tokens:
            return True
    return False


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


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _unique_non_empty_strings(values: list[str]) -> list[str]:
    unique_values = []
    seen = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        unique_values.append(text)
    return unique_values


def _batched(values: list[str], *, batch_size: int) -> list[list[str]]:
    return [
        values[index : index + batch_size]
        for index in range(0, len(values), batch_size)
    ]


def _retry_after_until(value: str | None) -> datetime | None:
    if not value:
        return None
    if value.isdigit():
        return datetime.now(timezone.utc) + timedelta(seconds=max(0, int(value)))
    try:
        retry_after = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if retry_after.tzinfo is None:
        retry_after = retry_after.replace(tzinfo=timezone.utc)
    return retry_after.astimezone(timezone.utc)


def _clean_optional_string(value: Any) -> str | None:
    if not value or value == "replace-me":
        return None
    return str(value)

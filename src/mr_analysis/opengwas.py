"""OpenGWAS cache helpers for MR analysis.

This module only owns local cache paths and JSON response storage. Live OpenGWAS
search and download code can build on top of it without changing persistence.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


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

"""Configuration loading helpers for the MR pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


DEFAULT_CONFIG_PATH = Path("config/default.yml")
LOCAL_CONFIG_PATH = Path("config/local.yml")


def load_config(
    default_path: Path | str = DEFAULT_CONFIG_PATH,
    local_path: Path | str = LOCAL_CONFIG_PATH,
) -> dict[str, Any]:
    """Load default configuration and overlay local settings when present."""
    default_config = _read_yaml(Path(default_path))
    local_config_path = Path(local_path)

    if not local_config_path.exists():
        return default_config

    return _deep_merge(default_config, _read_yaml(local_config_path))


def _read_yaml(path: Path) -> dict[str, Any]:
    """Read a YAML mapping from disk and reject missing or non-mapping files."""
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    if not isinstance(data, dict):
        raise ValueError(f"Configuration file must contain a mapping: {path}")

    return data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge nested config dictionaries."""
    merged = dict(base)

    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value

    return merged

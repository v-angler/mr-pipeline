"""Configuration helpers for shared AI calls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AITaskConfig:
    """Task-specific AI behavior overrides."""

    thinking_enabled: bool
    reasoning_effort: str | None


@dataclass(frozen=True)
class AIConfig:
    """Runtime settings for an AI provider."""

    enabled: bool
    provider: str
    base_url: str | None
    model: str
    temperature: float
    timeout_seconds: int
    max_retries: int
    tasks: dict[str, AITaskConfig]
    api_key: str | None = None

    def task_config(self, task_type: str) -> AITaskConfig:
        """Return task-specific AI settings."""
        return self.tasks[task_type]


def load_ai_config(config: dict[str, Any]) -> AIConfig:
    """Build AIConfig from the merged pipeline configuration."""
    values = config.get("ai", {})
    return AIConfig(
        enabled=bool(values.get("enabled", False)),
        provider=str(values.get("provider", "deepseek")),
        base_url=_clean_optional_string(
            values.get("base_url", "https://api.deepseek.com")
        ),
        model=str(values.get("model", "deepseek-v4-flash")),
        temperature=float(values.get("temperature", 0)),
        timeout_seconds=int(values.get("timeout_seconds", 60)),
        max_retries=int(values.get("max_retries", 2)),
        tasks=_load_task_configs(values),
        api_key=_clean_api_key(values.get("api_key")),
    )


def _load_task_configs(values: dict[str, Any]) -> dict[str, AITaskConfig]:
    task_values = values.get("tasks", {})
    if not isinstance(task_values, dict):
        return {}

    task_configs = {}
    for task_type, task_config in task_values.items():
        if not isinstance(task_config, dict):
            continue
        task_configs[str(task_type)] = AITaskConfig(
            thinking_enabled=bool(task_config.get("thinking_enabled", False)),
            reasoning_effort=_clean_optional_string(
                task_config.get("reasoning_effort")
            ),
        )
    return task_configs


def _clean_api_key(value: Any) -> str | None:
    return _clean_optional_string(value)


def _clean_optional_string(value: Any) -> str | None:
    if not value or value == "replace-me":
        return None
    return str(value)

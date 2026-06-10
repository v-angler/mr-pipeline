"""Prompt template loading and request construction."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ai.models import AIMessage, AIRequest


@dataclass(frozen=True)
class PromptTemplate:
    """Stable prompt template for one AI task type."""

    task_type: str
    version: str
    system_prompt: str
    user_template: str


def load_prompt_templates(config: dict[str, Any]) -> dict[str, PromptTemplate]:
    """Load AI prompt templates from merged pipeline configuration."""
    ai_values = config.get("ai", {})
    task_values = ai_values.get("tasks", {})
    if not isinstance(task_values, dict):
        task_values = {}

    templates = {}
    for task_type, prompt_config in _load_external_prompts(ai_values).items():
        if isinstance(prompt_config, dict):
            templates[str(task_type)] = _prompt_template_from_config(
                str(task_type),
                prompt_config,
            )

    for task_type, task_config in task_values.items():
        if not isinstance(task_config, dict):
            continue
        prompt_config = task_config.get("prompt", {})
        if not isinstance(prompt_config, dict) or not prompt_config:
            continue
        templates[str(task_type)] = _prompt_template_from_config(
            str(task_type),
            prompt_config,
        )
    return templates


def build_ai_request(
    config: dict[str, Any],
    task_type: str,
    payload: dict[str, Any] | list[Any],
    *,
    metadata: dict[str, Any] | None = None,
) -> AIRequest:
    """Build an AIRequest with stable prompt prefixes and variable JSON payload."""
    templates = load_prompt_templates(config)
    if task_type not in templates:
        raise KeyError(f"No AI prompt template configured for task: {task_type}")

    template = templates[task_type]
    payload_json = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    return AIRequest(
        task_type=task_type,
        prompt_version=template.version,
        metadata=metadata or {},
        messages=[
            AIMessage(role="system", content=template.system_prompt),
            AIMessage(
                role="user",
                content=template.user_template.format(payload_json=payload_json),
            ),
        ],
    )


def _load_external_prompts(ai_values: dict[str, Any]) -> dict[str, Any]:
    prompts_path = ai_values.get("prompts_path")
    if not prompts_path:
        return {}

    path = _resolve_prompt_path(str(prompts_path))
    if not path.exists():
        raise FileNotFoundError(f"AI prompt configuration file not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    if not isinstance(data, dict):
        raise ValueError(f"AI prompt configuration must contain a mapping: {path}")

    prompt_values = data.get("prompts", data)
    if not isinstance(prompt_values, dict):
        raise ValueError(
            f"AI prompt configuration must contain prompt mappings: {path}"
        )

    return prompt_values


def _resolve_prompt_path(value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path

    cwd_path = Path.cwd() / path
    if cwd_path.exists():
        return cwd_path

    project_path = Path(__file__).resolve().parents[2] / path
    if project_path.exists():
        return project_path

    return cwd_path


def _prompt_template_from_config(
    task_type: str,
    prompt_config: dict[str, Any],
) -> PromptTemplate:
    return PromptTemplate(
        task_type=task_type,
        version=str(prompt_config.get("version", f"{task_type}_v1")),
        system_prompt=str(prompt_config.get("system", "")).strip(),
        user_template=str(
            prompt_config.get("user_template", "PAYLOAD_JSON:\n{payload_json}")
        ).strip(),
    )

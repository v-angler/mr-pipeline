"""Prompt template loading and request construction."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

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
    task_values = config.get("ai", {}).get("tasks", {})
    if not isinstance(task_values, dict):
        return {}

    templates = {}
    for task_type, task_config in task_values.items():
        if not isinstance(task_config, dict):
            continue
        prompt_config = task_config.get("prompt", {})
        if not isinstance(prompt_config, dict):
            continue
        templates[str(task_type)] = PromptTemplate(
            task_type=str(task_type),
            version=str(prompt_config.get("version", f"{task_type}_v1")),
            system_prompt=str(prompt_config.get("system", "")).strip(),
            user_template=str(
                prompt_config.get("user_template", "PAYLOAD_JSON:\n{payload_json}")
            ).strip(),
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

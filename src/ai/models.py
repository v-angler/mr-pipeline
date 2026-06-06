"""Data structures shared by AI-backed pipeline tasks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

AIRole = Literal["system", "user", "assistant"]


@dataclass(frozen=True)
class AIMessage:
    """One message sent to or returned by an AI provider."""

    role: AIRole
    content: str


@dataclass(frozen=True)
class AIRequest:
    """Structured AI request used by extraction, normalization, and MR modules."""

    task_type: str
    messages: list[AIMessage]
    response_schema: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    prompt_version: str | None = None


@dataclass(frozen=True)
class AIResponse:
    """Structured AI response independent of any provider SDK."""

    task_type: str
    content: str
    parsed_json: dict[str, Any] | list[Any] | None = None
    provider: str | None = None
    model: str | None = None
    status: str = "completed"
    error_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

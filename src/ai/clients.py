"""Provider-neutral AI client interface and factory."""

from __future__ import annotations

from typing import Protocol

from ai.config import AIConfig, load_ai_config
from ai.models import AIRequest, AIResponse


class AIClient(Protocol):
    """Minimal interface pipeline modules use for AI-backed tasks."""

    def generate(self, request: AIRequest) -> AIResponse:
        """Generate a response for a structured AI request."""


class DisabledAIClient:
    """Client returned when AI is disabled or not configured."""

    provider = "disabled"
    model = "disabled"

    def generate(self, request: AIRequest) -> AIResponse:
        return AIResponse(
            task_type=request.task_type,
            content="",
            provider=self.provider,
            model=self.model,
            status="disabled",
            error_message="AI calls are disabled in configuration.",
        )


class UnconfiguredAIClient:
    """Client returned when a provider is selected but not implemented yet."""

    def __init__(self, ai_config: AIConfig) -> None:
        self.provider = ai_config.provider
        self.model = ai_config.model

    def generate(self, request: AIRequest) -> AIResponse:
        return AIResponse(
            task_type=request.task_type,
            content="",
            provider=self.provider,
            model=self.model,
            status="unconfigured",
            error_message=(
                f"AI provider '{self.provider}' is configured but no provider "
                "client has been implemented yet."
            ),
        )


def create_ai_client(config: dict | AIConfig) -> AIClient:
    """Create the shared AI client from merged pipeline config or AIConfig."""
    ai_config = config if isinstance(config, AIConfig) else load_ai_config(config)
    if not ai_config.enabled:
        return DisabledAIClient()
    return UnconfiguredAIClient(ai_config)

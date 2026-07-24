"""Shared AI client interfaces for pipeline modules."""

from ai.clients import (
    DisabledAIClient,
    MissingAPIKeyAIClient,
    OpenAICompatibleAIClient,
    ProvenanceAIClient,
    create_ai_client,
)
from ai.config import AIConfig, AITaskConfig, load_ai_config
from ai.models import AIMessage, AIRequest, AIResponse
from ai.prompts import PromptTemplate, build_ai_request, load_prompt_templates

__all__ = [
    "AIConfig",
    "AIMessage",
    "AIRequest",
    "AIResponse",
    "AITaskConfig",
    "DisabledAIClient",
    "MissingAPIKeyAIClient",
    "OpenAICompatibleAIClient",
    "ProvenanceAIClient",
    "PromptTemplate",
    "build_ai_request",
    "create_ai_client",
    "load_ai_config",
    "load_prompt_templates",
]

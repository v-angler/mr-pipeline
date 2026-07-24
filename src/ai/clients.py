"""Provider-neutral AI client interface and factory."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

from ai.config import AIConfig, AITaskConfig, load_ai_config
from ai.models import AIRequest, AIResponse
from ai.database import record_ai_invocation
from storage.database import connect_database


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


class MissingAPIKeyAIClient:
    """Client returned when AI is enabled but no provider API key is configured."""

    def __init__(self, ai_config: AIConfig) -> None:
        self.provider = ai_config.provider
        self.model = ai_config.model

    def generate(self, request: AIRequest) -> AIResponse:
        env_var = f"{self.provider.upper().replace('-', '_')}_API_KEY"
        return AIResponse(
            task_type=request.task_type,
            content="",
            provider=self.provider,
            model=self.model,
            status="missing_api_key",
            error_message=(
                "AI calls are enabled, but no API key is configured. "
                f"Set ai.api_key in config/local.yml or export {env_var}."
            ),
        )


class OpenAICompatibleAIClient:
    """AI client for OpenAI-compatible chat completion providers."""

    def __init__(
        self,
        ai_config: AIConfig,
        *,
        sdk_client: Any | None = None,
    ) -> None:
        self._config = ai_config
        self._sdk_client = sdk_client
        self._sdk_client_lock = Lock()
        self.provider = ai_config.provider
        self.model = ai_config.model

    def generate(self, request: AIRequest) -> AIResponse:
        client = self._get_sdk_client()
        if isinstance(client, AIResponse):
            return AIResponse(
                task_type=request.task_type,
                content="",
                provider=client.provider,
                model=client.model,
                status=client.status,
                error_message=client.error_message,
            )

        try:
            completion = client.chat.completions.create(
                **self._completion_kwargs(request)
            )
        except Exception as error:  # pragma: no cover - provider SDK details vary
            return AIResponse(
                task_type=request.task_type,
                content="",
                provider=self.provider,
                model=self.model,
                status="error",
                error_message=str(error),
            )

        return self._response_from_completion(request, completion)


    def _get_sdk_client(self) -> Any | AIResponse:
        if self._sdk_client is not None:
            return self._sdk_client

        with self._sdk_client_lock:
            if self._sdk_client is not None:
                return self._sdk_client

            try:
                from openai import OpenAI
            except ImportError:
                return AIResponse(
                    task_type="",
                    content="",
                    provider=self.provider,
                    model=self.model,
                    status="missing_dependency",
                    error_message=(
                        f"AI provider '{self.provider}' requires the 'openai' "
                        "package. Update the conda environment before enabling "
                        "AI calls."
                    ),
                )

            self._sdk_client = OpenAI(
                api_key=self._config.api_key,
                base_url=self._config.base_url,
                timeout=self._config.timeout_seconds,
                max_retries=self._config.max_retries,
            )
        return self._sdk_client

    def _completion_kwargs(self, request: AIRequest) -> dict[str, Any]:
        task_config = self._task_config(request.task_type)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "stream": False,
            "response_format": {"type": "json_object"},
        }

        if task_config.thinking_enabled:
            kwargs["reasoning_effort"] = task_config.reasoning_effort or "high"
            kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        else:
            kwargs["temperature"] = self._config.temperature
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

        return kwargs

    def _task_config(self, task_type: str) -> AITaskConfig:
        task_config = self._config.tasks.get(task_type)
        if task_config is not None:
            return task_config
        return AITaskConfig(thinking_enabled=False, reasoning_effort=None)

    def _response_from_completion(
        self,
        request: AIRequest,
        completion: Any,
    ) -> AIResponse:
        choice = completion.choices[0]
        message = choice.message
        content = str(getattr(message, "content", "") or "")
        return AIResponse(
            task_type=request.task_type,
            content=content,
            parsed_json=_parse_json(content),
            provider=self.provider,
            model=str(getattr(completion, "model", None) or self.model),
            status="completed",
            metadata={
                "finish_reason": getattr(choice, "finish_reason", None),
                "prompt_version": request.prompt_version,
                "usage": _object_to_dict(getattr(completion, "usage", None)),
            },
        )


class ProvenanceAIClient:
    """Decorator that records AI inputs and outputs without provider secrets."""

    def __init__(
        self,
        delegate: AIClient,
        *,
        config: dict[str, Any],
        project_root: Path,
    ) -> None:
        self._delegate = delegate
        self._config = config
        self._project_root = project_root
        self.provider = getattr(delegate, "provider", None)
        self.model = getattr(delegate, "model", None)

    def generate(self, request: AIRequest) -> AIResponse:
        started = time.monotonic()
        response = self._delegate.generate(request)
        duration_ms = round((time.monotonic() - started) * 1000)
        try:
            connection = connect_database(self._config, self._project_root)
            try:
                record_ai_invocation(
                    connection,
                    request=request,
                    response=response,
                    duration_ms=duration_ms,
                )
            finally:
                connection.close()
        except (OSError, sqlite3.Error, ValueError):
            pass
        return response


def create_ai_client(config: dict | AIConfig) -> AIClient:
    """Create the shared AI client from merged pipeline config or AIConfig."""
    ai_config = config if isinstance(config, AIConfig) else load_ai_config(config)
    if not ai_config.enabled:
        client: AIClient = DisabledAIClient()
    elif not ai_config.api_key:
        client = MissingAPIKeyAIClient(ai_config)
    elif ai_config.provider in {"deepseek", "openai_compatible", "openai-compatible"}:
        client = OpenAICompatibleAIClient(ai_config)
    else:
        client = UnconfiguredAIClient(ai_config)
    if isinstance(config, dict) and config.get("_project_root") and config.get("paths"):
        return ProvenanceAIClient(
            client,
            config=config,
            project_root=Path(str(config["_project_root"])),
        )
    return client


def _parse_json(content: str) -> dict[str, Any] | list[Any] | None:
    if not content:
        return None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, (dict, list)):
        return parsed
    return None


def _object_to_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        return dumped if isinstance(dumped, dict) else None
    if hasattr(value, "dict"):
        dumped = value.dict()
        return dumped if isinstance(dumped, dict) else None
    if hasattr(value, "__dict__"):
        return dict(value.__dict__)
    return None

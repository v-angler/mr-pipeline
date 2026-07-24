from __future__ import annotations

import json
import sqlite3

from ai.clients import ProvenanceAIClient
from ai.models import AIMessage, AIRequest, AIResponse


class _FakeClient:
    provider = "fake"
    model = "fake-v1"

    def generate(self, request: AIRequest) -> AIResponse:
        return AIResponse(
            task_type=request.task_type,
            content='{"status":"ok"}',
            parsed_json={"status": "ok"},
            provider=self.provider,
            model=self.model,
            metadata={"usage": {"total_tokens": 12}},
        )


def test_provenance_client_records_sanitized_invocation(tmp_path):
    config = {
        "paths": {"database_url": "sqlite:///data/test.db"},
    }
    client = ProvenanceAIClient(
        _FakeClient(),
        config=config,
        project_root=tmp_path,
    )

    response = client.generate(
        AIRequest(
            task_type="test_task",
            messages=[AIMessage(role="user", content="payload")],
            prompt_version="test_v1",
            metadata={"api_key": "secret", "scope_type": "test", "scope_id": 4},
        )
    )

    assert response.status == "completed"
    connection = sqlite3.connect(tmp_path / "data/test.db")
    row = connection.execute("""
        SELECT task_type, provider, model, prompt_version, input_sha256,
               request_json, status, scope_type, scope_id
        FROM ai_invocations
        """).fetchone()
    assert row[:4] == ("test_task", "fake", "fake-v1", "test_v1")
    assert len(row[4]) == 64
    assert json.loads(row[5])["metadata"]["api_key"] == "[REDACTED]"
    assert row[6:] == ("completed", "test", "4")

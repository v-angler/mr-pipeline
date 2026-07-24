"""Release-only live AI smoke test."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ai import AIMessage, AIRequest, create_ai_client
from pipeline_config import load_config


@pytest.mark.live_ai
def test_configured_ai_provider_returns_json():
    if os.environ.get("MR_PIPELINE_RUN_LIVE_AI") != "1":
        pytest.skip("Set MR_PIPELINE_RUN_LIVE_AI=1 for the release smoke test.")
    root = Path(__file__).resolve().parents[2]
    config = load_config(
        default_path=root / "config/default.yml",
        local_path=root / "config/local.yml",
    )
    response = create_ai_client(config).generate(
        AIRequest(
            task_type="release_smoke_test",
            messages=[
                AIMessage(
                    role="user",
                    content='Return exactly this JSON object: {"status":"ok"}',
                )
            ],
            response_schema={"type": "object"},
            prompt_version="release_smoke_test_v1",
        )
    )
    assert response.status == "completed"
    assert response.parsed_json == {"status": "ok"}

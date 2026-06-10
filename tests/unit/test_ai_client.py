from pathlib import Path

import pytest
import yaml

from ai import (
    AIMessage,
    AIRequest,
    build_ai_request,
    create_ai_client,
    load_ai_config,
    load_prompt_templates,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "default.yml"


def test_load_ai_config_uses_defaults_when_missing():
    ai_config = load_ai_config({})

    assert ai_config.enabled is False
    assert ai_config.provider == "deepseek"
    assert ai_config.base_url == "https://api.deepseek.com"
    assert ai_config.model == "deepseek-v4-flash"
    assert ai_config.api_key is None


def test_load_ai_config_reads_default_task_thinking_settings():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    ai_config = load_ai_config(config)

    extraction_config = ai_config.task_config("exposure_outcome_extraction")
    query_generation_config = ai_config.task_config("gwas_query_generation")
    query_refinement_config = ai_config.task_config("gwas_query_refinement")
    trait_config = ai_config.task_config("gwas_trait_matching")

    assert extraction_config.thinking_enabled is False
    assert extraction_config.reasoning_effort is None
    assert query_generation_config.thinking_enabled is False
    assert query_generation_config.reasoning_effort is None
    assert query_refinement_config.thinking_enabled is True
    assert query_refinement_config.reasoning_effort == "high"
    assert trait_config.thinking_enabled is True
    assert trait_config.reasoning_effort == "high"


def test_create_ai_client_returns_disabled_client_by_default():
    client = create_ai_client({"ai": {"enabled": False}})
    request = AIRequest(
        task_type="exposure_outcome_extraction",
        messages=[AIMessage(role="user", content="test")],
    )

    response = client.generate(request)

    assert response.status == "disabled"
    assert response.provider == "disabled"
    assert response.task_type == "exposure_outcome_extraction"


def test_create_ai_client_returns_unconfigured_provider_when_enabled():
    client = create_ai_client(
        {
            "ai": {
                "enabled": True,
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-v4-flash",
                "api_key": "test-key",
            }
        }
    )
    request = AIRequest(
        task_type="gwas_trait_matching",
        messages=[AIMessage(role="user", content="test")],
    )

    response = client.generate(request)

    assert response.status == "unconfigured"
    assert response.provider == "deepseek"
    assert response.model == "deepseek-v4-flash"


def test_load_prompt_templates_combines_shared_prefix_and_task_prompt():
    templates = load_prompt_templates(
        {
            "ai": {
                "tasks": {
                    "gwas_trait_matching": {
                        "prompt": {
                            "version": "gwas_trait_matching_v1",
                            "system": "Task instructions.",
                            "user_template": "PAYLOAD_JSON:\n{payload_json}",
                        }
                    }
                },
            }
        }
    )

    template = templates["gwas_trait_matching"]

    assert template.version == "gwas_trait_matching_v1"
    assert template.system_prompt == "Task instructions."
    assert template.user_template == "PAYLOAD_JSON:\n{payload_json}"


def test_load_prompt_templates_reads_default_external_prompt_file():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    templates = load_prompt_templates(config)

    template = templates["gwas_trait_matching"]
    assert template.version == "gwas_trait_matching_v1"
    assert "select the best GWAS dataset candidate" in template.system_prompt
    assert template.user_template.endswith("{payload_json}")


def test_load_prompt_templates_can_read_external_file_without_task_settings(tmp_path):
    prompts_path = tmp_path / "ai_prompts.yml"
    prompts_path.write_text(
        """
prompts:
  gwas_trait_matching:
    version: gwas_trait_matching_test
    system: Test system prompt.
    user_template: "PAYLOAD_JSON:\\n{payload_json}"
""",
        encoding="utf-8",
    )

    templates = load_prompt_templates({"ai": {"prompts_path": str(prompts_path)}})

    assert templates["gwas_trait_matching"].version == "gwas_trait_matching_test"
    assert templates["gwas_trait_matching"].system_prompt == "Test system prompt."


def test_build_ai_request_places_variable_payload_after_stable_prefix():
    request = build_ai_request(
        {
            "ai": {
                "tasks": {
                    "entity_normalization_rerank": {
                        "prompt": {
                            "version": "entity_normalization_rerank_v1",
                            "system": "Task instructions.",
                            "user_template": (
                                "The variable input payload appears after "
                                "PAYLOAD_JSON.\nPAYLOAD_JSON:\n{payload_json}"
                            ),
                        }
                    }
                },
            }
        },
        "entity_normalization_rerank",
        {"entity_text": "uric acid transporters", "candidate_count": 2},
    )

    assert request.prompt_version == "entity_normalization_rerank_v1"
    assert request.messages[0].role == "system"
    assert request.messages[0].content == "Task instructions."
    assert request.messages[1].role == "user"
    assert request.messages[1].content.startswith(
        "The variable input payload appears after PAYLOAD_JSON."
    )
    assert '"candidate_count": 2' in request.messages[1].content
    assert '"entity_text": "uric acid transporters"' in request.messages[1].content


def test_build_ai_request_requires_configured_task_prompt():
    with pytest.raises(KeyError):
        build_ai_request({"ai": {"tasks": {}}}, "missing_task", {})

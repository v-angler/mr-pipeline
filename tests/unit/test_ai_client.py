from pathlib import Path
from types import SimpleNamespace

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
from ai.clients import MissingAPIKeyAIClient, OpenAICompatibleAIClient

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "default.yml"


def test_load_ai_config_uses_defaults_when_missing():
    ai_config = load_ai_config({})

    assert ai_config.enabled is False
    assert ai_config.provider == "deepseek"
    assert ai_config.base_url == "https://api.deepseek.com"
    assert ai_config.model == "deepseek-v4-flash"
    assert ai_config.api_key is None


def test_load_ai_config_reads_deepseek_api_key_from_environment(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")

    ai_config = load_ai_config({"ai": {"enabled": True, "provider": "deepseek"}})

    assert ai_config.api_key == "env-key"


def test_load_ai_config_reads_default_task_thinking_settings():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    ai_config = load_ai_config(config)

    assert ai_config.enabled is True

    extraction_config = ai_config.task_config("exposure_outcome_extraction")
    query_generation_config = ai_config.task_config("gwas_query_generation")
    query_refinement_config = ai_config.task_config("gwas_query_refinement")
    trait_config = ai_config.task_config("gwas_trait_matching")
    pair_config = ai_config.task_config("gwas_pair_selection")

    assert extraction_config.thinking_enabled is False
    assert extraction_config.reasoning_effort is None
    assert query_generation_config.thinking_enabled is False
    assert query_generation_config.reasoning_effort is None
    assert query_refinement_config.thinking_enabled is True
    assert query_refinement_config.reasoning_effort == "high"
    assert trait_config.thinking_enabled is True
    assert trait_config.reasoning_effort == "high"
    assert pair_config.thinking_enabled is True
    assert pair_config.reasoning_effort == "high"


def test_default_mr_dataset_pair_strategy_is_ai_best_match():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    assert config["mr"]["dataset_pair_strategy"] == "ai_best_match"


def test_default_mr_sensitivity_thresholds_are_configured():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    sensitivity_config = config["mr"]["sensitivity"]

    assert sensitivity_config["p_value_threshold"] == 0.05
    assert sensitivity_config["heterogeneity"]["q_p_value_threshold"] == 0.05
    assert sensitivity_config["heterogeneity"]["q_per_df_moderate_threshold"] == 1.25
    assert sensitivity_config["heterogeneity"]["q_per_df_high_threshold"] == 2.0
    assert sensitivity_config["pleiotropy"]["egger_intercept_p_value_threshold"] == 0.05
    assert (
        sensitivity_config["interpretation"][
            "require_outlier_analysis_for_high_strength"
        ]
        is True
    )
    assert sensitivity_config["interpretation"]["require_steiger_for_high_strength"] is True


def test_load_prompt_templates_reads_default_pair_selection_prompt():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    templates = load_prompt_templates(config)

    template = templates["gwas_pair_selection"]
    assert template.version == "gwas_pair_selection_v1"
    assert "choose GWAS dataset pairs" in template.system_prompt


def test_exposure_outcome_prompt_allows_directional_disease_relations():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    templates = load_prompt_templates(config)

    prompt = templates["exposure_outcome_extraction"].system_prompt
    assert "Do not reject relations just because the exposure or outcome is a disease" in prompt
    assert "Diabetes increases the risk of CKD" in prompt
    assert "ADTKD is characterized by CKD" in prompt


def test_exposure_outcome_prompt_prefers_direct_mechanistic_links():
    with DEFAULT_CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)

    templates = load_prompt_templates(config)

    prompt = templates["exposure_outcome_extraction"].system_prompt
    assert "UMOD variant -> intracellular accumulation" in prompt
    assert "misfolding -> intracellular retention" in prompt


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


def test_create_ai_client_returns_missing_key_client_when_enabled_without_key():
    client = create_ai_client(
        {
            "ai": {
                "enabled": True,
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-v4-flash",
            }
        }
    )
    request = AIRequest(
        task_type="gwas_trait_matching",
        messages=[AIMessage(role="user", content="test")],
    )

    response = client.generate(request)

    assert isinstance(client, MissingAPIKeyAIClient)
    assert response.status == "missing_api_key"
    assert response.provider == "deepseek"
    assert response.model == "deepseek-v4-flash"


def test_create_ai_client_returns_openai_compatible_client_when_enabled_with_key():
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

    assert isinstance(client, OpenAICompatibleAIClient)
    assert client.provider == "deepseek"
    assert client.model == "deepseek-v4-flash"


def test_openai_compatible_client_sends_deepseek_thinking_json_request():
    fake_sdk_client = FakeOpenAIClient(
        content=(
            '{"match_status":"selected","accepted_gwas_ids":["ieu-b-5137"]}'
        )
    )
    client = OpenAICompatibleAIClient(
        load_ai_config(
            {
                "ai": {
                    "enabled": True,
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com",
                    "model": "deepseek-v4-flash",
                    "api_key": "test-key",
                    "tasks": {
                        "gwas_trait_matching": {
                            "thinking_enabled": True,
                            "reasoning_effort": "high",
                        }
                    },
                }
            }
        ),
        sdk_client=fake_sdk_client,
    )
    request = AIRequest(
        task_type="gwas_trait_matching",
        messages=[
            AIMessage(role="system", content="Return JSON."),
            AIMessage(role="user", content='{"target":"urate"}'),
        ],
        prompt_version="gwas_trait_matching_v1",
    )

    response = client.generate(request)

    call = fake_sdk_client.calls[0]
    assert call["model"] == "deepseek-v4-flash"
    assert call["messages"] == [
        {"role": "system", "content": "Return JSON."},
        {"role": "user", "content": '{"target":"urate"}'},
    ]
    assert call["response_format"] == {"type": "json_object"}
    assert call["reasoning_effort"] == "high"
    assert call["extra_body"] == {"thinking": {"type": "enabled"}}
    assert "temperature" not in call
    assert response.status == "completed"
    assert response.parsed_json == {
        "match_status": "selected",
        "accepted_gwas_ids": ["ieu-b-5137"],
    }
    assert response.metadata["finish_reason"] == "stop"
    assert response.metadata["prompt_version"] == "gwas_trait_matching_v1"


def test_openai_compatible_client_disables_thinking_for_simple_tasks():
    fake_sdk_client = FakeOpenAIClient(content='{"relations":[]}')
    client = OpenAICompatibleAIClient(
        load_ai_config(
            {
                "ai": {
                    "enabled": True,
                    "provider": "deepseek",
                    "model": "deepseek-v4-flash",
                    "temperature": 0.2,
                    "api_key": "test-key",
                    "tasks": {
                        "exposure_outcome_extraction": {
                            "thinking_enabled": False,
                            "reasoning_effort": None,
                        }
                    },
                }
            }
        ),
        sdk_client=fake_sdk_client,
    )

    client.generate(
        AIRequest(
            task_type="exposure_outcome_extraction",
            messages=[AIMessage(role="user", content="Return JSON.")],
        )
    )

    call = fake_sdk_client.calls[0]
    assert call["temperature"] == 0.2
    assert call["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in call


def test_openai_compatible_client_returns_error_response_on_provider_failure():
    client = OpenAICompatibleAIClient(
        load_ai_config(
            {
                "ai": {
                    "enabled": True,
                    "provider": "deepseek",
                    "model": "deepseek-v4-flash",
                    "api_key": "test-key",
                }
            }
        ),
        sdk_client=FakeOpenAIClient(error=RuntimeError("rate limit")),
    )

    response = client.generate(
        AIRequest(
            task_type="gwas_trait_matching",
            messages=[AIMessage(role="user", content="Return JSON.")],
        )
    )

    assert response.status == "error"
    assert response.error_message == "rate limit"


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
    assert template.version == "gwas_trait_matching_v4"
    assert "review GWAS dataset candidates" in template.system_prompt
    assert "Prefer an exact phenotype match over a proxy" in template.system_prompt
    assert template.user_template.endswith("{payload_json}")

    query_template = templates["gwas_query_generation"]
    assert query_template.version == "gwas_query_generation_v2"
    assert "translate it to English" in query_template.system_prompt
    assert "put English phenotype labels first" in query_template.system_prompt

    refinement_template = templates["gwas_query_refinement"]
    assert refinement_template.version == "gwas_query_refinement_v2"
    assert "retry with direct English phenotype translations" in (
        refinement_template.system_prompt
    )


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


class FakeOpenAIClient:
    def __init__(self, content: str = "{}", error: Exception | None = None):
        self.calls = []
        self.content = content
        self.error = error
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create_completion)
        )

    def _create_completion(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            model=kwargs["model"],
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content=self.content),
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                prompt_cache_hit_tokens=2,
                prompt_cache_miss_tokens=8,
            ),
        )

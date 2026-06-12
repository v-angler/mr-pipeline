from __future__ import annotations

import json
import sqlite3
from typing import Any

from ai import AIResponse
from exposure_outcome import extract_exposure_outcome_relations
from exposure_outcome.methods.ai import extract
from exposure_outcome.models import TextUnit
from lit_mining.models import LiteratureRecord, LiteratureSection
from storage.literature import initialize_literature_schema, upsert_literature_record


def test_ai_extraction_builds_relations_from_structured_response():
    text = "Gut microbiota modulates uric acid production."
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "gut microbiota",
                        "outcome_text": "uric acid production",
                        "effect_sign": "unknown",
                        "evidence_text": text,
                    }
                ]
            }
        ]
    )

    result = extract(
        [unit],
        config={
            "_runtime_config": _runtime_config(),
            "_ai_client": ai_client,
            "min_confidence": 0.5,
        },
    )

    assert len(result.entities) == 2
    assert len(result.relations) == 1
    assert len(result.evidence) == 1
    relation = result.relations[0]
    assert relation.exposure.entity_text == "Gut microbiota"
    assert relation.outcome.entity_text == "uric acid production"
    assert relation.confidence == 1.0
    assert relation.effect_sign == "unknown"
    assert result.evidence[0].evidence_text == text
    assert result.evidence[0].start_offset == 0
    assert result.evidence[0].end_offset == len(text)
    assert ai_client.requests[0].task_type == "exposure_outcome_extraction"
    assert result.diagnostics["text_unit_count"] == 1
    assert result.diagnostics["ai_returned_relations"] == 1
    assert result.diagnostics["accepted_relations"] == 1
    assert result.diagnostics["filtered_relations"] == 0


def test_ai_extraction_filters_unlocatable_mentions():
    text = "Coffee consumption decreases fatigue."
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "missing exposure",
                        "outcome_text": "fatigue",
                        "effect_sign": "negative",
                        "evidence_text": text,
                    },
                ]
            }
        ]
    )

    result = extract(
        [unit],
        config={
            "_runtime_config": _runtime_config(),
            "_ai_client": ai_client,
            "min_confidence": 0.5,
        },
    )

    assert result.entities == []
    assert result.relations == []
    assert result.evidence == []
    assert result.diagnostics["ai_returned_relations"] == 1
    assert result.diagnostics["accepted_relations"] == 0
    assert result.diagnostics["filtered_relations"] == 1
    assert result.diagnostics["filter_reasons"] == {
        "missing_mentions_or_same_sentence_evidence": 1
    }


def test_ai_extraction_omits_rule_settings_when_not_configured():
    text = "Gut microbiota modulates uric acid production."
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "Gut microbiota",
                        "outcome_text": "uric acid production",
                        "effect_sign": "unknown",
                        "evidence_text": text,
                    }
                ]
            }
        ]
    )

    result = extract(
        [unit],
        config={"_runtime_config": _runtime_config(), "_ai_client": ai_client},
    )

    settings = _request_payload(ai_client.requests[0])["extraction_settings"]
    assert settings == {"max_evidence_chars": 500, "max_relations_per_unit": 5}
    assert len(result.relations) == 1


def test_ai_extraction_falls_back_to_source_sentence_for_evidence_offsets():
    text = "Smoking increases lung cancer risk. Smoking and risk were reviewed."
    unit = TextUnit(literature_id=1, section_id=10, label="abstract", text=text)
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "Smoking",
                        "outcome_text": "lung cancer risk",
                        "effect_sign": "positive",
                        "evidence_text": "Smoking increases risk",
                    }
                ]
            }
        ]
    )

    result = extract(
        [unit],
        config={"_runtime_config": _runtime_config(), "_ai_client": ai_client},
    )

    assert len(result.relations) == 1
    assert result.evidence[0].evidence_text == "Smoking increases lung cancer risk."


def test_ai_extraction_compacts_overlong_evidence_to_nearest_sentence():
    unrelated_sentence = "Interstitial fibrosis was described in the biopsy."
    relation_sentence = (
        "In ADTKD-UMOD, UMOD pathogenic variants cause intracellular accumulation "
        "of mutant uromodulin, leading to interstitial fibrosis."
    )
    text = f"{unrelated_sentence} {'Background text. ' * 40}{relation_sentence}"
    unit = TextUnit(literature_id=1, section_id=10, label="discussion", text=text)
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "intracellular accumulation of mutant uromodulin",
                        "outcome_text": "interstitial fibrosis",
                        "effect_sign": "positive",
                        "evidence_text": text,
                    }
                ]
            }
        ]
    )

    result = extract(
        [unit],
        config={"_runtime_config": _runtime_config(), "_ai_client": ai_client},
    )

    assert len(result.relations) == 1
    assert result.evidence[0].evidence_text == relation_sentence
    assert result.evidence[0].end_offset - result.evidence[0].start_offset < 200


def test_ai_extraction_skips_cross_sentence_evidence():
    text = "UMOD mutations are common. ADTKD-UMOD was reviewed."
    unit = TextUnit(literature_id=1, section_id=10, label="discussion", text=text)
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "UMOD mutations",
                        "outcome_text": "ADTKD-UMOD",
                        "effect_sign": "positive",
                        "evidence_text": text,
                    }
                ]
            }
        ]
    )

    result = extract(
        [unit],
        config={"_runtime_config": _runtime_config(), "_ai_client": ai_client},
    )

    assert result.relations == []
    assert result.evidence == []
    assert result.diagnostics["filter_reasons"] == {
        "missing_mentions_or_same_sentence_evidence": 1
    }


def test_ai_plain_text_workflow_splits_pasted_parts():
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "Smoking",
                        "outcome_text": "lung cancer risk",
                        "effect_sign": "positive",
                        "evidence_text": "Smoking increases lung cancer risk.",
                    }
                ]
            },
            {
                "relations": [
                    {
                        "exposure_text": "Coffee",
                        "outcome_text": "fatigue",
                        "effect_sign": "negative",
                        "evidence_text": "Coffee decreases fatigue.",
                    }
                ]
            },
        ]
    )

    result = extract_exposure_outcome_relations(
        plain_text=(
            "Abstract\nSmoking increases lung cancer risk.\n\n"
            "Discussion\nCoffee decreases fatigue."
        ),
        method_type="ai",
        config=_runtime_config(),
        ai_client=ai_client,
    )

    payloads = [_request_payload(request) for request in ai_client.requests]
    assert [payload["text_unit"]["label"] for payload in payloads] == [
        "plain text part 1",
        "plain text part 2",
    ]
    assert payloads[0]["text_unit"]["text"] == (
        "Abstract\nSmoking increases lung cancer risk."
    )
    assert payloads[1]["text_unit"]["text"] == "Discussion\nCoffee decreases fatigue."
    assert [relation.effect_sign for relation in result.relations] == [
        "positive",
        "negative",
    ]


def test_ai_extraction_workflow_can_persist_database_results():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    literature_id = upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="1",
            pmcid=None,
            doi=None,
            title="Article 1",
            available_text_level="abstract",
            source_database="pubmed",
            sections=[
                LiteratureSection(
                    title="Abstract",
                    text="High LDL cholesterol is associated with coronary artery disease.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    section_id = connection.execute(
        "SELECT id FROM literature_sections WHERE literature_id = ?",
        (literature_id,),
    ).fetchone()[0]
    ai_client = FakeAIClient(
        [
            {
                "relations": [
                    {
                        "exposure_text": "High LDL cholesterol",
                        "outcome_text": "coronary artery disease",
                        "effect_sign": "unknown",
                        "evidence_text": (
                            "High LDL cholesterol is associated with coronary "
                            "artery disease."
                        ),
                    }
                ]
            }
        ]
    )

    result = extract_exposure_outcome_relations(
        connection,
        method_type="ai",
        config=_runtime_config(),
        extraction_config={"min_confidence": 0.5},
        ai_client=ai_client,
    )

    assert result.run_id is not None
    assert result.relations[0].exposure.text_unit.section_id == section_id
    assert connection.execute("SELECT COUNT(*) FROM extracted_entities").fetchone()[0] == 2
    assert connection.execute(
        "SELECT COUNT(*) FROM exposure_outcome_relations"
    ).fetchone()[0] == 1
    assert connection.execute("SELECT method_type FROM extraction_configs").fetchone()[0] == "ai"


class FakeAIClient:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = responses
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        payload = self.responses.pop(0)
        return AIResponse(
            task_type=request.task_type,
            content=json.dumps(payload),
            parsed_json=payload,
            provider="fake",
            model="fake",
        )


def _runtime_config() -> dict[str, Any]:
    return {
        "ai": {
            "tasks": {
                "exposure_outcome_extraction": {
                    "prompt": {
                        "version": "test_exposure_outcome_extraction",
                        "system": "Return JSON.",
                        "user_template": "PAYLOAD_JSON:\n{payload_json}",
                    }
                }
            }
        }
    }


def _request_payload(request) -> dict[str, Any]:
    payload_json = request.messages[1].content.split("PAYLOAD_JSON:\n", 1)[1]
    return json.loads(payload_json)

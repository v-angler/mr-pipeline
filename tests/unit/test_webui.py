from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path

import httpx

from exposure_outcome.database import (
    create_extraction_run,
    create_normalization_run,
    initialize_extraction_schema,
    store_entity_normalizations,
    store_extraction_results,
)
from exposure_outcome.models import (
    EntityNormalization,
    ExtractedEntity,
    ExtractionResult,
    ExposureOutcomeRelation,
    RelationEvidence,
    TextUnit,
)
from lit_mining.models import LiteratureRecord, LiteratureSection
from mr_analysis import (
    GWASDataset,
    MRResult,
    create_mr_run,
    finish_mr_run,
    initialize_mr_schema,
    store_mr_results,
    upsert_gwas_dataset,
)
from mr_evidence_context import (
    EvidenceComparability,
    EvidenceComparisonStatus,
    EvidenceContextCheckStatus,
    EvidenceRelevance,
    EvidenceType,
    ExposureMatch,
    InterpretationCategory,
    MREvidenceContextCheck,
    MREvidenceContextItem,
    OutcomeMatch,
    QuestionRelationship,
    ReportedResult,
    SourceObservationAlignment,
    StudyDirection,
    create_evidence_context_check,
    create_evidence_context_item,
    initialize_evidence_context_schema,
)
from pipeline_runner import create_pipeline_run, initialize_pipeline_schema
from storage.literature import (
    create_literature_retrieval_run,
    initialize_literature_schema,
    upsert_literature_record,
)
import webui.services as webui_services
from webui.app import create_app
from webui.services import dashboard_data, database_page_data


def test_webui_app_registers_expected_routes(tmp_path):
    _write_config(tmp_path)

    app = create_app(project_root=tmp_path, start_datasette=False)
    route_paths = set(app.openapi()["paths"])

    assert "/" in route_paths
    assert "/normalization" in route_paths
    assert "/database" in route_paths
    assert "/mr-runs/{run_id}/evidence-context" in route_paths
    assert "/evidence-context-batch" in route_paths
    assert "/pipeline-runs" in route_paths
    assert "/pipeline-runs/{pipeline_run_id}" in route_paths
    assert "/jobs" in route_paths
    assert "/mr-runs/{run_id}/reports" in route_paths
    assert "/mr-runs/{run_id}/reports/{report_id}/download" in route_paths
    assert app.state.project_root == tmp_path


def test_webui_dashboard_reports_missing_database(tmp_path):
    _write_config(tmp_path)

    data = dashboard_data(tmp_path)

    assert data["database_exists"] is False
    assert data["stats"]["literature_records"] == 0
    assert data["stats"]["normalization_runs"] == 0
    assert data["stats"]["mr_runs"] == 0


def test_webui_database_page_data_has_datasette_fallback(tmp_path):
    _write_config(tmp_path)

    data = database_page_data(tmp_path)

    assert data["datasette_url"] == "http://127.0.0.1:8001"
    assert data["datasette_command"].startswith("datasette ")


def test_webui_primary_pages_render(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_pages():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            for path in [
                "/",
                "/literature",
                "/extraction",
                "/extraction/database",
                "/extraction/plain-text",
                "/normalization",
                "/mr-analysis",
                "/mr-batch",
                "/pipeline-runs",
                "/jobs",
                "/runs",
                "/relations",
                "/database",
                "/config",
            ]:
                response = await client.get(path)
                assert response.status_code == 200

    asyncio.run(request_pages())


def test_mr_run_detail_shows_evidence_context_history_and_items(tmp_path):
    run_id = _write_evidence_context_database(tmp_path)
    detail = webui_services.mr_run_detail(tmp_path, run_id)

    assert detail is not None
    assert detail["evidence_context_checks"][0]["status"] == "completed"
    assert detail["evidence_context"]["items"][0]["pmid"] == "9001"
    assert len(detail["evidence_context"]["direct_items"]) == 1

    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get(f"/mr-runs/{run_id}")
            assert response.status_code == 200
            assert "Check Evidence Context" in response.text
            assert f'action="/mr-runs/{run_id}/evidence-context"' in response.text
            assert "Checking PubMed evidence context..." in response.text
            assert "MR Sensitivity Summary" in response.text
            assert "suggestive_but_unconfirmed" in response.text
            assert "mendelian_randomization" in response.text
            assert "consistent" in response.text
            assert "Prior MR evidence" in response.text
            assert "Current research progress" in response.text
            assert "Body mass index → Serum urate" in response.text
            assert "/literature/1" in response.text
            assert 'button.textContent = button.dataset.runningText' in response.text

    asyncio.run(request_page())


def test_flash_message_query_params_are_cleared_after_render(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/runs?message=queued")
            assert response.status_code == 200
            assert "queued" in response.text
            assert '["message", "error"]' in response.text
            assert "window.history.replaceState" in response.text

    asyncio.run(request_page())


def test_mr_evidence_context_post_redirects_to_run_detail(tmp_path, monkeypatch):
    _write_config(tmp_path)
    queued_jobs = []
    monkeypatch.setattr(
        webui_services,
        "start_mr_evidence_context",
        lambda project_root, run_id: {
            "check_id": 12,
            "status": "running",
            "started": True,
        },
    )
    monkeypatch.setattr(
        webui_services,
        "enqueue_workflow_job",
        lambda project_root, job_type, payload: queued_jobs.append(
            (project_root, job_type, payload)
        ),
    )
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def submit():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/mr-runs/7/evidence-context",
                follow_redirects=False,
            )
            assert response.status_code == 303
            assert response.headers["location"].startswith("/mr-runs/7?message=")
            assert (
                "Evidence+context+check+%2312+started"
                in response.headers["location"]
            )
            assert queued_jobs == [
                (tmp_path, "evidence_context_single", {"check_id": 12})
            ]

    asyncio.run(submit())


def test_evidence_context_batch_page_and_submit_queue_background_work(
    tmp_path,
    monkeypatch,
):
    _write_config(tmp_path)
    queued_jobs = []
    monkeypatch.setattr(
        webui_services,
        "evidence_context_batch_page_data",
        lambda project_root, **kwargs: {
            "limit": kwargs["limit"],
            "max_workers": kwargs["max_workers"],
            "mr_batch_run_id": kwargs["mr_batch_run_id"],
            "mr_batch_runs": [
                {
                    "id": 3,
                    "completed_mr_count": 2,
                    "item_count": 4,
                }
            ],
            "eligible_runs": [
                {
                    "id": 57,
                    "relation_id": 356,
                    "exposure_text": "phosphorus",
                    "outcome_text": "DXA-derived BMD Z-scores",
                    "p_value": 1e-10,
                }
            ],
            "recent_checks": [],
        },
    )
    monkeypatch.setattr(
        webui_services,
        "start_mr_evidence_context_batch",
        lambda project_root, **kwargs: {
            "queued_count": 2,
            "check_ids": [21, 22],
            "max_workers": kwargs["max_workers"],
            "mr_batch_run_id": kwargs["mr_batch_run_id"],
            "cleanup": {"mr_runs": 0, "evidence_context_checks": 0},
        },
    )
    monkeypatch.setattr(
        webui_services,
        "enqueue_workflow_job",
        lambda project_root, job_type, payload: queued_jobs.append(
            (project_root, job_type, payload)
        ),
    )
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_pages():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            page = await client.get("/evidence-context-batch")
            assert page.status_code == 200
            assert "Evidence Context Batch" in page.text
            assert 'action="/evidence-context-batch/run"' in page.text
            assert "MR Batch #3" in page.text
            assert "phosphorus" in page.text

            response = await client.post(
                "/evidence-context-batch/run",
                data={"mr_batch_run_id": "3", "limit": "25", "max_workers": "2"},
                follow_redirects=False,
            )
            assert response.status_code == 303
            assert "Queued+2+evidence-context+checks" in response.headers["location"]
            assert "mr_batch_run_id=3" in response.headers["location"]
            assert queued_jobs == [
                (
                    tmp_path,
                    "evidence_context_batch",
                    {"check_ids": [21, 22], "max_workers": 2},
                )
            ]

    asyncio.run(request_pages())


def test_evidence_context_batch_can_scope_to_mr_batch_run(tmp_path, monkeypatch):
    relation_id = _write_relation_database(tmp_path)
    database_path = tmp_path / "data/pipeline.db"
    connection = sqlite3.connect(database_path)
    initialize_mr_schema(connection)
    batched_mr_run_id = create_mr_run(
        connection,
        relation_id=relation_id,
        config={"input": {"source_type": "relation"}},
    )
    finish_mr_run(connection, batched_mr_run_id, status="completed")
    outside_mr_run_id = create_mr_run(
        connection,
        relation_id=relation_id,
        config={"input": {"source_type": "relation"}},
    )
    finish_mr_run(connection, outside_mr_run_id, status="completed")
    connection.close()

    monkeypatch.setattr(
        webui_services,
        "list_relations",
        lambda project_root, **kwargs: [
            {
                "id": relation_id,
                "exposure_text": "Gut microbiota",
                "outcome_text": "serum urate",
                "mr_readiness": "ready",
            }
        ],
    )
    monkeypatch.setattr(
        webui_services,
        "run_mr_analysis_from_form",
        lambda project_root, **kwargs: {
            "status": "completed",
            "mr_run_id": batched_mr_run_id,
            "failure_reason": None,
            "failure_message": None,
        },
    )

    batch_result = webui_services.run_mr_batch_from_relations(
        tmp_path,
        max_workers=1,
        skip_existing_mr_runs=False,
    )

    all_scope = webui_services.evidence_context_batch_page_data(tmp_path, limit=10)
    selected_scope = webui_services.evidence_context_batch_page_data(
        tmp_path,
        limit=10,
        mr_batch_run_id=batch_result["batch_run_id"],
    )

    assert {run["id"] for run in all_scope["eligible_runs"]} == {
        batched_mr_run_id,
        outside_mr_run_id,
    }
    assert [run["id"] for run in selected_scope["eligible_runs"]] == [
        batched_mr_run_id
    ]
    assert selected_scope["mr_batch_run_id"] == batch_result["batch_run_id"]
    assert selected_scope["mr_batch_runs"][0]["id"] == batch_result["batch_run_id"]


def test_full_pipeline_page_and_submit_queue_background_work(tmp_path, monkeypatch):
    _write_config(tmp_path)
    queued_jobs = []
    monkeypatch.setattr(
        webui_services,
        "pipeline_runs_page_data",
        lambda project_root: {
            "literature_query": "",
            "literature_max_records": 5,
            "extraction_method_type": "rule_based",
            "extraction_min_confidence": 0.5,
            "extraction_use_default_terms": True,
            "extraction_exposure_terms": "",
            "extraction_outcome_terms": "",
            "normalize_entities": True,
            "normalization_method_type": "ai_gilda",
            "normalization_max_workers": 16,
            "mr_limit": 20,
            "allow_unnormalized_relations": False,
            "dataset_pair_strategy": "ai_best_match",
            "dataset_pair_strategy_options": [("ai_best_match", "AI best match")],
            "population": "ALL",
            "population_options": [],
            "max_generated_queries": 5,
            "max_refinement_rounds": 3,
            "max_candidates": 20,
            "max_results_per_query": 20,
            "use_cache": True,
            "run_methods": True,
            "run_evidence_context": True,
            "evidence_context_limit": 5,
            "recent_pipeline_runs": [],
        },
    )
    def fake_start_full_pipeline_run(project_root: Path, **kwargs):
        assert kwargs["allow_unnormalized_relations"] is True
        return {
            "pipeline_run_id": 31,
            "status": "created",
        }

    monkeypatch.setattr(
        webui_services,
        "start_full_pipeline_run",
        fake_start_full_pipeline_run,
    )
    monkeypatch.setattr(
        webui_services,
        "enqueue_workflow_job",
        lambda project_root, job_type, payload: queued_jobs.append(
            (project_root, job_type, payload)
        ),
    )
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_pages():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            page = await client.get("/pipeline-runs")
            assert page.status_code == 200
            assert "Full Pipeline" in page.text
            assert 'action="/pipeline-runs/run"' in page.text
            assert "Start full pipeline" in page.text
            assert 'name="max_candidates" min="0" max="100" value="20"' in page.text
            assert "Allow unnormalized relations into MR dataset selection" in page.text
            assert (
                'name="max_results_per_query" min="1" max="100" value="20"'
                in page.text
            )

            response = await client.post(
                "/pipeline-runs/run",
                data={
                    "literature_query": "phosphorus bone mineral density",
                    "literature_max_records": "5",
                    "extraction_method_type": "rule_based",
                    "extraction_min_confidence": "0.5",
                    "extraction_use_default_terms": "on",
                    "normalize_entities": "on",
                    "normalization_method_type": "ai_gilda",
                    "normalization_max_workers": "16",
                    "mr_limit": "25",
                    "allow_unnormalized_relations": "on",
                    "dataset_pair_strategy": "ai_best_match",
                    "population": "ALL",
                    "max_generated_queries": "5",
                    "max_refinement_rounds": "3",
                    "use_cache": "on",
                    "run_methods": "on",
                    "run_evidence_context": "on",
                    "evidence_context_limit": "10",
                },
                follow_redirects=False,
            )
            assert response.status_code == 303
            assert response.headers["location"].startswith(
                "/pipeline-runs/31?message="
            )
            assert queued_jobs == [
                (tmp_path, "full_pipeline", {"pipeline_run_id": 31})
            ]

    asyncio.run(request_pages())


def test_full_pipeline_detail_page_renders_stage_history(tmp_path, monkeypatch):
    _write_config(tmp_path)
    monkeypatch.setattr(
        webui_services,
        "full_pipeline_run_detail",
        lambda project_root, pipeline_run_id: {
            "run": {
                "id": pipeline_run_id,
                "status": "running",
                "config": {
                    "literature": {"query": "phosphorus bone mineral density"}
                },
                "summary": {"literature_records": 2, "relations": 4},
                "failure_message": None,
            },
            "stages": [
                {
                    "stage_order": 1,
                    "stage_name": "literature_retrieval",
                    "status": "completed",
                    "input": {"query": "phosphorus bone mineral density"},
                    "output": {"record_count": 2},
                    "failure_message": None,
                    "started_at": "2026-06-26T00:00:00+00:00",
                    "finished_at": "2026-06-26T00:00:01+00:00",
                },
                {
                    "stage_order": 2,
                    "stage_name": "extraction",
                    "status": "running",
                    "input": {},
                    "output": {},
                    "failure_message": None,
                    "started_at": "2026-06-26T00:00:02+00:00",
                    "finished_at": None,
                },
            ],
        },
    )
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/pipeline-runs/31")
            assert response.status_code == 200
            assert "Full Pipeline Run #31" in response.text
            assert "literature_retrieval" in response.text
            assert "extraction" in response.text
            assert "window.location.reload" in response.text

    asyncio.run(request_page())


def test_full_pipeline_page_uses_conservative_defaults(tmp_path):
    _write_config(tmp_path)

    data = webui_services.pipeline_runs_page_data(tmp_path)

    assert data["literature_max_records"] == 5
    assert data["mr_limit"] == 20
    assert data["evidence_context_limit"] == 5
    assert data["max_candidates"] == 20
    assert data["max_results_per_query"] == 20
    assert data["allow_unnormalized_relations"] is False
    assert data["normalize_entities"] is True
    assert data["run_methods"] is True
    assert data["run_evidence_context"] is True


def test_full_pipeline_service_runs_serial_stages_with_audit_log(
    tmp_path,
    monkeypatch,
):
    _write_config(tmp_path)
    calls = []

    def fake_retrieve(project_root: Path, **kwargs):
        calls.append(("literature_retrieval", kwargs))
        return {
            "query": kwargs["query"],
            "record_count": 2,
            "literature_ids": [11, 12],
            "saved": True,
            "records": [],
        }

    def fake_extraction(project_root: Path, **kwargs):
        calls.append(("extraction", kwargs))
        assert kwargs["literature_ids"] == [11, 12]
        return {
            "run_id": 8,
            "status": "completed",
            "entity_count": 4,
            "relation_count": 2,
            "evidence_count": 2,
            "normalization_count": 0,
        }

    def fake_normalization(project_root: Path, **kwargs):
        calls.append(("normalization", kwargs))
        assert kwargs["extraction_run_id"] == 8
        return {
            "extraction_run_id": 8,
            "method_type": "ai_gilda",
            "normalization_count": 4,
        }

    def fake_relations(project_root: Path, **kwargs):
        calls.append(("mr_ready_filtering", kwargs))
        assert kwargs["extraction_run_id"] == 8
        assert kwargs["allow_unnormalized_relations"] is True
        return [
            {"id": 101, "mr_readiness": "ready"},
            {"id": 102, "mr_readiness": "not_ready"},
        ]

    def fake_mr_batch(project_root: Path, **kwargs):
        calls.append(("mr_batch", kwargs))
        assert kwargs["max_workers"] == 1
        assert kwargs["allow_unnormalized_relations"] is True
        return {
            "success_count": 1,
            "failed_count": 0,
            "items": [
                {
                    "relation_id": 101,
                    "status": "success",
                    "workflow_status": "completed",
                    "mr_run_id": 57,
                }
            ],
        }

    def fake_start_evidence(project_root: Path, run_id: int):
        calls.append(("start_evidence_context", {"run_id": run_id}))
        return {"check_id": 6, "status": "running", "started": True}

    def fake_complete_evidence(project_root: Path, check_id: int):
        calls.append(("complete_evidence_context", {"check_id": check_id}))
        return {"check_id": check_id, "status": "completed", "item_count": 3}

    monkeypatch.setattr(
        webui_services,
        "retrieve_literature_from_form",
        fake_retrieve,
    )
    monkeypatch.setattr(webui_services, "run_database_extraction", fake_extraction)
    monkeypatch.setattr(webui_services, "run_entity_normalization", fake_normalization)
    monkeypatch.setattr(webui_services, "list_relations", fake_relations)
    monkeypatch.setattr(webui_services, "run_mr_batch_from_relations", fake_mr_batch)
    monkeypatch.setattr(
        webui_services,
        "start_mr_evidence_context",
        fake_start_evidence,
    )
    monkeypatch.setattr(
        webui_services,
        "complete_mr_evidence_context_check",
        fake_complete_evidence,
    )

    created = webui_services.start_full_pipeline_run(
        tmp_path,
        literature_query="phosphorus bone mineral density",
        literature_max_records=2,
        normalize_entities=True,
        normalization_method_type="ai_gilda",
        allow_unnormalized_relations=True,
        run_methods=True,
        run_evidence_context=True,
    )
    completed = webui_services.complete_full_pipeline_run(
        tmp_path,
        int(created["pipeline_run_id"]),
    )
    detail = webui_services.full_pipeline_run_detail(
        tmp_path,
        int(created["pipeline_run_id"]),
    )

    assert completed["status"] == "completed"
    assert completed["summary"]["literature_records"] == 2
    assert completed["summary"]["relations"] == 2
    assert completed["summary"]["mr_ready"] == 1
    assert completed["summary"]["mr_success"] == 1
    assert completed["summary"]["evidence_context_completed"] == 1
    assert detail is not None
    assert [stage["stage_name"] for stage in detail["stages"]] == [
        "literature_retrieval",
        "extraction",
        "normalization",
        "mr_ready_filtering",
        "mr_batch",
        "evidence_context_batch",
        "final_summary",
    ]
    assert [call[0] for call in calls] == [
        "literature_retrieval",
        "extraction",
        "normalization",
        "mr_ready_filtering",
        "mr_batch",
        "start_evidence_context",
        "complete_evidence_context",
    ]


def test_full_pipeline_counts_failed_mr_workflow_as_failed(
    tmp_path,
    monkeypatch,
):
    _write_config(tmp_path)

    monkeypatch.setattr(
        webui_services,
        "retrieve_literature_from_form",
        lambda project_root, **kwargs: {
            "query": kwargs["query"],
            "record_count": 1,
            "literature_ids": [11],
            "saved": True,
            "records": [],
        },
    )
    monkeypatch.setattr(
        webui_services,
        "run_database_extraction",
        lambda project_root, **kwargs: {
            "run_id": 8,
            "status": "completed",
            "entity_count": 2,
            "relation_count": 1,
            "evidence_count": 1,
            "normalization_count": 0,
        },
    )
    monkeypatch.setattr(
        webui_services,
        "run_entity_normalization",
        lambda project_root, **kwargs: {
            "extraction_run_id": 8,
            "method_type": "ai_gilda",
            "normalization_count": 2,
        },
    )
    monkeypatch.setattr(
        webui_services,
        "list_relations",
        lambda project_root, **kwargs: [{"id": 101, "mr_readiness": "ready"}],
    )
    monkeypatch.setattr(
        webui_services,
        "run_mr_batch_from_relations",
        lambda project_root, **kwargs: {
            "success_count": 1,
            "failed_count": 0,
            "items": [
                {
                    "relation_id": 101,
                    "exposure_text": "APOE4",
                    "outcome_text": "glucose metabolism",
                    "status": "success",
                    "workflow_status": "failed",
                    "mr_run_id": 66,
                    "failure_reason": "missing_trait_candidates",
                    "failure_message": "Both exposure and outcome GWAS datasets are required.",
                }
            ],
        },
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("Evidence Context should not run without completed MR runs")

    monkeypatch.setattr(webui_services, "start_mr_evidence_context", fail_if_called)

    created = webui_services.start_full_pipeline_run(
        tmp_path,
        literature_query="Alzheimer's disease",
        literature_max_records=1,
        normalize_entities=True,
        normalization_method_type="ai_gilda",
        run_methods=True,
        run_evidence_context=True,
    )
    completed = webui_services.complete_full_pipeline_run(
        tmp_path,
        int(created["pipeline_run_id"]),
    )
    detail = webui_services.full_pipeline_run_detail(
        tmp_path,
        int(created["pipeline_run_id"]),
    )

    assert completed["status"] == "completed"
    assert completed["summary"]["mr_success"] == 0
    assert completed["summary"]["mr_failed"] == 1
    assert detail is not None
    assert detail["run"]["summary"]["mr_success"] == 0
    assert detail["run"]["summary"]["mr_failed"] == 1
    assert detail["final_result"]["status"] == "unavailable"
    assert detail["mr_batch_items"][0]["status"] == "failed"
    assert detail["evidence_context_batch"]["skipped"] is True
    assert detail["evidence_context_batch"]["reason"] == "no completed MR runs"


def test_mr_readiness_rejects_obvious_intervention_or_non_trait_phrases():
    relation = {
        "exposure_text": "sevelamer",
        "outcome_text": "decrease in serum phosphorus levels",
        "exposure_normalized_name": "Sevelamer",
        "outcome_normalized_name": "Serum phosphate",
    }

    reasons = webui_services._mr_readiness_reasons(relation)

    assert "exposure looks intervention/drug-like; run manually" in reasons
    assert "outcome is not a concise MR trait" in reasons


def test_mr_readiness_can_allow_missing_normalization():
    relation = {
        "exposure_text": "Gut microbiota",
        "outcome_text": "serum urate",
        "exposure_normalized_name": "",
        "outcome_normalized_name": "",
    }

    strict_reasons = webui_services._mr_readiness_reasons(relation)
    relaxed_reasons = webui_services._mr_readiness_reasons(
        relation,
        allow_unnormalized_relations=True,
    )

    assert "missing exposure normalization" in strict_reasons
    assert "missing outcome normalization" in strict_reasons
    assert relaxed_reasons == []


def test_list_relations_can_allow_unnormalized_relations(tmp_path):
    relation_id = _write_relation_database(tmp_path)

    strict = webui_services.list_relations(tmp_path)
    relaxed = webui_services.list_relations(
        tmp_path,
        allow_unnormalized_relations=True,
    )

    assert strict[0]["id"] == relation_id
    assert strict[0]["mr_readiness"] == "not_ready"
    assert "missing exposure normalization" in strict[0]["mr_readiness_reasons"]
    assert relaxed[0]["id"] == relation_id
    assert relaxed[0]["mr_readiness"] == "ready"
    assert relaxed[0]["mr_readiness_reasons"] == []


def test_list_relations_zero_limit_is_unbounded(tmp_path):
    relation_id = _write_relation_database(tmp_path)
    connection = sqlite3.connect(tmp_path / "data/pipeline.db")
    try:
        connection.execute(
            """
            INSERT INTO exposure_outcome_relations (
                extraction_run_id,
                exposure_entity_id,
                outcome_entity_id,
                confidence,
                effect_sign,
                status
            )
            SELECT
                extraction_run_id,
                exposure_entity_id,
                outcome_entity_id,
                confidence,
                effect_sign,
                status
            FROM exposure_outcome_relations
            WHERE id = ?
            """,
            (relation_id,),
        )
        connection.commit()
    finally:
        connection.close()

    limited = webui_services.list_relations(tmp_path, limit=1)
    unbounded = webui_services.list_relations(tmp_path, limit=0)

    assert len(limited) == 1
    assert len(unbounded) == 2


def test_webui_extraction_page_offers_ai_method(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/extraction")
            assert response.status_code == 200
            assert '<option value="rule_based" selected>rule_based</option>' in (
                response.text
            )
            assert '<option value="ai" >ai</option>' in response.text
            assert 'data-extraction-method' in response.text
            assert 'data-rule-based-option' in response.text
            assert 'classList.toggle("is-hidden", aiSelected)' in response.text
            assert 'field.disabled = aiSelected' in response.text

    asyncio.run(request_page())


def test_webui_normalization_page_offers_ai_gilda_method(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/normalization")
            assert response.status_code == 200
            assert '<option value="ai_gilda">ai_gilda</option>' in response.text
            assert 'name="normalization_max_workers"' in response.text
            assert 'value="16"' in response.text
            assert 'data-ai-gilda-option' in response.text
            assert 'data-running-message="Running normalization..."' in response.text
            assert 'data-submit-feedback' in response.text
            assert 'submitButton.textContent = "Running..."' in response.text

    asyncio.run(request_page())


def test_webui_database_extraction_offers_ai_gilda_normalizer(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/extraction")
            assert response.status_code == 200
            assert 'name="normalization_method_type"' in response.text
            assert '<option value="ai_gilda">ai_gilda</option>' in response.text
            assert 'name="normalization_max_workers"' in response.text
            assert 'value="16"' in response.text
            assert 'data-ai-gilda-option' in response.text

    asyncio.run(request_page())


def test_webui_database_extraction_passes_ai_gilda_worker_count(tmp_path, monkeypatch):
    _write_literature_database(tmp_path)
    captured = {}

    def fake_extract_exposure_outcome_relations(connection, **kwargs):
        captured["normalization_method_type"] = kwargs["normalization_method_type"]
        captured["normalization_config"] = kwargs["normalization_config"]
        return ExtractionResult(run_id=7)

    monkeypatch.setattr(
        webui_services,
        "extract_exposure_outcome_relations",
        fake_extract_exposure_outcome_relations,
    )

    webui_services.run_database_extraction(
        tmp_path,
        method_type="rule_based",
        min_confidence=0.5,
        use_default_terms=True,
        normalize_entities=True,
        normalization_method_type="ai_gilda",
        normalization_max_workers=12,
    )

    assert captured["normalization_method_type"] == "ai_gilda"
    assert captured["normalization_config"]["max_workers"] == 12


def test_webui_extraction_ai_options_have_hidden_style():
    styles = Path("src/webui/static/styles.css").read_text(encoding="utf-8")

    assert "[data-rule-based-option].is-hidden" in styles
    assert "[data-ai-gilda-option].is-hidden" in styles
    assert "display: none !important;" in styles


def test_webui_extraction_page_shows_ai_diagnostics(tmp_path, monkeypatch):
    _write_config(tmp_path)

    def fake_run_plain_text_extraction(*args, **kwargs):
        return {
            "run_id": None,
            "status": "completed",
            "entity_count": 0,
            "relation_count": 0,
            "evidence_count": 0,
            "normalization_count": 0,
            "diagnostics": {
                "text_unit_count": 1,
                "ai_returned_relations": 2,
                "considered_relations": 2,
                "accepted_relations": 0,
                "filtered_relations": 2,
                "filter_reasons": {
                    "missing_mentions_or_same_sentence_evidence": 2
                },
            },
            "entities": [],
            "relations": [],
        }

    monkeypatch.setattr(
        webui_services,
        "run_plain_text_extraction",
        fake_run_plain_text_extraction,
    )
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def submit_form():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/extraction/plain-text",
                data={"plain_text": "A causes B.", "method_type": "ai"},
            )
            assert response.status_code == 200
            assert "AI extraction diagnostics" in response.text
            assert "AI returned" in response.text
            assert "Filtered" in response.text
            assert "missing_mentions_or_same_sentence_evidence" in response.text

    asyncio.run(submit_form())


def test_webui_ai_extraction_omits_rule_based_options(tmp_path, monkeypatch):
    _write_config(tmp_path)
    captured = {}

    def fake_extract_exposure_outcome_relations(**kwargs):
        captured["method_type"] = kwargs["method_type"]
        captured["extraction_config"] = kwargs["extraction_config"]
        return ExtractionResult(run_id=None)

    monkeypatch.setattr(
        webui_services,
        "extract_exposure_outcome_relations",
        fake_extract_exposure_outcome_relations,
    )

    result = webui_services.run_plain_text_extraction(
        tmp_path,
        plain_text="Gut microbiota affects serum urate.",
        method_type="ai",
        min_confidence=0.9,
        use_default_terms=True,
        exposure_terms="gut microbiota",
        outcome_terms="serum urate",
    )

    assert result["status"] == "completed"
    assert captured["method_type"] == "ai"
    assert captured["extraction_config"] == {}


def test_webui_database_extraction_passes_literature_filter(tmp_path, monkeypatch):
    _write_literature_database(tmp_path)
    captured = {}

    def fake_extract_exposure_outcome_relations(connection, **kwargs):
        captured["literature_id"] = kwargs["literature_id"]
        captured["persist"] = kwargs["persist"]
        return ExtractionResult(run_id=7)

    monkeypatch.setattr(
        webui_services,
        "extract_exposure_outcome_relations",
        fake_extract_exposure_outcome_relations,
    )

    result = webui_services.run_database_extraction(
        tmp_path,
        method_type="rule_based",
        min_confidence=0.5,
        use_default_terms=True,
        literature_id=3,
    )

    assert result["run_id"] == 7
    assert captured == {"literature_id": 3, "persist": True}


def test_webui_database_extraction_passes_literature_retrieval_run_filter(
    tmp_path,
    monkeypatch,
):
    literature_id = _write_literature_database(tmp_path)
    retrieval_run_id = _write_literature_retrieval_run(
        tmp_path,
        literature_ids=[literature_id],
    )
    captured = {}

    def fake_extract_exposure_outcome_relations(connection, **kwargs):
        captured["literature_id"] = kwargs["literature_id"]
        captured["literature_ids"] = kwargs["literature_ids"]
        captured["persist"] = kwargs["persist"]
        return ExtractionResult(run_id=7)

    monkeypatch.setattr(
        webui_services,
        "extract_exposure_outcome_relations",
        fake_extract_exposure_outcome_relations,
    )

    result = webui_services.run_database_extraction(
        tmp_path,
        method_type="rule_based",
        min_confidence=0.5,
        use_default_terms=True,
        literature_retrieval_run_id=retrieval_run_id,
    )

    assert result["run_id"] == 7
    assert captured == {
        "literature_id": None,
        "literature_ids": [literature_id],
        "persist": True,
    }


def test_webui_literature_detail_links_to_extraction(tmp_path):
    literature_id = _write_literature_database(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get(f"/literature/{literature_id}")
            assert response.status_code == 200
            assert "Open in Extraction" in response.text
            assert (
                f'href="/extraction/database?literature_id={literature_id}"'
                in response.text
            )

    asyncio.run(request_page())


def test_webui_database_extraction_page_targets_one_literature_record(tmp_path):
    literature_id = _write_literature_database(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get(
                f"/extraction/database?literature_id={literature_id}"
            )
            assert response.status_code == 200
            assert "Ready to run persisted extraction" in response.text
            assert "Literature source" in response.text
            assert f'href="/literature/{literature_id}"' in response.text
            assert f'name="literature_id" value="{literature_id}"' in response.text
            assert "Run persisted extraction for this article" in response.text
            assert "Gut microbiota affects serum urate." not in response.text

    asyncio.run(request_page())


def test_webui_database_extraction_page_can_target_literature_retrieval_run(
    tmp_path,
):
    literature_id = _write_literature_database(tmp_path)
    retrieval_run_id = _write_literature_retrieval_run(
        tmp_path,
        query="phosphorus bone density",
        literature_ids=[literature_id],
    )
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get(
                "/extraction/database?"
                f"literature_retrieval_run_id={retrieval_run_id}"
            )
            assert response.status_code == 200
            assert "Extraction scope" in response.text
            assert "All stored literature" in response.text
            assert f"Retrieval #{retrieval_run_id}" in response.text
            assert "phosphorus bone density" in response.text
            assert f'value="{retrieval_run_id}" selected' in response.text

    asyncio.run(request_page())


def test_literature_retrieval_records_saved_run_for_extraction(
    tmp_path,
    monkeypatch,
):
    literature_id = _write_literature_database(tmp_path)
    record = LiteratureRecord(
        pmid="1",
        pmcid=None,
        doi=None,
        title="Article 1",
        available_text_level="abstract",
        source_database="pubmed",
    )
    monkeypatch.setattr(
        webui_services,
        "retrieve_literature",
        lambda *args, **kwargs: [record],
    )

    result = webui_services.retrieve_literature_from_form(
        tmp_path,
        query="gut microbiota",
        max_records=5,
        save_to_database=True,
    )

    assert result["literature_ids"] == [literature_id]
    assert result["literature_retrieval_run_id"] is not None
    runs = webui_services.list_literature_retrieval_runs(tmp_path)
    assert runs[0]["id"] == result["literature_retrieval_run_id"]
    assert runs[0]["query"] == "gut microbiota"


def test_literature_retrieval_runs_backfill_from_pipeline_stage(tmp_path):
    literature_id = _write_literature_database(tmp_path)
    connection = sqlite3.connect(tmp_path / "data/pipeline.db")
    try:
        initialize_pipeline_schema(connection)
        pipeline_run_id = create_pipeline_run(
            connection,
            config={"literature": {"query": "Alzheimer's disease"}},
        )
        connection.execute(
            """
            INSERT INTO pipeline_stage_runs (
                pipeline_run_id,
                stage_name,
                stage_order,
                status,
                input_json,
                output_json,
                started_at,
                finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pipeline_run_id,
                "literature_retrieval",
                1,
                "completed",
                "{}",
                json.dumps(
                    {
                        "query": "Alzheimer's disease",
                        "record_count": 1,
                        "literature_ids": [literature_id],
                    }
                ),
                "2026-07-06T00:00:00+00:00",
                "2026-07-06T00:00:01+00:00",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    runs = webui_services.list_literature_retrieval_runs(tmp_path)
    pipeline_runs = [
        run for run in runs if run["source_type"] == "pipeline_run"
    ]
    ids = webui_services.literature_ids_for_retrieval_run(
        tmp_path,
        int(pipeline_runs[0]["id"]),
    )
    rerun_count = len(webui_services.list_literature_retrieval_runs(tmp_path))

    assert len(pipeline_runs) == 1
    assert pipeline_runs[0]["source_id"] == pipeline_run_id
    assert pipeline_runs[0]["query"] == "Alzheimer's disease"
    assert ids == [literature_id]
    assert rerun_count == len(runs)


def test_webui_mr_analysis_form_keeps_advanced_fields_blank(tmp_path):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/mr-analysis")
            assert response.status_code == 200
            assert 'name="exposure_normalized_name"' not in response.text
            assert 'name="outcome_normalized_name"' not in response.text
            assert 'placeholder="EUR"' not in response.text
            assert (
                'name="max_candidates" min="0" max="100" value="20"'
                in response.text
            )
            assert (
                'name="max_results_per_query" min="1" max="100" value="20"'
                in response.text
            )
            assert 'name="population" value="ALL"' in response.text
            assert 'list="gwas-population-options"' in response.text
            assert '<option value="ALL"></option>' in response.text
            assert '<details class="advanced-options">' in response.text
            assert "Evidence context" in response.text
            assert 'name="max_generated_queries" min="0" max="20" value="5"' in (
                response.text
            )
            assert 'name="max_refinement_rounds" min="0" max="10" value="3"' in (
                response.text
            )
            assert 'id="mr-analysis-form"' in response.text
            assert 'id="mr-analysis-running"' in response.text
            assert "Running MR analysis..." in response.text
            assert 'data-running-text="Running..."' in response.text
            assert 'action="/mr-analysis/run"' in response.text
            assert 'name="dataset_pair_strategy"' in response.text
            assert '<option value="ai_best_match" selected>AI best match</option>' in (
                response.text
            )
            assert 'value="top_ranked_pair"' in response.text
            persist_input = _html_input(response.text, 'name="persist_mr_run"')
            assert "checked" not in persist_input
            assert "disabled" not in persist_input
            run_methods_input = _html_input(response.text, 'name="run_methods"')
            assert "checked" in run_methods_input

    asyncio.run(request_page())


def test_webui_mr_analysis_population_options_use_local_gwas_datasets(tmp_path):
    database_path = _write_config(tmp_path)
    database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(database_path)
    initialize_mr_schema(connection)
    upsert_gwas_dataset(
        connection,
        GWASDataset(
            provider="opengwas",
            provider_dataset_id="ieu-a-2",
            trait_name="Body mass index",
            population="European",
            sample_size=200000,
        ),
    )
    upsert_gwas_dataset(
        connection,
        GWASDataset(
            provider="opengwas",
            provider_dataset_id="bbj-a-57",
            trait_name="Uric acid",
            population="East Asian",
            sample_size=109029,
        ),
    )
    connection.close()
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/mr-analysis")
            assert response.status_code == 200
            assert '<option value="East Asian"></option>' in response.text
            assert '<option value="European"></option>' in response.text

    asyncio.run(request_page())


def test_webui_relations_show_normalization_and_mr_readiness(tmp_path):
    relation_id = _write_relation_database(tmp_path)
    _write_relation_normalizations(tmp_path, relation_id)

    relations = webui_services.list_relations(tmp_path)

    assert relations[0]["mr_readiness"] == "ready"
    assert relations[0]["exposure_normalized_name"] == "Gastrointestinal Microbiome"
    assert relations[0]["outcome_normalized_name"] == "Urate"
    assert relations[0]["exposure_ontology_source"] == "MESH"
    assert relations[0]["outcome_match_status"] == "accepted"

    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/relations")
            assert response.status_code == 200
            assert "Gastrointestinal Microbiome" in response.text
            assert "MESH:D000069196" in response.text
            assert "Urate" in response.text
            assert "CHEBI:CHEBI:27226" in response.text
            assert "score 0.90" in response.text
            assert "accepted" in response.text
            assert "ready" in response.text
            assert f"/mr-analysis?relation_id={relation_id}" in response.text
            assert 'href="/mr-batch"' in response.text
            assert 'action="/relations/mr-batch/run"' not in response.text

    asyncio.run(request_page())


def test_webui_mr_batch_filters_ready_relations_and_records_failures(
    tmp_path,
    monkeypatch,
):
    calls = []
    barrier = threading.Barrier(2)

    def fake_list_relations(project_root: Path, **kwargs):
        assert project_root == tmp_path
        assert kwargs["extraction_run_id"] == 7
        assert kwargs["limit"] == 50
        return [
            {
                "id": 1,
                "exposure_text": "body mass index",
                "outcome_text": "urate",
                "mr_readiness": "ready",
            },
            {
                "id": 2,
                "exposure_text": "gut microbiota",
                "outcome_text": "serum urate",
                "mr_readiness": "ready",
            },
            {
                "id": 3,
                "exposure_text": "bile acids",
                "outcome_text": "urate",
                "mr_readiness": "not_ready",
            },
        ]

    def fake_run_mr_analysis_from_form(project_root: Path, **kwargs):
        barrier.wait(timeout=2)
        calls.append(kwargs)
        assert project_root == tmp_path
        assert kwargs["persist_mr_run"] is True
        assert kwargs["dataset_pair_strategy"] == "top_ranked_pair"
        assert kwargs["use_cache"] is True
        assert kwargs["run_methods"] is False
        if kwargs["relation_id"] == 2:
            raise RuntimeError("OpenGWAS unavailable")
        return {
            "status": "trait_datasets_selected",
            "mr_run_id": 42,
            "failure_reason": None,
            "failure_message": None,
        }

    monkeypatch.setattr(webui_services, "list_relations", fake_list_relations)
    monkeypatch.setattr(
        webui_services,
        "run_mr_analysis_from_form",
        fake_run_mr_analysis_from_form,
    )

    result = webui_services.run_mr_batch_from_relations(
        tmp_path,
        extraction_run_id=7,
        limit=50,
        dataset_pair_strategy="top_ranked_pair",
        use_cache=True,
        run_methods=False,
        max_workers=2,
    )

    assert sorted(call["relation_id"] for call in calls) == [1, 2]
    assert result["scope_relation_count"] == 3
    assert result["ready_count"] == 2
    assert result["skipped_count"] == 1
    assert result["success_count"] == 1
    assert result["failed_count"] == 1
    assert result["items"][0]["mr_run_id"] == 42
    assert result["items"][1]["status"] == "failed"
    assert result["items"][1]["failure_message"] == "OpenGWAS unavailable"
    assert result["max_workers"] == 2


def test_webui_mr_batch_skips_existing_mr_runs_by_default(tmp_path, monkeypatch):
    database_path = _write_config(tmp_path)
    database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(database_path)
    initialize_mr_schema(connection)
    create_mr_run(connection, relation_id=1, config={"test": "existing"})
    connection.close()

    monkeypatch.setattr(
        webui_services,
        "list_relations",
        lambda project_root, **kwargs: [
            {
                "id": 1,
                "exposure_text": "BMI",
                "outcome_text": "Urate",
                "mr_readiness": "ready",
            },
            {
                "id": 2,
                "exposure_text": "LDL",
                "outcome_text": "CAD",
                "mr_readiness": "ready",
            },
        ],
    )
    calls = []

    def fake_run_mr_analysis_from_form(project_root: Path, **kwargs):
        calls.append(kwargs["relation_id"])
        return {
            "status": "trait_datasets_selected",
            "mr_run_id": 99,
            "failure_reason": None,
            "failure_message": None,
        }

    monkeypatch.setattr(
        webui_services,
        "run_mr_analysis_from_form",
        fake_run_mr_analysis_from_form,
    )

    result = webui_services.run_mr_batch_from_relations(tmp_path, max_workers=1)

    assert calls == [2]
    assert result["ready_count"] == 2
    assert result["attempted_count"] == 1
    assert result["existing_mr_run_skipped_count"] == 1
    assert result["skipped_count"] == 1
    assert result["skip_existing_mr_runs"] is True

    calls.clear()
    rerun_result = webui_services.run_mr_batch_from_relations(
        tmp_path,
        max_workers=1,
        skip_existing_mr_runs=False,
    )

    assert calls == [1, 2]
    assert rerun_result["attempted_count"] == 2
    assert rerun_result["existing_mr_run_skipped_count"] == 0
    assert rerun_result["skip_existing_mr_runs"] is False


def test_webui_mr_batch_counts_failed_workflow_as_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(
        webui_services,
        "list_relations",
        lambda project_root, **kwargs: [
            {
                "id": 1,
                "exposure_text": "APOE4",
                "outcome_text": "glucose metabolism",
                "mr_readiness": "ready",
            }
        ],
    )
    monkeypatch.setattr(
        webui_services,
        "run_mr_analysis_from_form",
        lambda project_root, **kwargs: {
            "status": "failed",
            "mr_run_id": 66,
            "failure_reason": "missing_trait_candidates",
            "failure_message": "Both exposure and outcome GWAS datasets are required.",
        },
    )

    result = webui_services.run_mr_batch_from_relations(
        tmp_path,
        extraction_run_id=7,
        limit=50,
        run_methods=True,
        max_workers=1,
    )

    assert result["success_count"] == 0
    assert result["failed_count"] == 1
    assert result["workflow_completed_count"] == 0
    assert result["workflow_failed_count"] == 1
    assert result["items"][0]["status"] == "failed"
    assert result["items"][0]["workflow_status"] == "failed"
    assert result["items"][0]["mr_run_id"] == 66


def test_webui_mr_batch_submit_renders_summary(tmp_path, monkeypatch):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    def fake_run_mr_batch_from_relations(project_root: Path, **kwargs):
        assert project_root == tmp_path
        assert kwargs["extraction_run_id"] is None
        assert kwargs["limit"] == 25
        assert kwargs["dataset_pair_strategy"] == "ai_best_match"
        assert kwargs["use_cache"] is True
        assert kwargs["run_methods"] is True
        assert kwargs["max_workers"] == 3
        assert kwargs["allow_unnormalized_relations"] is True
        assert kwargs["max_generated_queries"] == 5
        assert kwargs["max_refinement_rounds"] == 3
        assert kwargs["max_candidates"] == 20
        assert kwargs["max_results_per_query"] == 20
        assert kwargs["skip_existing_mr_runs"] is True
        return {
            "scope_relation_count": 2,
            "ready_count": 2,
            "attempted_count": 2,
            "skipped_count": 0,
            "existing_mr_run_skipped_count": 0,
            "success_count": 1,
            "failed_count": 1,
            "allow_unnormalized_relations": True,
            "skip_existing_mr_runs": True,
            "max_workers": 3,
            "items": [
                {
                    "relation_id": 10,
                    "exposure_text": "BMI",
                    "outcome_text": "Urate",
                    "status": "success",
                    "workflow_status": "trait_datasets_selected",
                    "mr_run_id": 99,
                    "failure_reason": None,
                    "failure_message": None,
                },
                {
                    "relation_id": 11,
                    "exposure_text": "Microbiota",
                    "outcome_text": "Urate",
                    "status": "failed",
                    "workflow_status": None,
                    "mr_run_id": None,
                    "failure_reason": "RuntimeError",
                    "failure_message": "network unavailable",
                },
            ],
        }

    monkeypatch.setattr(
        webui_services,
        "run_mr_batch_from_relations",
        fake_run_mr_batch_from_relations,
    )

    async def submit_form():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/mr-batch/run",
                data={
                    "limit": "25",
                    "dataset_pair_strategy": "ai_best_match",
                    "population": "ALL",
                    "max_generated_queries": "5",
                    "max_refinement_rounds": "3",
                    "max_candidates": "20",
                    "max_results_per_query": "20",
                    "max_workers": "3",
                    "use_cache": "on",
                    "run_methods": "on",
                    "allow_unnormalized_relations": "on",
                },
            )
            assert response.status_code == 200
            assert "MR batch completed: 1 succeeded, 1 failed, 0 skipped." in (
                response.text
            )
            assert "Batch Result" in response.text
            assert "unnormalized allowed" in response.text
            assert "rerun existing off" in response.text
            assert "/mr-runs/99" in response.text
            assert "network unavailable" in response.text

    asyncio.run(submit_form())


def test_webui_mr_batch_submit_can_rerun_existing_mr_runs(tmp_path, monkeypatch):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)
    calls = []

    def fake_run_mr_batch_from_relations(project_root: Path, **kwargs):
        calls.append(kwargs)
        return {
            "scope_relation_count": 0,
            "ready_count": 0,
            "attempted_count": 0,
            "skipped_count": 0,
            "existing_mr_run_skipped_count": 0,
            "success_count": 0,
            "failed_count": 0,
            "allow_unnormalized_relations": False,
            "skip_existing_mr_runs": kwargs["skip_existing_mr_runs"],
            "max_workers": 4,
            "items": [],
        }

    monkeypatch.setattr(
        webui_services,
        "run_mr_batch_from_relations",
        fake_run_mr_batch_from_relations,
    )

    async def submit_form():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/mr-batch/run",
                data={"rerun_existing_mr_runs": "on"},
            )
            assert response.status_code == 200

    asyncio.run(submit_form())

    assert calls[0]["skip_existing_mr_runs"] is False


def test_webui_mr_batch_page_renders_scope_and_controls(tmp_path):
    relation_id = _write_relation_database(tmp_path)
    _write_relation_normalizations(tmp_path, relation_id)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get("/mr-batch")
            assert response.status_code == 200
            assert "MR Batch" in response.text
            assert 'action="/mr-batch/run"' in response.text
            assert "Run MR for ready relations" in response.text
            assert 'type="hidden" name="limit" value="0"' in response.text
            assert 'id="relation-limit-display"' in response.text
            assert 'value="unlimited"' in response.text
            assert "0 = unlimited" not in response.text
            assert 'name="max_workers" value="4"' in response.text
            assert 'type="hidden" name="max_candidates" value="0"' in (
                response.text
            )
            assert 'id="candidate-limit-display"' in response.text
            assert (
                'name="max_results_per_query" min="1" max="100" value="20"'
                in response.text
            )
            assert 'name="max_generated_queries" min="0" max="20" value="5"' in (
                response.text
            )
            assert 'name="max_refinement_rounds" min="0" max="10" value="3"' in (
                response.text
            )
            rerun_input = _html_input(response.text, 'name="rerun_existing_mr_runs"')
            assert "checked" not in rerun_input
            assert "Re-run relations that already have MR runs" in response.text
            assert "Gut microbiota" in response.text
            assert "serum urate" in response.text
            assert "ready" in response.text

    asyncio.run(request_page())


def test_webui_mr_analysis_submit_renders_result(tmp_path, monkeypatch):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    def fake_run_mr_analysis_from_form(project_root: Path, **kwargs):
        assert project_root == tmp_path
        assert kwargs["exposure_text"] == "body mass index"
        assert kwargs["outcome_text"] == "uric acid dysregulation"
        assert kwargs["dataset_pair_strategy"] == "ai_best_match"
        assert kwargs["max_generated_queries"] == 5
        assert kwargs["max_refinement_rounds"] == 3
        assert kwargs["max_candidates"] is None
        assert kwargs["persist_mr_run"] is False
        return {
            "status": "completed",
            "failure_reason": None,
            "failure_message": None,
            "mr_run_id": None,
            "dataset_pair_strategy": "ai_best_match",
            "allowance_headers": {},
            "exposure": _fake_trait_match(
                "body mass index", "ieu-b-40", "Body mass index"
            ),
            "outcome": _fake_trait_match(
                "uric acid dysregulation", "ieu-b-5137", "Urate"
            ),
            "exposure_instrument_count": 2,
            "outcome_association_count": 2,
            "harmonized_retained_count": 2,
            "harmonized_removed_count": 1,
            "removed_reasons": {"palindromic": 1},
            "mr_results": [
                {
                    "method_name": "IVW",
                    "estimate": 0.25,
                    "standard_error": 0.01,
                    "p_value": 0.001,
                    "snp_count": 2,
                    "diagnostics": {"q_statistic": 1.2},
                }
            ],
        }

    monkeypatch.setattr(
        webui_services,
        "run_mr_analysis_from_form",
        fake_run_mr_analysis_from_form,
    )

    async def submit_form():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/mr-analysis/run",
                data={
                    "exposure_text": "body mass index",
                    "outcome_text": "uric acid dysregulation",
                    "dataset_pair_strategy": "ai_best_match",
                    "max_generated_queries": "5",
                    "max_refinement_rounds": "3",
                    "use_cache": "on",
                    "run_methods": "on",
                },
            )
            assert response.status_code == 200
            assert "ieu-b-40" in response.text
            assert "ieu-b-5137" in response.text
            assert "IVW" in response.text
            assert "Dataset pair strategy: ai_best_match" in response.text
            assert "AI review summary" in response.text
            assert "Default dataset reason" in response.text
            assert response.text.index("Removed reason") < response.text.index(
                "Retained SNPs"
            )

    asyncio.run(submit_form())


def test_webui_mr_analysis_failure_explains_missing_method_results(
    tmp_path,
    monkeypatch,
):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    def fake_run_mr_analysis_from_form(project_root: Path, **kwargs):
        assert project_root == tmp_path
        return {
            "status": "failed",
            "failure_reason": "insufficient_instruments",
            "failure_message": "Only 1 exposure instruments were found.",
            "mr_run_id": None,
            "dataset_pair_strategy": "ai_best_match",
            "allowance_headers": {},
            "exposure": _fake_trait_match("bile acids", "ebi-a-1", "Bile acid"),
            "outcome": _fake_trait_match(
                "uric acid production", "ieu-b-5137", "Urate"
            ),
            "exposure_instrument_count": 1,
            "outcome_association_count": 0,
            "harmonized_retained_count": 0,
            "harmonized_removed_count": 0,
            "removed_reasons": {},
            "mr_results": [],
        }

    monkeypatch.setattr(
        webui_services,
        "run_mr_analysis_from_form",
        fake_run_mr_analysis_from_form,
    )

    async def submit_form():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/mr-analysis/run",
                data={
                    "exposure_text": "bile acids",
                    "outcome_text": "uric acid production",
                    "dataset_pair_strategy": "ai_best_match",
                    "run_methods": "on",
                },
            )
            assert response.status_code == 200
            assert "No MR method results because the workflow stopped" in (
                response.text
            )
            assert "Enable method execution" not in response.text

    asyncio.run(submit_form())


def test_webui_mr_analysis_prefills_relation_context(tmp_path):
    relation_id = _write_relation_database(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_page():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            response = await client.get(f"/mr-analysis?relation_id={relation_id}")
            assert response.status_code == 200
            assert f'name="relation_id" value="{relation_id}"' in response.text
            assert 'name="exposure_text" value="Gut microbiota"' in response.text
            assert 'name="outcome_text" value="serum urate"' in response.text
            assert "Gut microbiota affects serum urate." in response.text
            assert "Running MR from relation" in response.text
            persist_input = _html_input(response.text, 'name="persist_mr_run"')
            assert "checked" in persist_input
            assert "disabled" not in persist_input

    asyncio.run(request_page())


def test_webui_relation_based_mr_persists_and_renders_detail(tmp_path, monkeypatch):
    relation_id = _write_relation_database(tmp_path)
    fake_client = FakeOpenGWASClient(
        {
            "Gut microbiota": [
                GWASDataset(
                    provider="opengwas",
                    provider_dataset_id="ieu-a-1",
                    trait_name="Gut microbiota",
                    population="European",
                    sample_size=1000,
                )
            ],
            "serum urate": [
                GWASDataset(
                    provider="opengwas",
                    provider_dataset_id="ieu-b-5137",
                    trait_name="serum urate",
                    population="European",
                    sample_size=440466,
                )
            ],
        }
    )
    monkeypatch.setattr(
        webui_services.OpenGWASClient,
        "from_config",
        staticmethod(lambda config, project_root: fake_client),
    )

    result = webui_services.run_mr_analysis_from_form(
        tmp_path,
        relation_id=relation_id,
        exposure_text="",
        outcome_text="",
        dataset_pair_strategy="top_ranked_pair",
        use_cache=True,
        persist_mr_run=True,
    )

    assert result["mr_run_id"] is not None
    detail = webui_services.mr_run_detail(tmp_path, result["mr_run_id"])
    assert detail is not None
    assert detail["run"]["relation_id"] == relation_id
    assert [selection["provider_dataset_id"] for selection in detail["selections"]] == [
        "ieu-a-1",
        "ieu-b-5137",
    ]

    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_pages():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            detail_response = await client.get(f"/mr-runs/{result['mr_run_id']}")
            assert detail_response.status_code == 200
            assert "MR Run" in detail_response.text
            assert "Extraction confidence" in detail_response.text
            assert "ieu-a-1" in detail_response.text
            assert "ieu-b-5137" in detail_response.text
            assert f"/mr-analysis?relation_id={relation_id}" in detail_response.text

            runs_response = await client.get("/runs")
            assert f'/mr-runs/{result["mr_run_id"]}' in runs_response.text

            relations_response = await client.get("/relations")
            assert f"/mr-analysis?relation_id={relation_id}" in relations_response.text

    asyncio.run(request_pages())


def test_webui_manual_mr_can_persist_and_render_detail(tmp_path, monkeypatch):
    _write_config(tmp_path)
    fake_client = FakeOpenGWASClient(
        {
            "body mass index": [
                GWASDataset(
                    provider="opengwas",
                    provider_dataset_id="ieu-b-40",
                    trait_name="body mass index",
                    population="European",
                    sample_size=681275,
                )
            ],
            "serum urate": [
                GWASDataset(
                    provider="opengwas",
                    provider_dataset_id="ieu-b-5137",
                    trait_name="serum urate",
                    population="European",
                    sample_size=440466,
                )
            ],
        }
    )
    monkeypatch.setattr(
        webui_services.OpenGWASClient,
        "from_config",
        staticmethod(lambda config, project_root: fake_client),
    )

    result = webui_services.run_mr_analysis_from_form(
        tmp_path,
        exposure_text="body mass index",
        outcome_text="serum urate",
        dataset_pair_strategy="top_ranked_pair",
        use_cache=True,
        persist_mr_run=True,
    )

    assert result["mr_run_id"] is not None
    detail = webui_services.mr_run_detail(tmp_path, result["mr_run_id"])
    assert detail is not None
    assert detail["run"]["relation_id"] is None
    assert detail["relation"] is None
    assert detail["run"]["config"]["input"]["source_type"] == "manual"
    assert detail["run"]["config"]["input"]["exposure"]["entity_text"] == (
        "body mass index"
    )

    app = create_app(project_root=tmp_path, start_datasette=False)

    async def request_pages():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            detail_response = await client.get(f"/mr-runs/{result['mr_run_id']}")
            assert detail_response.status_code == 200
            assert "Manual input" in detail_response.text
            assert "body mass index" in detail_response.text

            runs_response = await client.get("/runs")
            assert "manual" in runs_response.text

    asyncio.run(request_pages())


def test_webui_relation_based_mr_can_run_without_persistence(tmp_path, monkeypatch):
    relation_id = _write_relation_database(tmp_path)
    fake_client = FakeOpenGWASClient(
        {
            "Gut microbiota": [
                GWASDataset(
                    provider="opengwas",
                    provider_dataset_id="ieu-a-1",
                    trait_name="Gut microbiota",
                    population="European",
                    sample_size=1000,
                )
            ],
            "serum urate": [
                GWASDataset(
                    provider="opengwas",
                    provider_dataset_id="ieu-b-5137",
                    trait_name="serum urate",
                    population="European",
                    sample_size=440466,
                )
            ],
        }
    )
    monkeypatch.setattr(
        webui_services.OpenGWASClient,
        "from_config",
        staticmethod(lambda config, project_root: fake_client),
    )

    result = webui_services.run_mr_analysis_from_form(
        tmp_path,
        relation_id=relation_id,
        exposure_text="",
        outcome_text="",
        dataset_pair_strategy="top_ranked_pair",
        use_cache=True,
        persist_mr_run=False,
    )

    assert result["mr_run_id"] is None
    connection = sqlite3.connect(tmp_path / "data/pipeline.db")
    try:
        row = connection.execute("SELECT COUNT(*) FROM mr_runs").fetchone()
    finally:
        connection.close()
    assert row is not None
    assert row[0] == 0


def _write_config(project_root: Path) -> Path:
    config_dir = project_root / "config"
    config_dir.mkdir()
    database_path = project_root / "data/pipeline.db"
    config_dir.joinpath("default.yml").write_text(
        f"""
paths:
  database_url: sqlite:///{database_path}
  cache_dir: .cache/mr-pipeline
literature:
  max_records: 5
entity_normalization:
  gilda:
    accept_score: 0.8
""",
        encoding="utf-8",
    )
    config_dir.joinpath("local.example.yml").write_text(
        """
literature:
  email: your.email@example.com
""",
        encoding="utf-8",
    )
    return database_path


def _write_literature_database(project_root: Path) -> int:
    database_path = _write_config(project_root)
    database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(database_path)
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
                    text="Gut microbiota affects serum urate.",
                    order=1,
                    section_type="abstract",
                )
            ],
        ),
    )
    connection.close()
    return literature_id


def _write_literature_retrieval_run(
    project_root: Path,
    *,
    query: str = "gut microbiota",
    literature_ids: list[int],
) -> int:
    connection = sqlite3.connect(project_root / "data/pipeline.db")
    try:
        initialize_literature_schema(connection)
        return create_literature_retrieval_run(
            connection,
            query=query,
            max_records=len(literature_ids),
            literature_ids=literature_ids,
        )
    finally:
        connection.close()


def _write_evidence_context_database(project_root: Path) -> int:
    database_path = _write_config(project_root)
    database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    initialize_mr_schema(connection)
    initialize_evidence_context_schema(connection)
    literature_id = upsert_literature_record(
        connection,
        LiteratureRecord(
            pmid="9001",
            pmcid=None,
            doi=None,
            title="Prior MR evidence",
            available_text_level="abstract",
            source_database="pubmed",
            publication_year=2025,
        ),
    )
    mr_run_id = create_mr_run(
        connection,
        config={
            "input": {
                "source_type": "manual",
                "exposure": {"entity_text": "Body mass index"},
                "outcome": {"entity_text": "Serum urate"},
            }
        },
    )
    store_mr_results(
        connection,
        [
            MRResult(
                mr_run_id=mr_run_id,
                method_name="IVW",
                estimate=0.2,
                standard_error=0.05,
                p_value=0.01,
                snp_count=8,
            )
        ],
    )
    finish_mr_run(connection, mr_run_id, status="completed")
    check = MREvidenceContextCheck(
        mr_run_id=mr_run_id,
        status=EvidenceContextCheckStatus.COMPLETED,
        prior_mr_status=EvidenceComparisonStatus.CONSISTENT,
        rct_status=EvidenceComparisonStatus.NOT_FOUND_BY_CURRENT_SEARCH,
        source_observation_alignment=SourceObservationAlignment.UNAVAILABLE,
        interpretation_category=InterpretationCategory.SUPPORTS_EXISTING_EVIDENCE,
        interpretation_summary="The current MR agrees with prior MR evidence.",
        synthesis={
            "research_progress_summary": "Direct prior MR evidence supports the result.",
            "direct_evidence_summary": "One direct MR was found.",
            "related_evidence_summary": "No related evidence was required.",
            "evidence_gaps": "Further replication is needed.",
            "cited_literature_ids": [literature_id],
        },
    )
    create_evidence_context_check(connection, check)
    create_evidence_context_item(
        connection,
        MREvidenceContextItem(
            check_id=check.id,
            literature_id=literature_id,
            evidence_type=EvidenceType.MENDELIAN_RANDOMIZATION,
            study_direction=StudyDirection.EXPOSURE_TO_OUTCOME,
            reported_result=ReportedResult.POSITIVE_ASSOCIATION,
            relevance=EvidenceRelevance.RELEVANT,
            comparability=EvidenceComparability.COMPARABLE,
            reported_exposure="Body mass index",
            reported_outcome="Serum urate",
            exposure_match=ExposureMatch.EXACT,
            outcome_match=OutcomeMatch.EXACT,
            question_relationship=QuestionRelationship.DIRECT,
            rationale="Same exposure and outcome.",
            supporting_excerpt="Prior MR evidence",
        ),
    )
    connection.close()
    return mr_run_id


def _write_relation_database(project_root: Path) -> int:
    database_path = _write_config(project_root)
    database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    initialize_literature_schema(connection)
    initialize_extraction_schema(connection)
    initialize_mr_schema(connection)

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
                    text="Gut microbiota affects serum urate.",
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
    text_unit = TextUnit(
        literature_id=literature_id,
        section_id=section_id,
        label="Article 1: Abstract",
        text="Gut microbiota affects serum urate.",
    )
    exposure = ExtractedEntity(
        entity_text="Gut microbiota",
        start_offset=0,
        end_offset=14,
        confidence=0.9,
        text_unit=text_unit,
    )
    outcome = ExtractedEntity(
        entity_text="serum urate",
        start_offset=23,
        end_offset=34,
        confidence=0.9,
        text_unit=text_unit,
    )
    relation = ExposureOutcomeRelation(
        exposure=exposure,
        outcome=outcome,
        confidence=0.8,
        status="candidate",
    )
    run_id = create_extraction_run(connection, method_type="fake", record_count=1)
    store_extraction_results(
        connection,
        run_id,
        ExtractionResult(
            run_id=run_id,
            entities=[exposure, outcome],
            relations=[relation],
            evidence=[
                RelationEvidence(
                    relation=relation,
                    text_unit=text_unit,
                    evidence_text="Gut microbiota affects serum urate.",
                    start_offset=0,
                    end_offset=35,
                )
            ],
        ),
    )
    relation_id = connection.execute(
        "SELECT id FROM exposure_outcome_relations"
    ).fetchone()[0]
    connection.close()
    return int(relation_id)


def _write_relation_normalizations(project_root: Path, relation_id: int) -> None:
    database_path = project_root / "data/pipeline.db"
    connection = sqlite3.connect(database_path)
    try:
        row = connection.execute(
            """
            SELECT
                exposure_outcome_relations.extraction_run_id,
                exposure.id AS exposure_entity_id,
                exposure.entity_text AS exposure_text,
                outcome.id AS outcome_entity_id,
                outcome.entity_text AS outcome_text
            FROM exposure_outcome_relations
            JOIN extracted_entities AS exposure
                ON exposure.id = exposure_outcome_relations.exposure_entity_id
            JOIN extracted_entities AS outcome
                ON outcome.id = exposure_outcome_relations.outcome_entity_id
            WHERE exposure_outcome_relations.id = ?
            """,
            (relation_id,),
        ).fetchone()
        assert row is not None
        run_id = create_normalization_run(
            connection,
            extraction_run_id=row[0],
            method_type="gilda",
            normalizer_name="gilda",
            normalizer_version="test",
            entity_count=2,
        )
        text_unit = TextUnit(
            literature_id=1,
            section_id=1,
            label="Article 1: Abstract",
            text="Gut microbiota affects serum urate.",
        )
        exposure = ExtractedEntity(
            entity_text=row[2],
            start_offset=0,
            end_offset=len(row[2]),
            confidence=0.9,
            text_unit=text_unit,
            id=row[1],
        )
        outcome = ExtractedEntity(
            entity_text=row[4],
            start_offset=23,
            end_offset=23 + len(row[4]),
            confidence=0.9,
            text_unit=text_unit,
            id=row[3],
        )
        store_entity_normalizations(
            connection,
            [
                EntityNormalization(
                    entity=exposure,
                    normalizer_name="gilda",
                    normalizer_version="test",
                    matched_text="gut microbiota",
                    normalized_name="Gastrointestinal Microbiome",
                    ontology_source="MESH",
                    ontology_id="D000069196",
                    score=0.9,
                    match_status="accepted",
                ),
                EntityNormalization(
                    entity=outcome,
                    normalizer_name="gilda",
                    normalizer_version="test",
                    matched_text="serum urate",
                    normalized_name="Urate",
                    ontology_source="CHEBI",
                    ontology_id="CHEBI:27226",
                    score=0.95,
                    match_status="accepted",
                ),
            ],
            run_id,
        )
    finally:
        connection.close()


def _fake_trait_match(entity_text: str, dataset_id: str, trait_name: str) -> dict:
    return {
        "target": {
            "role": "exposure",
            "entity_text": entity_text,
            "normalized_name": None,
            "evidence_text": None,
        },
        "queries": [entity_text],
        "selected": {
            "provider_dataset_id": dataset_id,
            "trait_name": trait_name,
            "population": "European",
            "sample_size": 100000,
            "score": 105.0,
            "match_status": "candidate",
            "query": entity_text,
            "reasons": ["exact trait match"],
        },
        "selection": {
            "match_status": "selected",
            "confidence": 1.0,
            "selection_method": "ai",
            "reasoning_summary": "All matching candidates were accepted.",
            "preferred_reasoning_summary": (
                "Selected as the default dataset because it has complete metadata."
            ),
        },
        "candidates": [
            {
                "provider_dataset_id": dataset_id,
                "trait_name": trait_name,
                "population": "European",
                "sample_size": 100000,
                "score": 105.0,
                "match_status": "candidate",
                "query": entity_text,
                "reasons": ["exact trait match"],
            }
        ],
    }


def _html_input(html: str, needle: str) -> str:
    needle_index = html.index(needle)
    input_start = html.rfind("<input", 0, needle_index)
    input_end = html.index(">", needle_index)
    return html[input_start : input_end + 1]


class FakeOpenGWASClient:
    def __init__(self, results_by_query):
        self.results_by_query = results_by_query
        self.last_allowance_headers = {}

    def search_traits(
        self,
        query,
        *,
        max_results=20,
        population=None,
        use_cache=True,
    ):
        return self.results_by_query.get(query, [])[:max_results]

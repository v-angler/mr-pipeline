from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import httpx

from mr_analysis import GWASDataset, initialize_mr_schema, upsert_gwas_dataset
import webui.services as webui_services
from webui.app import create_app
from webui.services import dashboard_data, database_page_data


def test_webui_app_registers_expected_routes(tmp_path):
    _write_config(tmp_path)

    app = create_app(project_root=tmp_path, start_datasette=False)
    route_paths = {route.path for route in app.routes}

    assert "/" in route_paths
    assert "/normalization" in route_paths
    assert "/database" in route_paths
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
                "/normalization",
                "/mr-analysis",
                "/runs",
                "/relations",
                "/database",
                "/config",
            ]:
                response = await client.get(path)
                assert response.status_code == 200

    asyncio.run(request_pages())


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
                not in response.text
            )
            assert 'name="population" value="ALL"' in response.text
            assert 'list="gwas-population-options"' in response.text
            assert '<option value="ALL"></option>' in response.text
            assert '<details class="advanced-options">' in response.text
            assert "Evidence context" in response.text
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


def test_webui_mr_analysis_submit_renders_result(tmp_path, monkeypatch):
    _write_config(tmp_path)
    app = create_app(project_root=tmp_path, start_datasette=False)

    def fake_run_mr_analysis_from_form(project_root: Path, **kwargs):
        assert project_root == tmp_path
        assert kwargs["exposure_text"] == "body mass index"
        assert kwargs["outcome_text"] == "uric acid dysregulation"
        assert kwargs["dataset_pair_strategy"] == "ai_best_match"
        assert kwargs["max_candidates"] is None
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

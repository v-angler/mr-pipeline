"""HTTP routes for the local pipeline WebUI."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from . import services

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request) -> HTMLResponse:
    """Render the project dashboard."""
    return _render(
        request,
        "dashboard.html",
        services.dashboard_data(_project_root(request)),
    )


@router.get("/literature-retrieval", response_class=HTMLResponse)
async def literature_retrieval_form(
    request: Request, message: str | None = None
) -> HTMLResponse:
    """Render the literature retrieval form."""
    return _render(
        request,
        "literature_retrieval.html",
        {
            "message": message,
            "query": "",
            "max_records": 5,
            "save_to_database": True,
        },
    )


@router.post("/literature-retrieval", response_class=HTMLResponse)
async def literature_retrieval_submit(
    request: Request,
    query: str = Form(...),
    max_records: int = Form(5),
    save_to_database: bool = Form(False),
) -> HTMLResponse:
    """Run literature retrieval and render results."""
    try:
        result = services.retrieve_literature_from_form(
            _project_root(request),
            query=query,
            max_records=max_records,
            save_to_database=save_to_database,
        )
        return _render(
            request,
            "literature_retrieval.html",
            {
                "message": "Literature retrieval completed.",
                "result": result,
                "query": query,
                "max_records": max_records,
                "save_to_database": save_to_database,
            },
        )
    except Exception as error:
        return _render(
            request,
            "literature_retrieval.html",
            {
                "error": str(error),
                "query": query,
                "max_records": max_records,
                "save_to_database": save_to_database,
            },
        )


@router.get("/literature", response_class=HTMLResponse)
async def literature(
    request: Request,
    q: str = Query("", alias="q"),
    limit: int = Query(50, ge=1, le=500),
) -> HTMLResponse:
    """List stored literature records."""
    return _render(
        request,
        "literature.html",
        {
            "query": q,
            "limit": limit,
            "records": services.list_literature_records(
                _project_root(request), query=q, limit=limit
            ),
        },
    )


@router.get("/literature/{record_id}", response_class=HTMLResponse)
async def literature_detail(request: Request, record_id: int) -> HTMLResponse:
    """Render one literature record."""
    detail = services.literature_record_detail(_project_root(request), record_id)
    return _render(
        request,
        "literature_detail.html",
        {
            "detail": detail,
            "record_id": record_id,
        },
    )


@router.get("/extraction", response_class=HTMLResponse)
async def extraction_form(
    request: Request,
    literature_id: int | None = Query(None),
    literature_retrieval_run_id: int | None = Query(None),
    message: str | None = None,
) -> HTMLResponse:
    """Render persisted database extraction controls."""
    extra: dict[str, Any] = {
        "message": message,
        "literature_retrieval_run_id": literature_retrieval_run_id,
    }
    if literature_id is not None:
        source = services.literature_extraction_source(
            _project_root(request), literature_id
        )
        if source is None:
            extra["error"] = f"Literature record {literature_id} not found."
        else:
            extra.update(
                {
                    "literature_source": source,
                }
            )
            if message is None:
                extra["message"] = (
                    f"Ready to run persisted extraction over "
                    f"{source['text_section_count']} sections from Literature {literature_id}."
                )
    return _render_extraction(request, extra)


@router.get("/extraction/database", response_class=HTMLResponse)
async def extraction_database_form(
    request: Request,
    literature_id: int | None = Query(None),
    literature_retrieval_run_id: int | None = Query(None),
    message: str | None = None,
) -> HTMLResponse:
    """Render persisted database extraction controls."""
    return await extraction_form(
        request,
        literature_id=literature_id,
        literature_retrieval_run_id=literature_retrieval_run_id,
        message=message,
    )


@router.get("/extraction/plain-text", response_class=HTMLResponse)
async def extraction_plain_text_form(
    request: Request,
    message: str | None = None,
) -> HTMLResponse:
    """Render transient plain-text extraction preview controls."""
    return _render_plain_text_extraction(request, {"message": message})


@router.post("/extraction/plain-text", response_class=HTMLResponse)
async def extraction_plain_text_submit(
    request: Request,
    plain_text: str = Form(...),
    method_type: str = Form("rule_based"),
    min_confidence: float = Form(0.5),
    use_default_terms: bool = Form(False),
    exposure_terms: str = Form(""),
    outcome_terms: str = Form(""),
) -> HTMLResponse:
    """Run transient extraction against pasted text."""
    try:
        result = services.run_plain_text_extraction(
            _project_root(request),
            plain_text=plain_text,
            method_type=method_type,
            min_confidence=min_confidence,
            use_default_terms=use_default_terms,
            exposure_terms=exposure_terms,
            outcome_terms=outcome_terms,
        )
        return _render_plain_text_extraction(
            request,
            {
                "message": "Plain text extraction completed.",
                "plain_text_result": result,
                "plain_text": plain_text,
                "method_type": method_type,
                "min_confidence": min_confidence,
                "use_default_terms": use_default_terms,
                "exposure_terms": exposure_terms,
                "outcome_terms": outcome_terms,
            },
        )
    except Exception as error:
        return _render_plain_text_extraction(
            request,
            {
                "error": str(error),
                "plain_text": plain_text,
                "method_type": method_type,
                "min_confidence": min_confidence,
                "use_default_terms": use_default_terms,
                "exposure_terms": exposure_terms,
                "outcome_terms": outcome_terms,
            },
        )


@router.post("/extraction/database")
async def extraction_database_submit(
    request: Request,
    literature_id: int | None = Form(None),
    literature_retrieval_run_id: str = Form(""),
    method_type: str = Form("rule_based"),
    min_confidence: float = Form(0.5),
    use_default_terms: bool = Form(False),
    exposure_terms: str = Form(""),
    outcome_terms: str = Form(""),
    normalize_entities: bool = Form(False),
    normalization_method_type: str = Form("noop"),
    normalization_max_workers: int = Form(16),
) -> RedirectResponse:
    """Run persisted extraction against stored sections."""
    parsed_literature_retrieval_run_id = _optional_int_form(
        literature_retrieval_run_id
    )
    try:
        result = services.run_database_extraction(
            _project_root(request),
            method_type=method_type,
            min_confidence=min_confidence,
            use_default_terms=use_default_terms,
            exposure_terms=exposure_terms,
            outcome_terms=outcome_terms,
            normalize_entities=normalize_entities,
            normalization_method_type=normalization_method_type,
            normalization_max_workers=normalization_max_workers,
            literature_id=literature_id,
            literature_retrieval_run_id=parsed_literature_retrieval_run_id,
        )
        message = (
            f"Extraction run {result['run_id']} completed with "
            f"{result['relation_count']} relations."
        )
        return _redirect("/runs", message=message)
    except Exception as error:
        if literature_id is not None:
            target = f"/extraction/database?literature_id={literature_id}"
        elif parsed_literature_retrieval_run_id is not None:
            target = (
                "/extraction/database?"
                f"literature_retrieval_run_id={parsed_literature_retrieval_run_id}"
            )
        else:
            target = "/extraction/database"
        return _redirect(target, error=str(error))


@router.get("/normalization", response_class=HTMLResponse)
async def normalization(
    request: Request,
    normalization_run_id: int | None = Query(None),
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render normalization controls."""
    return _render_normalization(
        request,
        normalization_run_id=normalization_run_id,
        extra={"message": message, "error": error},
    )


@router.post("/normalization/run")
async def normalization_run_submit(
    request: Request,
    extraction_run_id: int = Form(...),
    method_type: str = Form("noop"),
    normalization_max_workers: int = Form(16),
) -> RedirectResponse:
    """Run entity normalization for an extraction run."""
    try:
        result = services.run_entity_normalization(
            _project_root(request),
            extraction_run_id=extraction_run_id,
            method_type=method_type,
            max_workers=normalization_max_workers,
        )
        message = (
            f"Normalization completed for extraction run {result['extraction_run_id']} "
            f"with {result['normalization_count']} results."
        )
        return _redirect("/normalization", message=message)
    except Exception as error:
        return _redirect("/normalization", error=str(error))


@router.get("/mr-analysis", response_class=HTMLResponse)
async def mr_analysis_form(
    request: Request,
    relation_id: int | None = Query(None),
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render MR analysis controls."""
    return _render_mr_analysis(
        request,
        relation_id=relation_id,
        extra={"message": message, "error": error},
    )


@router.post("/mr-analysis/run", response_class=HTMLResponse)
async def mr_analysis_submit(
    request: Request,
    relation_id: str = Form(""),
    exposure_text: str = Form(...),
    outcome_text: str = Form(...),
    exposure_normalized_name: str = Form(""),
    outcome_normalized_name: str = Form(""),
    evidence_text: str = Form(""),
    dataset_pair_strategy: str = Form("ai_best_match"),
    population: str = Form(""),
    max_generated_queries: str = Form(""),
    max_refinement_rounds: str = Form(""),
    max_candidates: str = Form(""),
    max_results_per_query: str = Form(""),
    use_cache: bool = Form(False),
    persist_mr_run: bool = Form(False),
    run_methods: bool = Form(False),
) -> HTMLResponse:
    """Run transient MR analysis and render the result summary."""
    parsed_relation_id = _optional_int_form(relation_id)
    form_values = {
        "relation_id": parsed_relation_id,
        "exposure_text": exposure_text,
        "outcome_text": outcome_text,
        "exposure_normalized_name": exposure_normalized_name,
        "outcome_normalized_name": outcome_normalized_name,
        "evidence_text": evidence_text,
        "dataset_pair_strategy": dataset_pair_strategy,
        "population": population,
        "max_generated_queries": max_generated_queries,
        "max_refinement_rounds": max_refinement_rounds,
        "max_candidates": max_candidates,
        "max_results_per_query": max_results_per_query,
        "use_cache": use_cache,
        "persist_mr_run": persist_mr_run,
        "run_methods": run_methods,
    }
    try:
        result = services.run_mr_analysis_from_form(
            _project_root(request),
            relation_id=parsed_relation_id,
            exposure_text=exposure_text,
            outcome_text=outcome_text,
            exposure_normalized_name=exposure_normalized_name,
            outcome_normalized_name=outcome_normalized_name,
            evidence_text=evidence_text,
            dataset_pair_strategy=dataset_pair_strategy,
            population=population,
            max_generated_queries=_optional_int_form(max_generated_queries),
            max_refinement_rounds=_optional_int_form(max_refinement_rounds),
            max_candidates=_optional_int_form(max_candidates),
            max_results_per_query=_optional_int_form(max_results_per_query),
            use_cache=use_cache,
            persist_mr_run=persist_mr_run,
            run_methods=run_methods,
        )
        return _render_mr_analysis(
            request,
            relation_id=parsed_relation_id,
            extra={
                "message": "MR analysis completed.",
                "mr_result": result,
                **form_values,
            },
        )
    except Exception as error:
        return _render_mr_analysis(
            request,
            relation_id=parsed_relation_id,
            extra={
                "error": str(error),
                **form_values,
            },
        )


@router.get("/mr-runs/{run_id}", response_class=HTMLResponse)
async def mr_run_detail(
    request: Request,
    run_id: int,
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render one persisted MR run."""
    detail = services.mr_run_detail(_project_root(request), run_id)
    return _render(
        request,
        "mr_run_detail.html",
        {
            "detail": detail,
            "run_id": run_id,
            "message": message,
            "error": error,
        },
    )


@router.post("/mr-runs/{run_id}/evidence-context")
async def mr_evidence_context_submit(
    request: Request,
    run_id: int,
) -> RedirectResponse:
    """Start one evidence-context check and return to the MR detail page."""
    try:
        root = _project_root(request)
        result = services.start_mr_evidence_context(root, run_id)
        if result["started"]:
            services.enqueue_workflow_job(
                root,
                "evidence_context_single",
                {"check_id": result["check_id"]},
            )
        return _redirect(
            f"/mr-runs/{run_id}",
            message=(
                f"Evidence context check #{result['check_id']} "
                f"{'started' if result['started'] else 'is already running'}."
            ),
        )
    except Exception as error:
        return _redirect(f"/mr-runs/{run_id}", error=str(error))


@router.post("/mr-runs/{run_id}/reports")
async def mr_report_generate(request: Request, run_id: int) -> RedirectResponse:
    """Generate a reproducible report bundle for one completed MR run."""
    try:
        result = services.generate_mr_report(_project_root(request), run_id)
        return _redirect(
            f"/mr-runs/{run_id}",
            message=f"Report #{result['id']} is ready.",
        )
    except Exception as error:
        return _redirect(f"/mr-runs/{run_id}", error=str(error))


@router.get("/mr-runs/{run_id}/reports")
async def mr_reports_index(request: Request, run_id: int) -> RedirectResponse:
    """Return to the MR detail page where report versions are listed."""
    return _redirect(f"/mr-runs/{run_id}")


@router.get("/mr-runs/{run_id}/reports/{report_id}/download")
async def mr_report_download(
    request: Request,
    run_id: int,
    report_id: int,
) -> FileResponse:
    """Download one immutable report bundle."""
    archive = services.mr_report_download_path(
        _project_root(request),
        run_id,
        report_id,
    )
    return FileResponse(
        archive,
        media_type="application/zip",
        filename=f"mr-run-{run_id}-report-{report_id}.zip",
    )


@router.get("/runs", response_class=HTMLResponse)
async def runs(
    request: Request,
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render run history."""
    root = _project_root(request)
    services.cleanup_stale_running_records(root)
    return _render(
        request,
        "runs.html",
        {
            "message": message,
            "error": error,
            "extraction_runs": services.list_extraction_runs(root, limit=100),
            "normalization_runs": services.list_normalization_runs(root, limit=100),
            "mr_runs": services.list_mr_runs(root, limit=100),
        },
    )


@router.get("/relations", response_class=HTMLResponse)
async def relations(
    request: Request,
    extraction_run_id: int | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> HTMLResponse:
    """Render persisted exposure-outcome relations."""
    root = _project_root(request)
    return _render(
        request,
        "relations.html",
        {
            "extraction_run_id": extraction_run_id,
            "limit": limit,
            "extraction_runs": services.list_extraction_runs(root, limit=100),
            "relations": services.list_relations(
                root, extraction_run_id=extraction_run_id, limit=limit
            ),
        },
    )


@router.get("/mr-batch", response_class=HTMLResponse)
async def mr_batch_form(
    request: Request,
    extraction_run_id: int | None = Query(None),
    limit: int = Query(services.DEFAULT_MR_BATCH_RELATION_LIMIT, ge=0, le=500),
    max_workers: int = Query(services.DEFAULT_MR_BATCH_WORKERS, ge=1, le=32),
    allow_unnormalized_relations: bool = Query(
        services.DEFAULT_ALLOW_UNNORMALIZED_RELATIONS
    ),
    skip_existing_mr_runs: bool = Query(services.DEFAULT_SKIP_EXISTING_MR_RUNS),
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render MR batch controls."""
    return _render_mr_batch(
        request,
        extraction_run_id=extraction_run_id,
        limit=limit,
        max_workers=max_workers,
        allow_unnormalized_relations=allow_unnormalized_relations,
        skip_existing_mr_runs=skip_existing_mr_runs,
        extra={"message": message, "error": error},
    )


@router.post("/mr-batch/run", response_class=HTMLResponse)
async def mr_batch_submit(
    request: Request,
    extraction_run_id: str = Form(""),
    limit: int = Form(services.DEFAULT_MR_BATCH_RELATION_LIMIT),
    dataset_pair_strategy: str = Form("ai_best_match"),
    population: str = Form(""),
    max_generated_queries: str = Form(""),
    max_refinement_rounds: str = Form(""),
    max_candidates: str = Form("0"),
    max_results_per_query: str = Form(""),
    max_workers: int = Form(services.DEFAULT_MR_BATCH_WORKERS),
    allow_unnormalized_relations: bool = Form(
        services.DEFAULT_ALLOW_UNNORMALIZED_RELATIONS
    ),
    rerun_existing_mr_runs: bool = Form(False),
    use_cache: bool = Form(False),
    run_methods: bool = Form(False),
) -> HTMLResponse:
    """Run MR analysis for MR-ready relations in the current scope."""
    parsed_extraction_run_id = _optional_int_form(extraction_run_id)
    skip_existing_mr_runs = not rerun_existing_mr_runs
    form_values = {
        "dataset_pair_strategy": dataset_pair_strategy,
        "population": population,
        "max_generated_queries": max_generated_queries,
        "max_refinement_rounds": max_refinement_rounds,
        "max_candidates": max_candidates,
        "max_results_per_query": max_results_per_query,
        "skip_existing_mr_runs": skip_existing_mr_runs,
        "use_cache": use_cache,
        "run_methods": run_methods,
    }
    try:
        batch_result = services.run_mr_batch_from_relations(
            _project_root(request),
            extraction_run_id=parsed_extraction_run_id,
            limit=limit,
            dataset_pair_strategy=dataset_pair_strategy,
            population=population,
            max_generated_queries=_optional_int_form(max_generated_queries),
            max_refinement_rounds=_optional_int_form(max_refinement_rounds),
            max_candidates=_optional_int_form(max_candidates),
            max_results_per_query=_optional_int_form(max_results_per_query),
            allow_unnormalized_relations=allow_unnormalized_relations,
            use_cache=use_cache,
            run_methods=run_methods,
            max_workers=max_workers,
            skip_existing_mr_runs=skip_existing_mr_runs,
        )
        message = (
            "MR batch completed: "
            f"{batch_result['success_count']} succeeded, "
            f"{batch_result['failed_count']} failed, "
            f"{batch_result['skipped_count']} skipped."
        )
        return _render_mr_batch(
            request,
            extraction_run_id=parsed_extraction_run_id,
            limit=limit,
            max_workers=max_workers,
            allow_unnormalized_relations=allow_unnormalized_relations,
            skip_existing_mr_runs=skip_existing_mr_runs,
            extra={
                "message": message,
                "batch_result": batch_result,
                **form_values,
            },
        )
    except Exception as error:
        return _render_mr_batch(
            request,
            extraction_run_id=parsed_extraction_run_id,
            limit=limit,
            max_workers=max_workers,
            allow_unnormalized_relations=allow_unnormalized_relations,
            skip_existing_mr_runs=skip_existing_mr_runs,
            extra={
                "error": str(error),
                **form_values,
            },
        )


@router.get("/evidence-context-batch", response_class=HTMLResponse)
async def evidence_context_batch_form(
    request: Request,
    mr_batch_run_id: int | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    max_workers: int = Query(
        services.DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS,
        ge=1,
        le=services.MAX_EVIDENCE_CONTEXT_BATCH_WORKERS,
    ),
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render Evidence Context batch controls."""
    return _render_evidence_context_batch(
        request,
        mr_batch_run_id=mr_batch_run_id,
        limit=limit,
        max_workers=max_workers,
        extra={"message": message, "error": error},
    )


@router.post("/evidence-context-batch/run")
async def evidence_context_batch_submit(
    request: Request,
    mr_batch_run_id: str = Form(""),
    limit: int = Form(50),
    max_workers: int = Form(services.DEFAULT_EVIDENCE_CONTEXT_BATCH_WORKERS),
) -> RedirectResponse:
    """Queue Evidence Context checks for completed MR runs."""
    parsed_mr_batch_run_id = _optional_int_form(mr_batch_run_id)
    try:
        root = _project_root(request)
        result = services.start_mr_evidence_context_batch(
            root,
            mr_batch_run_id=parsed_mr_batch_run_id,
            limit=limit,
            max_workers=max_workers,
        )
        if result["check_ids"]:
            services.enqueue_workflow_job(
                root,
                "evidence_context_batch",
                {
                    "check_ids": result["check_ids"],
                    "max_workers": result["max_workers"],
                },
            )
        return _redirect(
            "/evidence-context-batch",
            mr_batch_run_id=result["mr_batch_run_id"],
            limit=limit,
            max_workers=result["max_workers"],
            message=f"Queued {result['queued_count']} evidence-context checks.",
        )
    except Exception as error:
        return _redirect(
            "/evidence-context-batch",
            mr_batch_run_id=parsed_mr_batch_run_id,
            limit=limit,
            max_workers=max_workers,
            error=str(error),
        )


@router.get("/pipeline-runs", response_class=HTMLResponse)
async def pipeline_runs(
    request: Request,
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render full-pipeline run controls."""
    return _render(
        request,
        "pipeline_runs.html",
        {
            **services.pipeline_runs_page_data(_project_root(request)),
            "message": message,
            "error": error,
        },
    )


@router.post("/pipeline-runs/run")
async def pipeline_run_submit(
    request: Request,
    literature_query: str = Form(...),
    literature_max_records: int = Form(
        services.DEFAULT_PIPELINE_LITERATURE_MAX_RECORDS
    ),
    extraction_method_type: str = Form("rule_based"),
    extraction_min_confidence: float = Form(0.5),
    extraction_use_default_terms: bool = Form(False),
    extraction_exposure_terms: str = Form(""),
    extraction_outcome_terms: str = Form(""),
    normalize_entities: bool = Form(False),
    normalization_method_type: str = Form("ai_gilda"),
    normalization_max_workers: int = Form(16),
    mr_limit: int = Form(services.DEFAULT_PIPELINE_MR_LIMIT),
    allow_unnormalized_relations: bool = Form(
        services.DEFAULT_ALLOW_UNNORMALIZED_RELATIONS
    ),
    dataset_pair_strategy: str = Form("ai_best_match"),
    population: str = Form(""),
    max_generated_queries: str = Form(""),
    max_refinement_rounds: str = Form(""),
    max_candidates: str = Form(str(services.DEFAULT_PIPELINE_MAX_CANDIDATES)),
    max_results_per_query: str = Form(
        str(services.DEFAULT_PIPELINE_MAX_RESULTS_PER_QUERY)
    ),
    use_cache: bool = Form(False),
    run_methods: bool = Form(False),
    run_evidence_context: bool = Form(False),
    evidence_context_limit: int = Form(
        services.DEFAULT_PIPELINE_EVIDENCE_CONTEXT_LIMIT
    ),
) -> RedirectResponse:
    """Create a full-pipeline run and queue background execution."""
    try:
        root = _project_root(request)
        result = services.start_full_pipeline_run(
            root,
            literature_query=literature_query,
            literature_max_records=literature_max_records,
            extraction_method_type=extraction_method_type,
            extraction_min_confidence=extraction_min_confidence,
            extraction_use_default_terms=extraction_use_default_terms,
            extraction_exposure_terms=extraction_exposure_terms,
            extraction_outcome_terms=extraction_outcome_terms,
            normalize_entities=normalize_entities,
            normalization_method_type=normalization_method_type,
            normalization_max_workers=normalization_max_workers,
            mr_limit=mr_limit,
            allow_unnormalized_relations=allow_unnormalized_relations,
            dataset_pair_strategy=dataset_pair_strategy,
            population=population,
            max_generated_queries=_optional_int_form(max_generated_queries),
            max_refinement_rounds=_optional_int_form(max_refinement_rounds),
            max_candidates=_optional_int_form(max_candidates),
            max_results_per_query=_optional_int_form(max_results_per_query),
            use_cache=use_cache,
            run_methods=run_methods,
            run_evidence_context=run_evidence_context,
            evidence_context_limit=evidence_context_limit,
        )
        pipeline_run_id = int(result["pipeline_run_id"])
        services.enqueue_workflow_job(
            root,
            "full_pipeline",
            {"pipeline_run_id": pipeline_run_id},
        )
        return _redirect(
            f"/pipeline-runs/{pipeline_run_id}",
            message=f"Full pipeline run #{pipeline_run_id} started.",
        )
    except Exception as error:
        return _redirect("/pipeline-runs", error=str(error))


@router.get("/pipeline-runs/{pipeline_run_id}", response_class=HTMLResponse)
async def pipeline_run_detail(
    request: Request,
    pipeline_run_id: int,
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render one full-pipeline run and its stage history."""
    return _render(
        request,
        "pipeline_run_detail.html",
        {
            "detail": services.full_pipeline_run_detail(
                _project_root(request),
                pipeline_run_id,
            ),
            "pipeline_run_id": pipeline_run_id,
            "message": message,
            "error": error,
        },
    )


@router.get("/database", response_class=HTMLResponse)
async def database(request: Request) -> HTMLResponse:
    """Render embedded Datasette with an external fallback link."""
    request.app.state.datasette_status = request.app.state.ensure_datasette()
    return _render(
        request,
        "database.html",
        {
            **services.database_page_data(_project_root(request)),
            "datasette_status": request.app.state.datasette_status,
        },
    )


@router.get("/jobs", response_class=HTMLResponse)
async def workflow_jobs(request: Request) -> HTMLResponse:
    """List persisted local background jobs."""
    return _render(
        request,
        "jobs.html",
        services.workflow_jobs_page_data(_project_root(request)),
    )


@router.post("/jobs/{job_id}/cancel")
async def workflow_job_cancel(request: Request, job_id: int) -> RedirectResponse:
    """Request cooperative cancellation for queued or running work."""
    cancelled = services.cancel_workflow_job(_project_root(request), job_id)
    return _redirect(
        "/jobs",
        message=(
            f"Cancellation requested for job #{job_id}."
            if cancelled
            else f"Job #{job_id} is already terminal or does not exist."
        ),
    )


@router.get("/config", response_class=HTMLResponse)
async def config(request: Request) -> HTMLResponse:
    """Render masked merged configuration."""
    return _render(
        request,
        "config.html",
        services.config_page_data(_project_root(request)),
    )


def _render_extraction(
    request: Request, extra: dict[str, Any] | None = None
) -> HTMLResponse:
    root = _project_root(request)
    runtime_config = services.load_runtime_config(root)
    context = {
        "recent_extraction_runs": services.list_extraction_runs(root, limit=10),
        "plain_text": "",
        "method_type": "rule_based",
        "min_confidence": 0.5,
        "use_default_terms": True,
        "exposure_terms": "",
        "outcome_terms": "",
        "normalization_max_workers": _ai_gilda_max_workers(runtime_config),
        "literature_retrieval_run_id": None,
        "literature_retrieval_runs": services.list_literature_retrieval_runs(
            root,
            limit=50,
        ),
    }
    if extra:
        context.update(extra)
    return _render(request, "extraction.html", context)


def _render_plain_text_extraction(
    request: Request, extra: dict[str, Any] | None = None
) -> HTMLResponse:
    context = {
        "plain_text": "",
        "method_type": "rule_based",
        "min_confidence": 0.5,
        "use_default_terms": True,
        "exposure_terms": "",
        "outcome_terms": "",
    }
    if extra:
        context.update(extra)
    return _render(request, "extraction_plain_text.html", context)


def _render_normalization(
    request: Request,
    *,
    normalization_run_id: int | None,
    extra: dict[str, Any] | None = None,
) -> HTMLResponse:
    root = _project_root(request)
    context = services.normalization_page_data(
        root,
        normalization_run_id=normalization_run_id,
    )
    context["normalization_max_workers"] = _ai_gilda_max_workers(
        services.load_runtime_config(root)
    )
    if extra:
        context.update(extra)
    return _render(request, "normalization.html", context)


def _render_mr_analysis(
    request: Request,
    relation_id: int | None = None,
    extra: dict[str, Any] | None = None,
) -> HTMLResponse:
    root = _project_root(request)
    runtime_config = services.load_runtime_config(root)
    relation_context = services.mr_analysis_page_data(root, relation_id=relation_id)
    context = {
        "exposure_text": "",
        "outcome_text": "",
        "exposure_normalized_name": "",
        "outcome_normalized_name": "",
        "evidence_text": "",
        "dataset_pair_strategy": runtime_config.get("mr", {}).get(
            "dataset_pair_strategy", "ai_best_match"
        ),
        "dataset_pair_strategy_options": services.MR_DATASET_PAIR_STRATEGY_OPTIONS,
        "population": "ALL",
        "population_options": services.list_gwas_population_options(root),
        "max_generated_queries": runtime_config.get("gwas", {})
        .get("trait_search", {})
        .get("max_generated_queries", 5),
        "max_refinement_rounds": runtime_config.get("gwas", {})
        .get("trait_search", {})
        .get("max_refinement_rounds", 3),
        "max_candidates": services.DEFAULT_PIPELINE_MAX_CANDIDATES,
        "max_results_per_query": services.DEFAULT_PIPELINE_MAX_RESULTS_PER_QUERY,
        "use_cache": True,
        "persist_mr_run": relation_id is not None,
        "run_methods": True,
    }
    context.update(relation_context)
    if extra:
        context.update(extra)
    return _render(request, "mr_analysis.html", context)


def _render_mr_batch(
    request: Request,
    *,
    extraction_run_id: int | None,
    limit: int,
    max_workers: int,
    allow_unnormalized_relations: bool = services.DEFAULT_ALLOW_UNNORMALIZED_RELATIONS,
    skip_existing_mr_runs: bool = services.DEFAULT_SKIP_EXISTING_MR_RUNS,
    extra: dict[str, Any] | None = None,
) -> HTMLResponse:
    root = _project_root(request)
    runtime_config = services.load_runtime_config(root)
    context = {
        "extraction_run_id": extraction_run_id,
        "limit": limit,
        "max_workers": max_workers,
        "allow_unnormalized_relations": allow_unnormalized_relations,
        "skip_existing_mr_runs": skip_existing_mr_runs,
        "extraction_runs": services.list_extraction_runs(root, limit=100),
        "dataset_pair_strategy": runtime_config.get("mr", {}).get(
            "dataset_pair_strategy", "ai_best_match"
        ),
        "dataset_pair_strategy_options": services.MR_DATASET_PAIR_STRATEGY_OPTIONS,
        "population": "ALL",
        "population_options": services.list_gwas_population_options(root),
        "max_generated_queries": runtime_config.get("gwas", {})
        .get("trait_search", {})
        .get("max_generated_queries", 5),
        "max_refinement_rounds": runtime_config.get("gwas", {})
        .get("trait_search", {})
        .get("max_refinement_rounds", 3),
        "max_candidates": 0,
        "max_results_per_query": services.DEFAULT_PIPELINE_MAX_RESULTS_PER_QUERY,
        "use_cache": True,
        "run_methods": False,
        "relations": services.list_relations(
            root,
            extraction_run_id=extraction_run_id,
            limit=limit,
            allow_unnormalized_relations=allow_unnormalized_relations,
        ),
    }
    if extra:
        context.update(extra)
    return _render(request, "mr_batch.html", context)


def _render_evidence_context_batch(
    request: Request,
    *,
    mr_batch_run_id: int | None,
    limit: int,
    max_workers: int,
    extra: dict[str, Any] | None = None,
) -> HTMLResponse:
    root = _project_root(request)
    context = services.evidence_context_batch_page_data(
        root,
        mr_batch_run_id=mr_batch_run_id,
        limit=limit,
        max_workers=max_workers,
    )
    if extra:
        context.update(extra)
    return _render(request, "evidence_context_batch.html", context)


def _render(
    request: Request, template_name: str, context: dict[str, Any]
) -> HTMLResponse:
    template_context = {
        "request": request,
        "current_path": request.url.path,
        "nav_groups": [
            {
                "label": "Dashboard",
                "href": "/",
                "children": [],
            },
            {
                "label": "Workflows",
                "href": None,
                "children": [
                    ("/literature-retrieval", "Literature Retrieval"),
                    ("/extraction", "Database Extraction"),
                    ("/extraction/plain-text", "Plain Text Preview"),
                    ("/normalization", "Normalization"),
                    ("/mr-analysis", "MR Analysis"),
                    ("/mr-batch", "MR Batch"),
                    ("/evidence-context-batch", "Evidence Context Batch"),
                    ("/pipeline-runs", "Full Pipeline"),
                    ("/jobs", "Background Jobs"),
                ],
            },
            {
                "label": "Data",
                "href": None,
                "children": [
                    ("/database", "Datasette"),
                    ("/literature", "Literature"),
                    ("/runs", "Runs"),
                    ("/relations", "Relations"),
                ],
            },
            {
                "label": "Config",
                "href": "/config",
                "children": [],
            },
        ],
        **context,
    }
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=template_name,
        context=template_context,
    )


def _project_root(request: Request) -> Path:
    return request.app.state.project_root


def _redirect(path: str, **params: Any) -> RedirectResponse:
    cleaned = {key: value for key, value in params.items() if value is not None}
    suffix = f"?{urlencode(cleaned)}" if cleaned else ""
    return RedirectResponse(f"{path}{suffix}", status_code=303)


def _optional_int_form(value: str) -> int | None:
    cleaned = value.strip()
    return int(cleaned) if cleaned else None


def _ai_gilda_max_workers(config: dict[str, Any]) -> int:
    try:
        return int(
            config.get("entity_normalization", {})
            .get("ai_gilda", {})
            .get("max_workers", 16)
        )
    except (TypeError, ValueError):
        return 16

"""HTTP routes for the local pipeline WebUI."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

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
async def extraction_form(request: Request, message: str | None = None) -> HTMLResponse:
    """Render extraction controls."""
    return _render_extraction(request, {"message": message})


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
            plain_text=plain_text,
            method_type=method_type,
            min_confidence=min_confidence,
            use_default_terms=use_default_terms,
            exposure_terms=exposure_terms,
            outcome_terms=outcome_terms,
        )
        return _render_extraction(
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
        return _render_extraction(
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
    method_type: str = Form("rule_based"),
    min_confidence: float = Form(0.5),
    use_default_terms: bool = Form(False),
    exposure_terms: str = Form(""),
    outcome_terms: str = Form(""),
    normalize_entities: bool = Form(False),
    normalization_method_type: str = Form("noop"),
) -> RedirectResponse:
    """Run persisted extraction against stored sections."""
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
        )
        message = (
            f"Extraction run {result['run_id']} completed with "
            f"{result['relation_count']} relations."
        )
        return _redirect("/runs", message=message)
    except Exception as error:
        return _redirect("/extraction", error=str(error))


@router.get("/normalization", response_class=HTMLResponse)
async def normalization(
    request: Request,
    normalization_run_id: int | None = Query(None),
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render normalization controls and review queue."""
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
) -> RedirectResponse:
    """Run entity normalization for an extraction run."""
    try:
        result = services.run_entity_normalization(
            _project_root(request),
            extraction_run_id=extraction_run_id,
            method_type=method_type,
        )
        message = (
            f"Normalization completed for extraction run {result['extraction_run_id']} "
            f"with {result['normalization_count']} results."
        )
        return _redirect("/normalization", message=message)
    except Exception as error:
        return _redirect("/normalization", error=str(error))


@router.post(
    "/normalization/review/{entity_normalization_id}", response_class=HTMLResponse
)
async def normalization_review_submit(
    request: Request,
    entity_normalization_id: int,
    normalization_run_id: int = Form(...),
    review_status: str = Form(...),
    review_note: str = Form(""),
    reviewer: str = Form(""),
) -> Any:
    """Save a review decision and return the next review item."""
    try:
        services.save_normalization_review(
            _project_root(request),
            entity_normalization_id=entity_normalization_id,
            review_status=review_status,
            review_note=review_note,
            reviewer=reviewer,
        )
    except Exception as error:
        if _is_htmx(request):
            return _render(
                request,
                "partials/normalization_card.html",
                {
                    "error": str(error),
                    "review_item": services.next_normalization_review_item(
                        _project_root(request),
                        normalization_run_id,
                    ),
                    "review_statuses": services.REVIEW_STATUSES,
                    "selected_normalization_run_id": normalization_run_id,
                },
            )
        return _redirect(
            "/normalization",
            normalization_run_id=normalization_run_id,
            error=str(error),
        )

    if _is_htmx(request):
        return _render(
            request,
            "partials/normalization_card.html",
            {
                "message": "Review saved.",
                "review_item": services.next_normalization_review_item(
                    _project_root(request),
                    normalization_run_id,
                ),
                "review_statuses": services.REVIEW_STATUSES,
                "selected_normalization_run_id": normalization_run_id,
            },
        )
    return _redirect(
        "/normalization",
        normalization_run_id=normalization_run_id,
        message="Review saved.",
    )


@router.get("/runs", response_class=HTMLResponse)
async def runs(
    request: Request,
    message: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    """Render run history."""
    root = _project_root(request)
    return _render(
        request,
        "runs.html",
        {
            "message": message,
            "error": error,
            "extraction_runs": services.list_extraction_runs(root, limit=100),
            "normalization_runs": services.list_normalization_runs(root, limit=100),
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
    context = {
        "recent_extraction_runs": services.list_extraction_runs(root, limit=10),
        "plain_text": "",
        "method_type": "rule_based",
        "min_confidence": 0.5,
        "use_default_terms": True,
        "exposure_terms": "",
        "outcome_terms": "",
    }
    if extra:
        context.update(extra)
    return _render(request, "extraction.html", context)


def _render_normalization(
    request: Request,
    *,
    normalization_run_id: int | None,
    extra: dict[str, Any] | None = None,
) -> HTMLResponse:
    context = services.normalization_page_data(
        _project_root(request),
        normalization_run_id=normalization_run_id,
    )
    if extra:
        context.update(extra)
    return _render(request, "normalization.html", context)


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
                    ("/extraction", "Extraction"),
                    ("/normalization", "Normalization"),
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


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"

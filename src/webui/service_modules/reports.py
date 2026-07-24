"""Immutable MR report service operations."""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable

from mr_analysis import initialize_mr_schema
from reporting import (
    create_report_artifact,
    generate_report_bundle,
    initialize_reporting_schema,
    load_report_artifact,
)

ConnectionFactory = Callable[[], AbstractContextManager[sqlite3.Connection]]


def generate(
    *,
    project_root: Path,
    run_id: int,
    detail: dict[str, Any] | None,
    config: dict[str, Any],
    connection_factory: ConnectionFactory,
) -> dict[str, Any]:
    """Generate and persist one immutable MR report bundle."""
    if detail is None:
        raise ValueError(f"MR run {run_id} does not exist.")
    reports_dir = Path(config.get("paths", {}).get("reports_dir", "reports"))
    if not reports_dir.is_absolute():
        reports_dir = project_root / reports_dir
    manifest = generate_report_bundle(detail, reports_root=reports_dir)
    bundle_path = reports_dir / "mr_runs" / str(run_id) / manifest["content_hash"]
    with connection_factory() as connection:
        initialize_mr_schema(connection)
        initialize_reporting_schema(connection)
        artifact_id = create_report_artifact(
            connection,
            mr_run_id=run_id,
            content_hash=manifest["content_hash"],
            relative_path=str(bundle_path.relative_to(project_root)),
            manifest=manifest,
        )
    return {"id": artifact_id, **manifest}


def download_path(
    *,
    project_root: Path,
    run_id: int,
    report_id: int,
    connection_factory: ConnectionFactory,
) -> Path:
    """Resolve an archive while keeping it inside the project root."""
    with connection_factory() as connection:
        initialize_reporting_schema(connection)
        artifact = load_report_artifact(connection, report_id)
    if artifact is None or artifact["mr_run_id"] != run_id:
        raise ValueError("Report artifact not found.")
    bundle = (project_root / artifact["relative_path"]).resolve()
    root = project_root.resolve()
    if root not in bundle.parents:
        raise ValueError("Invalid report artifact path.")
    archive = bundle / "report_bundle.zip"
    if not archive.is_file():
        raise ValueError("Report archive is missing.")
    return archive

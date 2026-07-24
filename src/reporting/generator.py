"""Generate immutable HTML/CSV/plot report bundles from one MR run."""

from __future__ import annotations

import csv
import hashlib
import html
import importlib.metadata
import json
import platform
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt  # noqa: E402


def generate_report_bundle(
    detail: dict[str, Any],
    *,
    reports_root: Path,
) -> dict[str, Any]:
    """Generate or reuse a content-addressed report bundle."""
    run_id = int(detail["run"]["id"])
    report_input = {key: value for key, value in detail.items() if key != "reports"}
    canonical = json.dumps(
        report_input,
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )
    content_hash = hashlib.sha256(canonical.encode()).hexdigest()[:16]
    bundle_dir = reports_root / "mr_runs" / str(run_id) / content_hash
    archive_path = bundle_dir / "report_bundle.zip"
    if archive_path.exists() and (bundle_dir / "manifest.json").exists():
        return json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))

    bundle_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(bundle_dir / "dataset_selections.csv", detail.get("selections", []))
    _write_csv(bundle_dir / "instruments.csv", detail.get("instruments", []))
    _write_csv(bundle_dir / "harmonized_snps.csv", detail.get("harmonized_snps", []))
    _write_csv(bundle_dir / "mr_results.csv", detail.get("results", []))
    _write_csv(
        bundle_dir / "sensitivity_results.csv",
        detail.get("sensitivity_results", []),
    )
    evidence = detail.get("evidence_context") or {}
    _write_csv(bundle_dir / "evidence_context.csv", evidence.get("items", []))
    plot_files = _write_plots(bundle_dir, detail)
    (bundle_dir / "report.html").write_text(
        _report_html(detail, plot_files),
        encoding="utf-8",
    )

    generated_files = [
        path
        for path in bundle_dir.iterdir()
        if path.is_file() and path.name not in {"manifest.json", "report_bundle.zip"}
    ]
    manifest = {
        "mr_run_id": run_id,
        "content_hash": content_hash,
        "input_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "random_seed": (detail["run"].get("config") or {}).get("random_seed"),
        "dataset_ids": sorted(
            {
                str(selection["provider_dataset_id"])
                for selection in detail.get("selections", [])
                if selection.get("provider_dataset_id")
            }
        ),
        "analysis_config": _safe_analysis_config(detail["run"].get("config") or {}),
        "software_versions": _software_versions(),
        "files": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(generated_files)
        },
        "relative_path": str(Path("reports") / "mr_runs" / str(run_id) / content_hash),
        "generator": (
            f"mr-pipeline-report/{sys.version_info.major}." f"{sys.version_info.minor}"
        ),
    }
    (bundle_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(bundle_dir.iterdir()):
            if path.is_file() and path != archive_path:
                archive.write(path, arcname=path.name)
    return manifest


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    flattened = [_flatten_row(row) for row in rows]
    fieldnames = sorted({key for row in flattened for key in row})
    with path.open("w", encoding="utf-8", newline="") as stream:
        if not fieldnames:
            stream.write("")
            return
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(flattened)


def _flatten_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: (
            json.dumps(value, sort_keys=True)
            if isinstance(value, (dict, list))
            else value
        )
        for key, value in row.items()
        if key != "details_json"
    }


def _write_plots(bundle_dir: Path, detail: dict[str, Any]) -> list[str]:
    plots = []
    retained = [
        row
        for row in detail.get("harmonized_snps", [])
        if row.get("harmonization_status") == "retained"
    ]
    if retained:
        _scatter_plot(bundle_dir / "scatter.png", retained)
        _funnel_plot(bundle_dir / "funnel.png", retained)
        plots.extend(["scatter.png", "funnel.png"])
    results = detail.get("results", [])
    if results:
        _forest_plot(bundle_dir / "forest.png", results)
        plots.append("forest.png")
    loo = [
        row
        for row in detail.get("sensitivity_results", [])
        if row.get("analysis_type") == "leave_one_out"
        and row.get("estimate") is not None
    ]
    if loo:
        _leave_one_out_plot(bundle_dir / "leave_one_out.png", loo)
        plots.append("leave_one_out.png")
    return plots


def _scatter_plot(path: Path, rows: list[dict[str, Any]]) -> None:
    fig, axis = plt.subplots()
    axis.scatter(
        [row["exposure_beta"] for row in rows],
        [row["outcome_beta"] for row in rows],
    )
    axis.set(xlabel="Exposure beta", ylabel="Outcome beta", title="SNP effects")
    fig.tight_layout()
    _save_figure(fig, path)
    plt.close(fig)


def _funnel_plot(path: Path, rows: list[dict[str, Any]]) -> None:
    ratios = [
        row["outcome_beta"] / row["exposure_beta"]
        for row in rows
        if row["exposure_beta"]
    ]
    precisions = [
        abs(row["exposure_beta"]) / row["outcome_standard_error"]
        for row in rows
        if row["exposure_beta"] and row["outcome_standard_error"]
    ]
    fig, axis = plt.subplots()
    axis.scatter(ratios[: len(precisions)], precisions)
    axis.set(xlabel="Ratio estimate", ylabel="Precision", title="Funnel plot")
    fig.tight_layout()
    _save_figure(fig, path)
    plt.close(fig)


def _forest_plot(path: Path, rows: list[dict[str, Any]]) -> None:
    labels = [str(row["method_name"]) for row in rows]
    estimates = [float(row["estimate"]) for row in rows]
    errors = [1.96 * float(row["standard_error"]) for row in rows]
    fig, axis = plt.subplots()
    axis.errorbar(estimates, range(len(rows)), xerr=errors, fmt="o")
    axis.axvline(0, color="grey", linewidth=1)
    axis.set_yticks(range(len(rows)), labels=labels)
    axis.set(xlabel="MR estimate (95% CI)", title="MR method estimates")
    fig.tight_layout()
    _save_figure(fig, path)
    plt.close(fig)


def _leave_one_out_plot(path: Path, rows: list[dict[str, Any]]) -> None:
    estimates = [float(row["estimate"]) for row in rows]
    errors = [1.96 * float(row["standard_error"]) for row in rows]
    labels = [str(row.get("snp") or "") for row in rows]
    fig, axis = plt.subplots(figsize=(7, max(3, len(rows) * 0.25)))
    axis.errorbar(estimates, range(len(rows)), xerr=errors, fmt="o")
    axis.axvline(0, color="grey", linewidth=1)
    axis.set_yticks(range(len(rows)), labels=labels)
    axis.set(xlabel="IVW estimate (95% CI)", title="Leave-one-out analysis")
    fig.tight_layout()
    _save_figure(fig, path)
    plt.close(fig)


def _save_figure(figure: Any, png_path: Path) -> None:
    figure.savefig(png_path, dpi=150)
    figure.savefig(png_path.with_suffix(".svg"), format="svg")


def _software_versions() -> dict[str, str]:
    versions = {"python": platform.python_version()}
    for package_name in ("mr-pipeline", "matplotlib", "numpy", "pandas", "scipy"):
        try:
            versions[package_name] = importlib.metadata.version(package_name)
        except importlib.metadata.PackageNotFoundError:
            versions[package_name] = "not-installed"
    return versions


def _safe_analysis_config(config: dict[str, Any]) -> dict[str, Any]:
    selected = {
        key: config[key]
        for key in ("gwas", "mr", "mr_evidence_context", "random_seed")
        if key in config
    }
    return _redact_sensitive(selected)


def _redact_sensitive(value: Any, key: str = "") -> Any:
    sensitive_fragments = ("api_key", "apikey", "jwt", "password", "secret", "token")
    if any(fragment in key.lower() for fragment in sensitive_fragments):
        return "[redacted]"
    if isinstance(value, dict):
        return {
            str(item_key): _redact_sensitive(item_value, str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive(item) for item in value]
    return value


def _report_html(detail: dict[str, Any], plot_files: list[str]) -> str:
    run = detail["run"]
    sensitivity = detail.get("sensitivity") or {}
    warning = (
        "<p><strong>Research use only.</strong> This report is not clinical advice.</p>"
    )
    plots = "".join(
        f'<figure><img src="{html.escape(name)}" alt="{html.escape(name)}"></figure>'
        for name in plot_files
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>MR Run {run['id']} Report</title>
<style>body{{font:16px sans-serif;max-width:1100px;margin:2rem auto}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.4rem}}
img{{max-width:100%}}.warning{{background:#fff3cd;padding:1rem}}</style></head>
<body><h1>MR Run {run['id']}</h1><div class="warning">{warning}</div>
<p>Status: {html.escape(str(run.get('status')))}</p>
<h2>Sensitivity interpretation</h2>
<p>{html.escape(str(sensitivity.get('summary', 'Not available.')))}</p>
<h2>MR results</h2>{_html_table(detail.get('results', []))}
<h2>Selected datasets</h2>{_html_table(detail.get('selections', []))}
<h2>Plots</h2>{plots or '<p>No plots available.</p>'}
<h2>Limitations</h2><p>Missing diagnostics remain unknown. Associations do not
by themselves establish clinical causality. Review ancestry, trait definitions,
instrument strength, pleiotropy and sample overlap before interpretation.</p>
</body></html>"""


def _html_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "<p>No data available.</p>"
    columns = sorted(
        key
        for key in {key for row in rows for key in row}
        if key not in {"metadata", "query", "diagnostics"}
    )
    head = "".join(f"<th>{html.escape(key)}</th>" for key in columns)
    body = "".join(
        "<tr>"
        + "".join(f"<td>{html.escape(str(row.get(key, '')))}</td>" for key in columns)
        + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

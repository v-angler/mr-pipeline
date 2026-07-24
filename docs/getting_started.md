# Getting Started

This guide covers the local setup needed to run the biomedical literature
retrieval prototype and inspect the generated SQLite database.

## Environment

Create the project environment from `environment.yml`:

```bash
conda env create -f environment.yml
conda activate mr-pipeline
```

If the environment already exists, update it instead:

```bash
conda env update -f environment.yml
```

Register the environment as a Jupyter kernel:

```bash
python -m ipykernel install --user --name mr-pipeline --display-name "Python (mr-pipeline)"
```

The environment includes the Python packages planned for the first MR analysis
implementation:

- `ieugwaspy` for OpenGWAS API access
- `genal-python`, imported as `genal`, for GWAS summary-data processing and MR
  analysis

Some Genal workflows, especially clumping and proxy lookup, require PLINK v2.0
and reference data. Treat those as MR-stage local setup until the first
`mr_analysis` adapter is implemented.

## Configuration

Create a local configuration file:

```bash
cp config/local.example.yml config/local.yml
```

Most users should only edit `config/local.yml`. This file is ignored by Git and
is intended for local credentials, paths, and run limits.

## NCBI Access

The literature retrieval notebook uses NCBI E-utilities to query PubMed and PMC.
Set your email in `config/local.yml` so requests can be associated with a
contact address:

```yaml
literature:
  email: your.email@example.com
  ncbi_api_key: replace-me
```

An NCBI API key is optional for small test runs, but recommended for better
throughput and fewer rate-limit issues. Create one at
<https://account.ncbi.nlm.nih.gov>, then go to Account Settings > API Key
Management and copy the key into `literature.ncbi_api_key`.

## Literature Retrieval

Create a local notebook from the tracked template:

```bash
cp tests/notebooks/literature_retrieval.example.ipynb tests/notebooks/literature_retrieval.ipynb
```

Edit and run `tests/notebooks/literature_retrieval.ipynb`, not the `.example.ipynb`
template. The local notebook is ignored by Git so execution outputs, local
paths, and credentials are not committed.

Open the local notebook:

```text
tests/notebooks/literature_retrieval.ipynb
```

Select the `Python (mr-pipeline)` kernel. In the practical run cell, set the
search term directly in the notebook:

```python
QUERY = "mendelian randomization"
MAX_RECORDS = 10
RUN_NETWORK = True
```

The notebook saves standardized records to `data/pipeline.db` when
`SAVE_TO_DATABASE` is enabled.

## Exposure/Outcome Smoke Test

Create a local Stage 2 smoke-test notebook from the tracked template:

```bash
cp tests/notebooks/exposure_outcome_extraction.example.ipynb tests/notebooks/exposure_outcome_extraction.ipynb
```

Edit and run `tests/notebooks/exposure_outcome_extraction.ipynb`, not the
`.example.ipynb` template. The local notebook is ignored by Git so execution
outputs and local paths are not committed.

This notebook uses a fake extractor to exercise the Stage 2 adapter and
database persistence flow before a real extraction method is finalized. It
writes a test database to `data/tests/exposure_outcome_example.db`, leaving
`data/pipeline.db` unchanged.

## Rule-Based Database Extraction

After the literature retrieval notebook has written records to
`data/pipeline.db`, create a local rule-based Stage 2 notebook:

```bash
cp tests/notebooks/exposure_outcome_rule_based_database.example.ipynb tests/notebooks/exposure_outcome_rule_based_database.ipynb
```

Run `tests/notebooks/exposure_outcome_rule_based_database.ipynb` to read stored
`literature_sections`, apply the real `rule_based` extractor, and persist
entities, relations, evidence, and run metadata back to the same database.
Repeated runs create new `extraction_runs` rows.

## AI-Assisted Extraction

The Stage 2 extractor also supports `method_type="ai"`. It uses the shared
AI client and the `exposure_outcome_extraction` prompt configured in
`config/ai_prompts.yml`, then validates returned JSON against source text before
creating entities, relations, evidence, and offsets. Configure the provider in
`config/local.yml` before running this method.

## Full Pipeline Test

To test literature retrieval, rule-based extraction, and optional entity
normalization in one notebook, create a local full-pipeline notebook:

```bash
cp tests/notebooks/full_pipeline_test.example.ipynb tests/notebooks/full_pipeline_test.ipynb
```

Run `tests/notebooks/full_pipeline_test.ipynb`. By default it reuses the
configured `data/pipeline.db`, does not delete existing data, and uses `noop`
normalization so it can validate the pipeline structure without calling Gilda.

## Gilda Entity Normalization

After Stage 2 extraction has written `extracted_entities`, create a local Gilda
normalization notebook:

```bash
cp tests/notebooks/entity_normalization_gilda.example.ipynb tests/notebooks/entity_normalization_gilda.ipynb
```

Run `tests/notebooks/entity_normalization_gilda.ipynb` to normalize extracted entity
mentions and persist run metadata to `normalization_runs` plus selected mention-level
results to `entity_normalizations`. The Gilda
configuration lives under `entity_normalization.gilda` in `config/default.yml`
and can be overridden in `config/local.yml`. Method-specific mention rewrite
and review rules live in `config/entity_normalization/gilda_rules.yml`.

## WebUI

Run the local WebUI from the project root:

```bash
PYTHONPATH=src uvicorn webui.app:app --reload
```

Open <http://127.0.0.1:8000> to browse stored literature, run extraction and
normalization workflows, review entity normalization results, inspect run
history, and view the merged configuration. The WebUI attempts to start
Datasette on <http://127.0.0.1:8001> when the configured SQLite database exists.
The Database page also shows the manual Datasette command and a fallback link.

Long-running MR batches, evidence-context actions, and full-pipeline actions are
stored in `workflow_jobs`. Open `/jobs` to inspect persisted stage/item progress,
review failures, or request cooperative cancellation. Cancellation is checked
between batch chunks and pipeline stages. Jobs interrupted by an application
restart are retried when their attempt budget permits.

Completed MR run pages can generate an immutable report bundle under
`reports/mr_runs/<run-id>/<content-hash>/`. The downloadable ZIP includes HTML,
CSV tables, available plots, and a file-hash manifest.

## Release-only AI Smoke Test

Normal tests are offline. To explicitly call the configured AI provider before
a release:

```bash
MR_PIPELINE_RUN_LIVE_AI=1 pytest -m live_ai tests/live
```

This requires a valid API key in `config/local.yml` or the provider environment
variable. Live responses are not used as offline regression expectations.

## Database Browsing

After records have been saved to `data/pipeline.db`, inspect the database with
Datasette:

```bash
datasette data/pipeline.db
```

Datasette starts a local web interface for browsing tables, filtering records,
and running SQL queries against the generated SQLite database.

To inspect the Stage 2 smoke-test database, run:

```bash
datasette data/tests/exposure_outcome_example.db
```

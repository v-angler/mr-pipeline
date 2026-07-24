# Test and Prototype Notebooks

This directory contains notebooks used as early interactive interfaces for
project use cases before a GUI or web app exists.

The notebooks are intended to:

- expose user-facing inputs such as search terms and run limits;
- run one use case end to end;
- preview intermediate and final outputs;
- support quick manual review during development.

Reusable implementation logic should live under `src/`, not inside notebooks.
The notebooks should import that logic and act as thin interactive entry points.

## Automated Regression Fixtures

`fixtures/mr_reference_results.json` is a frozen, non-trivial analytical
regression fixture for IVW, MR-Egger, and weighted-median outputs. It prevents
silent estimator drift but is not a substitute for future cross-tool
validation against an independently maintained implementation.

Tests marked `live_ai` are release-only checks. They remain skipped unless
`MR_PIPELINE_RUN_LIVE_AI=1` is explicitly set.

`integration/test_offline_workflow.py` exercises literature storage, rule-based
extraction, MR estimation with deterministic provider fixtures, and immutable
report generation without network access. `integration/test_upgrade_path.py`
loads the frozen `fixtures/v1_0_schema.sql` database shape and verifies the
v1.1 backup/migration path preserves existing records.

## Current Notebooks

- `notebooks/literature_retrieval.example.ipynb`: tracked template for biomedical
  literature retrieval from PubMed and PMC, with optional SQLite persistence.
- `notebooks/exposure_outcome_extraction.example.ipynb`: tracked template for Stage 2
  exposure/outcome extraction smoke tests using a fake extractor.
- `notebooks/exposure_outcome_rule_based_database.example.ipynb`: tracked template for
  running the real rule-based exposure/outcome extractor against
  `data/pipeline.db`.
- `notebooks/entity_normalization_gilda.example.ipynb`: tracked template for running
  Gilda entity normalization against extracted entities in `data/pipeline.db`.
  Runs are tracked in `normalization_runs`, with mention-level outputs stored in
  `entity_normalizations`.
- `notebooks/full_pipeline_test.example.ipynb`: tracked template for running
  literature retrieval, rule-based extraction, and optional entity normalization
  in one integration-test notebook.
- `probes/gilda_grounding_probe.py`: manual script for inspecting Gilda grounding
  candidates, scores, namespace priority, and review thresholds.
- `probes/opengwas_trait_search_probe.py`: manual script for checking raw OpenGWAS
  trait metadata search results.
- `probes/gwas_trait_matching_probe.py`: manual script for checking generated GWAS
  trait queries, merged candidates, scores, and ranking reasons.
- `probes/mr_analysis_workflow_probe.py`: manual script for running a real
  OpenGWAS-backed MR workflow probe from trait matching through MR estimates.

Gilda runtime thresholds and namespace preferences are configured under
`entity_normalization.gilda` in `config/default.yml`. Gilda-specific mention
rewrite and review rules are stored separately in
`config/entity_normalization/gilda_rules.yml`.
AI-assisted extraction is available as `method_type="ai"` and uses the shared
`exposure_outcome_extraction` prompt in `config/ai_prompts.yml`.

Copy `notebooks/literature_retrieval.example.ipynb` to
`notebooks/literature_retrieval.ipynb` for local literature retrieval runs. The
local notebook is ignored by Git so execution outputs, paths, and credentials
do not get committed.

Copy `notebooks/exposure_outcome_extraction.example.ipynb` to
`notebooks/exposure_outcome_extraction.ipynb` for local Stage 2 smoke-test runs. The
local notebook is ignored by Git.

Copy `notebooks/exposure_outcome_rule_based_database.example.ipynb` to
`notebooks/exposure_outcome_rule_based_database.ipynb` for local rule-based extraction
runs against the pipeline database. The local notebook is ignored by Git.

Copy `notebooks/entity_normalization_gilda.example.ipynb` to
`notebooks/entity_normalization_gilda.ipynb` for local Gilda normalization runs against
the pipeline database. The local notebook is ignored by Git.

Copy `notebooks/full_pipeline_test.example.ipynb` to
`notebooks/full_pipeline_test.ipynb` for local full-pipeline test runs. The local
notebook is ignored by Git.

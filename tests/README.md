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

## Current Notebooks

- `literature_retrieval.example.ipynb`: tracked template for biomedical
  literature retrieval from PubMed and PMC, with optional SQLite persistence.
- `exposure_outcome_extraction.example.ipynb`: tracked template for Stage 2
  exposure/outcome extraction smoke tests using a fake extractor.

Copy the template to `literature_retrieval.ipynb` for local runs. The local
notebook is ignored by Git so execution outputs, paths, and credentials do not
get committed.

Copy `exposure_outcome_extraction.example.ipynb` to
`exposure_outcome_extraction.ipynb` for local Stage 2 smoke-test runs. The
local notebook is ignored by Git.

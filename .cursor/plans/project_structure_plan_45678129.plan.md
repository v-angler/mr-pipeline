---
name: Project Structure Plan
overview: "Create a comprehensive, modular project structure for the MR pipeline that supports all 7 stages: literature mining, NLP processing, ontology integration, MR analysis, hypothesis generation, report generation, and performance evaluation."
todos: []
---

# Project Structure Plan for MR Pipeline

## Overview

This plan establishes a modular, scalable project structure that aligns with the 7-stage pipeline described in the README. The structure follows Python best practices with clear separation of concerns, making it easy to develop, test, and maintain.

## Directory Structure

```javascript
mr-pipeline/
├── mr_pipeline/                    # Main package
│   ├── __init__.py
│   ├── config/                     # Configuration management
│   │   ├── __init__.py
│   │   ├── settings.py             # Application settings
│   │   └── logging_config.py       # Logging configuration
│   │
│   ├── stage1_literature/          # Stage 1: Literature Mining
│   │   ├── __init__.py
│   │   ├── pubmed_client.py        # PubMed API client
│   │   ├── text_parser.py          # Parse abstracts/full texts
│   │   └── literature_store.py     # Store literature data
│   │
│   ├── stage2_nlp/                 # Stage 2: NLP Processing
│   │   ├── __init__.py
│   │   ├── ner/                    # Named Entity Recognition
│   │   │   ├── __init__.py
│   │   │   ├── biobert_ner.py      # BioBERT-based NER
│   │   │   └── entity_extractor.py # Entity extraction logic
│   │   ├── parsing/                # Dependency parsing
│   │   │   ├── __init__.py
│   │   │   └── dependency_parser.py
│   │   └── exposure_outcome/       # Exposure-outcome identification
│   │       ├── __init__.py
│   │       ├── pair_extractor.py   # Extract exposure-outcome pairs
│   │       └── pair_validator.py   # Validate pairs
│   │
│   ├── stage3_ontology/            # Ontology Integration
│   │   ├── __init__.py
│   │   ├── umls_client.py          # UMLS API client
│   │   ├── concept_normalizer.py   # Concept normalization
│   │   └── ontology_store.py       # Store normalized concepts
│   │
│   ├── stage4_mr_analysis/         # Stage 3: MR Analysis
│   │   ├── __init__.py
│   │   ├── gwas/                   # GWAS data handling
│   │   │   ├── __init__.py
│   │   │   ├── opengwas_client.py  # OpenGWAS API client
│   │   │   ├── data_retriever.py   # Retrieve GWAS data
│   │   │   └── harmonizer.py       # SNP harmonization
│   │   ├── methods/                # MR methods
│   │   │   ├── __init__.py
│   │   │   ├── ivw.py              # Inverse-Variance Weighted
│   │   │   ├── mr_egger.py         # MR-Egger
│   │   │   ├── weighted_median.py  # Weighted Median
│   │   │   └── mr_presso.py        # MR-PRESSO
│   │   ├── genal_wrapper.py        # Genal package wrapper
│   │   └── causal_inference.py     # Main causal inference logic
│   │
│   ├── stage5_hypothesis/          # Stage 4: Hypothesis Generation
│   │   ├── __init__.py
│   │   ├── co_mention_analyzer.py  # Co-mention analysis
│   │   ├── hypothesis_generator.py # Generate novel hypotheses
│   │   └── hypothesis_ranker.py   # Rank hypotheses
│   │
│   ├── stage6_reporting/          # Stage 5: Report Generation
│   │   ├── __init__.py
│   │   ├── report_generator.py     # Main report generator
│   │   ├── visualizations/         # Visualization modules
│   │   │   ├── __init__.py
│   │   │   ├── forest_plots.py     # Forest plots
│   │   │   ├── scatter_plots.py    # Scatter plots
│   │   │   └── funnel_plots.py     # Funnel plots
│   │   ├── templates/              # Report templates
│   │   │   └── report_template.html
│   │   └── interpreters.py         # Result interpretation logic
│   │
│   ├── stage7_evaluation/          # Stage 6: Performance Evaluation
│   │   ├── __init__.py
│   │   ├── accuracy_evaluator.py   # Compare with known relationships
│   │   ├── coverage_analyzer.py    # Coverage analysis
│   │   └── scalability_tester.py   # Scalability testing
│   │
│   ├── data/                       # Data management
│   │   ├── __init__.py
│   │   ├── database.py             # Database interface
│   │   ├── models.py               # Data models/schemas
│   │   └── storage.py              # Data storage utilities
│   │
│   ├── utils/                      # Shared utilities
│   │   ├── __init__.py
│   │   ├── logging.py              # Logging utilities
│   │   ├── exceptions.py           # Custom exceptions
│   │   └── helpers.py              # Helper functions
│   │
│   └── cli/                        # Command-line interface
│       ├── __init__.py
│       ├── main.py                 # Main CLI entry point
│       └── commands/               # CLI commands
│           ├── __init__.py
│           ├── run_pipeline.py     # Run full pipeline
│           ├── literature.py       # Literature mining command
│           ├── analyze.py          # MR analysis command
│           └── report.py           # Report generation command
│
├── tests/                          # Test suite
│   ├── __init__.py
│   ├── conftest.py                 # Pytest configuration
│   ├── unit/                       # Unit tests
│   │   ├── test_literature.py
│   │   ├── test_nlp.py
│   │   ├── test_ontology.py
│   │   ├── test_mr_analysis.py
│   │   └── ...
│   ├── integration/                # Integration tests
│   │   └── test_pipeline.py
│   └── fixtures/                   # Test fixtures
│       └── sample_data/
│
├── data/                           # Data directories (gitignored)
│   ├── raw/                        # Raw data
│   │   ├── literature/
│   │   └── gwas/
│   ├── processed/                  # Processed data
│   │   ├── entities/
│   │   ├── pairs/
│   │   └── harmonized/
│   ├── results/                    # Analysis results
│   │   ├── mr_results/
│   │   └── reports/
│   └── cache/                      # Cached data
│
├── config/                         # Configuration files
│   ├── config.yaml                 # Main configuration
│   ├── logging.yaml                # Logging configuration
│   └── api_keys.yaml.example       # API keys template
│
├── docs/                           # Documentation
│   ├── architecture.md             # Architecture documentation
│   ├── api/                        # API documentation
│   ├── user_guide.md               # User guide
│   └── development.md              # Development guide
│
├── scripts/                        # Utility scripts
│   ├── setup_database.py           # Database setup
│   ├── download_models.py         # Download NLP models
│   └── example_usage.py            # Example usage scripts
│
├── .gitignore
├── .env.example                    # Environment variables template
├── pyproject.toml                  # Modern Python project config
├── requirements.txt                # Python dependencies
├── requirements-dev.txt            # Development dependencies
├── setup.py                        # Package setup (if needed)
├── README.md                       # Project README
├── LICENSE                         # License file
└── CONTRIBUTING.md                 # Contributing guidelines
```



## Key Components

### 1. Main Package (`mr_pipeline/`)

- Modular structure with one directory per pipeline stage
- Clear separation of concerns
- Reusable utilities and shared data models

### 2. Configuration Management

- `config/settings.py`: Centralized configuration using environment variables and YAML
- Support for API keys, database connections, model paths
- Logging configuration separate from application settings

### 3. Stage Modules

Each stage is self-contained with:

- Clear interfaces for input/output
- Error handling and logging
- Unit testability

### 4. Data Management

- `data/database.py`: Unified database interface (SQLite/PostgreSQL)
- `data/models.py`: SQLAlchemy or Pydantic models for structured data
- Separate data directories for raw, processed, and results

### 5. CLI Interface

- Click or argparse-based CLI
- Individual commands for each stage
- Full pipeline execution option

### 6. Testing Structure

- Unit tests for each module
- Integration tests for pipeline stages
- Test fixtures for reproducible testing
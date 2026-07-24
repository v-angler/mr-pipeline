# mr-pipeline

An NLP-powered pipeline for automated Mendelian Randomization analyses, enabling scalable and accurate causal inference from genetic and biomedical data.

## Overview

Understanding causal relationships between modifiable exposures (e.g., lifestyle factors, biomarkers) and health outcomes is essential for advancing biomedical research and informing clinical and public health strategies. Traditional observational studies are limited by confounding and reverse causation, while randomized controlled trials (RCTs) are often costly, time-consuming, and sometimes infeasible.

**Mendelian Randomization (MR)** has emerged as a powerful alternative for causal inference using observational data. MR leverages genetic variants—typically single nucleotide polymorphisms (SNPs)—as instrumental variables to estimate the causal effect of a modifiable exposure on a disease outcome. Because genetic variants are randomly assigned at conception, MR mimics the randomization process of RCTs.

This project aims to overcome the limitations of existing MR pipelines by developing a fully automated system that integrates natural language processing (NLP) with Mendelian Randomization. The system mines biomedical literature to extract structured exposure–outcome pairs and applies MR techniques using publicly available GWAS data to evaluate potential causal relationships.

## Key Features

- **Automated Literature Mining**: Systematically extracts exposure–outcome hypotheses from biomedical literature databases (e.g., PubMed)
- **Structured Extraction**: Uses rule-based or schema-constrained AI extraction to identify directional exposure–outcome pairs
- **Ontology Integration**: Performs concept normalization with Gilda and optional AI-assisted candidate review
- **Automated MR Analysis**: Retrieves OpenGWAS summary statistics and applies IVW, MR-Egger, and weighted-median estimation
- **MR Evidence Context Classification**: Classifies completed MR results against prior MR studies, RCT evidence, reviews, and source observational claims
- **Reproducible Reporting**: Generates content-addressed HTML/CSV/plot bundles with a hashed manifest
- **Reliable Local Jobs**: Persists MR batches, evidence checks, and full-pipeline
  work with observable progress, cooperative cancellation, and restart recovery
- **Interpretable Results**: Provides transparent and reproducible analyses, addressing limitations of opaque LLM-based approaches

## Objectives

1. **Literature Collection**: Collect candidate exposure–outcome hypotheses from biomedical literature databases (e.g., PubMed) using APIs and relevant search queries
2. **NLP Integration**: Evaluate and integrate existing biomedical NLP tools for Named Entity Recognition (NER) and dependency parsing to automatically extract and structure plausible exposure–outcome pairs from unstructured text
3. **End-to-End Automation**: Build and deploy an automated system that combines NLP-based exposure-outcome extraction, MR-based causal evaluation, and post-MR evidence context classification
4. **Performance Assessment**: Assess the pipeline's performance in terms of accuracy, coverage, and scalability using known causal relationships as references

## Pipeline Architecture

The pipeline consists of seven main stages:

### Stage 1: Biomedical Literature Mining
- Utilize tools such as Biopython or other Python-based packages to access and parse text data from PubMed abstracts and full texts

### Stage 2: Exposure–Outcome Identification
- Apply Named Entity Recognition (NER) and dependency parsing with tools like BioBERT
- Perform concept normalization using biomedical ontologies such as UMLS
- Store results in a structured database with standardized ontology terms

### Stage 3: MR Causal Inference Analysis
- Use OpenGWAS API to retrieve relevant GWAS summary statistics
- Harmonize SNP data and apply a suite of Mendelian Randomization methods with Genal Python Package
- Infer potential causal relationships between exposures and outcomes

### Stage 4: MR Evidence Context Classification
- Identify whether completed MR results are already covered by prior MR studies, RCTs, systematic reviews, or meta-analyses
- Classify agreement or disagreement between the current MR result, the source observational claim, and existing biomedical evidence
- Run and inspect single-result evidence checks from the persisted MR run detail page
- Queue single-run and batch evidence checks in the WebUI while progress is tracked in persisted check rows
- Extract study facts per article, then synthesize research progress from direct and mechanistically related evidence only

### Stage 5: Generate Automated Reports
- Automatically generate comprehensive reports including:
  - Interpretations of MR results
  - Visualizations
  - Summary tables

### Stage 6: Evaluate Performance and Validity
- Evaluate pipeline performance in terms of:
  - **Accuracy**: Comparison with established causal relationships
  - **Coverage**: Breadth of exposure–outcome pairs analyzed
  - **Scalability**: Ability to process large volumes of literature and data

### Stage 7 (Optional): Scalability Enhancement
- Incorporate additional BioNLP tools
- Expand API usage for broader data access
- Apply knowledge graphs and graph algorithms for novel association discovery

## Tools and Technologies

### Programming Language
- **Python**: Chosen for its strong ecosystem in biomedical informatics, including tools like Biopython, BioBERT, and owlready2

### NLP and Text Processing
- **Rule-based extraction**: Deterministic directional relation extraction
- **Schema-constrained AI extraction**: Optional provider-neutral JSON extraction
- **Gilda**: Biomedical entity grounding and AI-assisted candidate review
- **Biopython**: Python tools for computational biology and bioinformatics

### MR Analysis
- **OpenGWAS adapter**: Dataset search and summary-association retrieval
- **Built-in estimators**: IVW, MR-Egger, and weighted median

### GWAS Data Sources
- **IEU OpenGWAS**: Centralized repository for MR-ready GWAS data
- **UK Biobank**: Large-scale prospective cohort from the UK
- **FinnGen**: Finnish genetic and health registry data
- **GWAS Catalog**: Curated database of GWAS summary statistics

### Statistical Methods
- **Inverse-Variance Weighted (IVW)**: Weighted average of SNP-specific estimates
- **MR-Egger**: Detects and adjusts for directional pleiotropy
- **Weighted Median**: Consistent estimates even if up to half of instruments are invalid
- **Sensitivity diagnostics**: Instrument F statistics, heterogeneity,
  leave-one-out analysis, and metadata-gated Steiger directionality

## Installation

Create the project environment from `environment.yml`:

```bash
conda env create -f environment.yml
conda activate mr-pipeline
```

## Configuration

The pipeline uses YAML configuration files:

```bash
cp config/local.example.yml config/local.yml
```

- `config/default.yml` contains project defaults and stable service settings such as API base URLs, retry settings, MR thresholds, and default pipeline behavior.
- `config/local.yml` contains user-specific settings such as API tokens, email addresses, local paths, and run limits. This file is ignored by Git.
- `config/local.example.yml` documents the user-editable settings and can be copied to create `config/local.yml`.

Most users should only edit `config/local.yml`.

## Usage

See [docs/getting_started.md](docs/getting_started.md) for notebook setup, NCBI
configuration, literature retrieval, and local database browsing with Datasette.

## Expected Outcomes

The project is expected to produce:

1. **Modular Software Framework**: A fully functional, end-to-end automated pipeline for MR analysis that integrates:
   - Natural language processing (NLP)
   - Biomedical ontology mapping
   - GWAS data harmonization
   - Statistical MR methodologies

2. **MR Evidence Context Catalog**: A classified catalog of completed MR results by prior MR status, RCT status, source-literature agreement, and interpretation category

3. **Quality Control**: A catalog of methodological inconsistencies or errors found in existing MR studies

4. **Open-Source Release**: Complete software released on GitHub as an open-source codebase

## Research Limitations

- Outputs are research aids, not clinical recommendations.
- Automated extraction, normalization, and GWAS trait matching have not yet
  been validated against a manually annotated scientific gold standard.
- Steiger directionality remains explicitly unknown when required metadata is
  unavailable or the trait scale is unsuitable.
- MR-PRESSO, sample-overlap correction, and replication-dataset automation are
  not implemented in v1.1.

## Ethical Considerations

- Only publicly available, summary-level data are used, minimizing privacy risks
- Outputs are intended for research purposes only, not for clinical use

## License

This project is licensed under the Apache License 2.0. See [LICENSE](LICENSE).

## References

- Davey Smith, G., & Ebrahim, S. (2003). 'Mendelian randomization': can genetic epidemiology contribute to understanding environmental determinants of disease? *International Journal of Epidemiology*, 32(1), 1-22.

- Hemani, G., Zheng, J., Elsworth, B., et al. (2018). The MR-Base platform supports systematic causal inference across the human phenome. *eLife*, 7, e34408.

- Lee, J., Yoon, W., Kim, S., et al. (2019). BioBERT: a pre-trained biomedical language representation model for biomedical text mining. *Bioinformatics*, 36(4), 1234-1240.

- Slob, E. A., & Burgess, S. (2020). A comparison of robust Mendelian randomization methods using summary data. *Genetic Epidemiology*, 44(4), 313-329.

- Visscher, P. M., Wray, N. R., Zhang, Q., et al. (2017). 10 Years of GWAS Discovery: Biology, Function, and Translation. *The American Journal of Human Genetics*, 101(1), 5-22.

- Xu, J., et al. (2025). MRAgent: A Large Language Model–driven agent for automated causal discovery. *(Reference details to be added)*

- Zhao, S., et al. (2021). Biomedical literature mining: challenges and solutions. *(Reference details to be added)*

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

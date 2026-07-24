# Documentation Notes

This directory contains project planning documents and UML-style diagrams for the
MR pipeline.

## Diagram Files

- `getting_started.md`: local setup, NCBI configuration, literature retrieval,
  and Datasette database browsing.
- `../config/README.md`: configuration notes, including AI prompt caching
  conventions.
- `mr_analysis_environment.md`: Python-first MR analysis environment notes for
  OpenGWAS access and Genal setup.
- `mr_analysis_design.md`: MR trait matching, dataset-pair planning, and pair
  execution strategy notes.
- `webui_workflow_todo.md`: planned background jobs, progress pages, and
  workflow reliability follow-ups for the WebUI.
- `ai_review_todo.md`: planned AI-only review checks for normalization,
  relation extraction, GWAS trait matching, and MR results.
- `../tests/notebooks/exposure_outcome_extraction.example.ipynb`: smoke-test notebook for
  Stage 2 database persistence using an injected fake extractor.
- `uml/use_case_diagram.puml`: project-level use case diagram.
- `uml/ai_component.puml`: shared AI component diagram showing the
  provider-neutral `src/ai` layer, prompt/config flow, provider fallback
  behavior, and pipeline tasks that call AI: extraction, normalization, GWAS
  trait matching, and MR dataset-pair selection.
- `uml/pipeline_component.puml`: overall component diagram linking literature
  mining, exposure-outcome extraction, entity normalization, MR analysis,
  local storage, and user-facing result interfaces.
- `uml/biomedical_literature_activity.puml`: activity diagram for biomedical
  literature mining.
- `uml/biomedical_literature_component.puml`: component diagram for the
  biomedical literature mining notebook, `src/lit_mining` modules, and shared
  `src/storage` persistence helpers.
- `uml/exposure_outcome_activity.puml`: activity diagram for Stage 2
  exposure/outcome extraction.
- `uml/exposure_outcome_component.puml`: planned component diagram for Stage 2
  exposure/outcome extraction.
- `uml/entity_normalization_ai_activity.puml`: activity diagram for
  AI-assisted Gilda entity normalization review and retry.
- `uml/mr_analysis_activity.puml`: activity diagram for converting accepted
  exposure-outcome relations into Genal-based MR analyses.
- `uml/mr_evidence_context_activity.puml`: activity diagram for classifying
  completed MR results against prior MR, RCT, review, and source-observation
  evidence.
- `uml/full_pipeline_runner_activity.puml`: activity diagram for the serial
  Full Pipeline Runner, including stage audit logging and failure short-circuit
  behavior.
- `uml/webui_component.puml`: component diagram for the local FastAPI/Jinja2/HTMX
  pipeline workbench.
- `uml/pipeline_database_er.puml`: Crow's Foot ER diagram for the planned
  pipeline SQLite schema, including literature storage, extraction metadata,
  and extraction results.

## WebUI Service Boundaries

`src/webui/services.py` remains the compatibility facade used by routes and
older callers. Workflow orchestration is split under
`src/webui/service_modules/` into literature, extraction, normalization, MR,
evidence, jobs, and reports domains. Domain modules own provider/workflow
coordination; the facade supplies project configuration, database connection
factories, and cross-domain query callbacks.

## ER Diagram Conventions

The ER diagrams use a Crow's Foot style in PlantUML.

`pipeline_database_er.puml` documents the planned database design. The current
prototype implementation may still need schema and persistence changes to match
the diagram.

- Fields above `--` are table identifiers, usually primary keys.
- `<<PK>>` marks a primary key.
- `<<FK>>` marks a foreign key.
- `<<UNIQUE>>` marks a unique field.
- `<<INDEX>>` marks a field that participates in an index.
- `*` marks fields that are unique in this project's ER diagrams, including
  primary keys.
- `UNIQUE(a, b)` marks a composite unique constraint.
- Fields without `*` may still have other constraints if explicitly marked.

Example:

```plantuml
entity "literature_records" as literature_records {
  * id : INTEGER <<PK>>
  --
  * pmid : TEXT <<UNIQUE>>
  * pmcid : TEXT <<UNIQUE>>
  title : TEXT
}
```

In this convention, `id` is the primary key, while `pmid` and `pmcid` are unique
fields.

## Biomedical Literature Storage Notes

Shared database connection and literature persistence helpers live in
`src/storage`. `src/lit_mining` is responsible for retrieval and parsing, while
`src/storage/literature.py` owns the literature table schema and upsert logic.

`literature_records` stores article-level metadata. Article text is not stored
as article-level columns. PubMed abstracts and PMC body sections are both stored
in `literature_sections` and can be joined or concatenated when needed.

`literature_sections.section_type` identifies where each text section came
from, such as `abstract` for PubMed abstracts or `full_text` for parsed PMC
body sections. When PMC full text is unavailable, the PubMed abstract should be
stored as an `abstract` section rather than an `introduction` section.

Each stored `literature_records` row is expected to have at least one
`literature_sections` row, usually the PubMed abstract section. PMC full-text
sections are additional rows when available.

`pmcid` is optional because not every PubMed article has open-access PMC full
text.

`authors.orcid` is the only strong author deduplication key. Author names are
kept for display and search, but names alone are not used to merge author rows
because common names, transliteration differences, initials, and name-order
variation can otherwise incorrectly combine distinct people.

## Extraction Run Metadata Notes

`extraction_configs` stores reusable Stage 2 extraction settings. `method_type`
identifies the NLP approach, such as `rule_based`, `biobert`, or `llm`.
`model_name` stores the concrete model name when the method uses one.

`config_json` stores method-specific settings as text so different extraction
methods can share one configuration table without polymorphic foreign keys.

`extraction_runs` stores one row per Stage 2 exposure/outcome extraction run.
It records which extraction config was used, run status, timing, and how many
database literature records were processed.

Suggested `extraction_runs.status` values are `running`, `completed`, `failed`,
and `cancelled`.

Stage 2 persisted extraction runs operate on literature records already stored
in the pipeline database. User-provided plain text is treated as transient input
and should not create `extraction_runs` or extraction result rows.

Stage 2 database extraction uses stored `literature_sections` as extraction
text. Article titles are kept as metadata labels for provenance and display, but
are not extracted as relation text. This keeps extraction grounded in abstract
or full-text sections.

TODO: Add a file import workflow that loads JSONL/CSV/Parquet literature inputs
into the pipeline database before Stage 2 extraction.

## Exposure/Outcome Extraction Notes

Database Extraction currently creates a new extraction run over every stored
literature section unless a specific literature record is selected. TODO:
design a matching/incremental extraction mechanism that can identify unchanged
records, sections, extracted mentions, and normalization results so reruns can
skip or reuse prior work safely.

`extracted_entities` stores individual entity mentions found during a Stage 2
run. The same biomedical concept can appear multiple times across articles and
sections, so this table stores mentions rather than a global concept catalog.

`entity_normalizations` stores the output of entity linking / normalization
methods such as Gilda or QuickUMLS. Normalization results are kept separate
from extracted mentions so multiple methods can be compared against the same
`extracted_entities` row. `selection_method` records whether the stored result
was selected directly by a deterministic normalizer, by a high-confidence Gilda
shortcut, or by AI review; `reasoning_summary` stores a short machine-generated
explanation when available.

AI-assisted normalization should initially use a binary review status:
`accepted` when AI confirms one candidate ontology concept, and `unresolved`
when no candidate should be used automatically. `unresolved` is intentionally
neutral and may later be split into more specific states such as rejected,
no-match, uncertain, or retry-exhausted. AI must not invent ontology
identifiers; it may only select from Gilda or previously accepted normalization
results, or generate equivalent retry terms for another Gilda search.
Very high-confidence Gilda candidates can bypass AI review when they meet
`entity_normalization.ai_gilda.direct_accept_score` in `config/default.yml`.
AI-assisted retry is limited by
`entity_normalization.ai_gilda.max_retry_rounds`; Gilda retry term count is not
separately limited because terms are only used as additional grounding queries.
AI-assisted normalization processes entity mentions with a bounded worker pool
configured by `entity_normalization.ai_gilda.max_workers` (default `16`), while
database writes remain batched after normalization results are returned.
Each retry should include accumulated grounding attempts and AI review history,
including previous query terms, returned candidates, rejected candidates, and
the reasoning summary that made the previous round unresolved.

Manual review is no longer part of the planned workflow. Review and reranking
steps should be handled by AI components that write machine-readable decisions,
confidence scores, and reasoning summaries. The current priority is AI review
for entity normalization, relation extraction, GWAS trait matching, and MR
result interpretation; see `ai_review_todo.md`.

`exposure_outcome_relations` stores candidate exposure/outcome pairs. Exposure
and outcome are both references to `extracted_entities` because a stored entity
mention can play either role in a candidate relation.

`effect_sign` stores whether the evidence says the exposure increases the
outcome (`positive`), decreases the outcome (`negative`), or only supports a
directional relation without a clear positive/negative sign (`unknown`).
`status` is separate: it records review/workflow state such as `candidate`,
not the biological effect direction.

Only directional pairs should be stored in `exposure_outcome_relations`. If a
text span only shows that two entities co-occur, but does not provide enough
evidence to identify which entity is the exposure and which is the outcome, the
pair should not be recorded as a relation.

`relation_evidence` stores the evidence text span that supports a candidate
relation, along with section provenance. The source article can be reached
through `literature_sections.literature_id`.

## AI Exposure/Outcome Extraction Prompt Principles

The AI extractor should prioritize precision over recall. `max_relations_per_unit`
is a hard ceiling, not a target number. It is valid for a text unit to return
zero relations when the text does not contain a clear directional relation.
Most text units should return only a few strong relations rather than filling
the quota with weak background statements.

The extractor should not record diagnosis, classification, definition, or
article-reporting statements as exposure-outcome relations. Examples include
statements such as genetic testing confirming a diagnosis, a paper reporting a
case, or a disease being classified as a rare disorder. These statements describe
clinical workflow, article content, or terminology rather than a biomedical
exposure affecting an outcome.

Disease entities should not be rejected just because they are diseases.
Disease-to-disease and disease-to-phenotype relations are valid when the
evidence states a clear directional cause, risk increase, regulation,
association, mediation, induction, or leading-to relationship. For example,
`Diabetes increases the risk of CKD` is a valid relation.

Disease-feature statements should be rejected only when they describe diagnosis,
definition, classification, or characteristic manifestations without a
directional relation. Sentences using patterns such as "characterized by",
"defined by", "clinical features include", or similar wording usually describe
a disease phenotype or definition. For example, `ADTKD is characterized by CKD`
should not be extracted unless the same evidence span also states a clear
directional relation relevant to exposure-outcome analysis.

Mechanistic causal chains are allowed when they are explicitly supported by the
text. A mechanism sentence may describe several linked biological steps, such as
pathogenic variants causing protein accumulation, protein accumulation inducing
endoplasmic reticulum stress, and endoplasmic reticulum stress leading to
fibrosis. These direct mechanistic links can be stored as candidate relations
because they preserve the local biological pathway described by the article.
For the ADTKD-UMOD example, useful direct links include `UMOD variant ->
intracellular accumulation` and `misfolding -> intracellular retention` when
the source sentence explicitly supports them.

For mechanistic chains, prefer direct links supported by the evidence sentence
over unsupported broad summaries. For example, if a sentence supports:

```text
UMOD pathogenic variants -> intracellular accumulation of mutant uromodulin
intracellular accumulation of mutant uromodulin -> endoplasmic reticulum stress
endoplasmic reticulum stress -> interstitial fibrosis
```

those links are more useful than a broad relation such as:

```text
ADTKD-UMOD -> interstitial fibrosis
```

The broad relation may be too close to a disease definition and can hide the
actual mechanism that the evidence sentence describes.

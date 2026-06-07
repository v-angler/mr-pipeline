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
- `../tests/notebooks/exposure_outcome_extraction.example.ipynb`: smoke-test notebook for
  Stage 2 database persistence using an injected fake extractor.
- `uml/use_case_diagram.puml`: project-level use case diagram.
- `uml/ai_component.puml`: shared AI component diagram for provider-neutral AI
  calls used by extraction, normalization, and MR trait matching.
- `uml/pipeline_component.puml`: overall component diagram linking literature
  mining, exposure-outcome extraction, entity normalization, MR analysis,
  local storage, and user-facing review/result interfaces.
- `uml/biomedical_literature_activity.puml`: activity diagram for biomedical
  literature mining.
- `uml/biomedical_literature_component.puml`: component diagram for the
  biomedical literature mining notebook, `src/lit_mining` modules, and shared
  `src/storage` persistence helpers.
- `uml/exposure_outcome_activity.puml`: activity diagram for Stage 2
  exposure/outcome extraction.
- `uml/exposure_outcome_component.puml`: planned component diagram for Stage 2
  exposure/outcome extraction.
- `uml/mr_analysis_activity.puml`: activity diagram for converting selected
  exposure-outcome relations into Genal-based MR analyses.
- `uml/webui_component.puml`: component diagram for the local FastAPI/Jinja2/HTMX
  pipeline workbench.
- `uml/pipeline_database_er.puml`: Crow's Foot ER diagram for the planned
  pipeline SQLite schema, including literature storage, extraction metadata,
  and extraction results.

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

`extracted_entities` stores individual entity mentions found during a Stage 2
run. The same biomedical concept can appear multiple times across articles and
sections, so this table stores mentions rather than a global concept catalog.

`entity_normalizations` stores the output of entity linking / normalization
methods such as Gilda or QuickUMLS. Normalization results are kept separate
from extracted mentions so multiple methods can be compared against the same
`extracted_entities` row.

`entity_normalization_reviews` stores human review decisions for normalization
results. This keeps manual labels such as `correct`, `broad`, `wrong`, and
`unsure` separate from the normalizer's original `match_status`.

Suggested `entity_normalization_reviews.review_status` values are:

- `correct`: the normalized concept is an appropriate match for the extracted
  entity mention in context.
- `broad`: the normalized concept is related but too general, such as mapping a
  phrase about uric acid production to the broader concept `uric acid`.
- `wrong`: the normalized concept is incorrect for the mention or context.
- `unsure`: the reviewer cannot confidently decide from the available evidence.

These human review labels are intentionally separate from
`entity_normalizations.match_status`, which records the normalizer's automatic
decision such as accepted, needs review, variant match, or unresolved. The human
labels are used for later error analysis and method evaluation.

TODO: Add relation-level human review later. A future review table should
separately assess whether an extracted exposure-outcome relation, exposure
entity, outcome entity, effect sign, and evidence span are correct.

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

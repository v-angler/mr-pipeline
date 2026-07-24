# WebUI Workflow TODO

## Progress Pages

MR batch, evidence-context, and full-pipeline work now use persisted local jobs
with restart recovery, observable stage/item progress, and cooperative
cancellation. Remaining progress work:

- Database Extraction: literature/section progress, extracted relation/entity
  counts, normalization sub-step progress when enabled, and failure details.
- Normalization: entity-level progress, accepted/unresolved counts, worker
  count, AI/Gilda retry counts, and memory/error diagnostics.
- Single MR Analysis: trait-search progress, dataset review state, MR method
  stage progress when enabled, and persisted MR run link.
- Literature Retrieval: PMID fetch progress, PMC/full-text fetch progress,
  stored record counts, and provider error details.
- Plain Text Preview Extraction: preview-only progress for slow AI extractors.

## MR Batch Follow-Ups

- Allow relations without entity normalization to run MR using extracted
  entity text plus evidence context.
- Add provider-aware rate limiting and retry/backoff for OpenGWAS and AI calls.
- Add finer-grained cancellation checks inside individual provider calls.

## Pipeline Workflow Follow-Ups

- Add incremental extraction/normalization matching so database extraction does
  not always reprocess every stored literature section.
- Add an automated retry/resolution queue for unresolved entity normalizations
  and uncertain GWAS trait matches.
- Add aggregate quality dashboards for extraction confidence, normalization
  acceptance, MR trait-match status, and MR method result availability.

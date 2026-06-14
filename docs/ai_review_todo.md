# AI Review TODO

Manual review is not planned for this project. Review steps should be handled
by AI components with structured outputs that can be inspected, rerun, and
compared across methods.

## Planned AI Review Targets

- Entity normalization: decide whether a grounding result matches the mention in
  context, is too broad, is wrong, or has no suitable candidate.
- Exposure-outcome relations: check whether the exposure, outcome, effect sign,
  and evidence span are supported by the source text.
- GWAS trait matching: choose the most suitable GWAS dataset for each normalized
  exposure or outcome, or return no match when candidates are unsuitable.
- MR results: summarize whether the accepted datasets, instrument count,
  harmonization output, method estimates, and diagnostics support a usable MR
  interpretation.

## Design Notes

- AI review should use existing extracted evidence and database provenance.
- AI review should return JSON only, with explicit status, confidence, and a
  short reasoning summary.
- AI review should not invent ontology identifiers, GWAS dataset identifiers,
  SNPs, evidence text, or MR estimates.
- Human-facing WebUI pages should display AI review decisions and source data,
  but should not collect manual labels.

## Open Implementation Work

- Split AI-assisted entity normalization `unresolved` statuses later if needed,
  such as rejected, no-match, uncertain, or retry-exhausted.
- Design an extraction/normalization matching mechanism for reruns so Database
  Extraction can skip or reuse records, sections, mentions, and normalized
  concepts that have already been processed when the source text and relevant
  configuration have not changed.
- Add task prompts for relation review and MR result interpretation under
  `config/ai_prompts.yml`.
- Add a shared AI review service that can be called by extraction,
  normalization, GWAS trait matching, MR analysis, and WebUI.
- Decide whether AI review outputs need dedicated SQLite tables or can initially
  be stored in existing JSON/config/result fields.
- Add WebUI display panels for AI review summaries once the service exists.

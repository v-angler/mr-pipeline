# MR Analysis Design Notes

## Analysis Levels

MR analysis has three separate levels in this project:

1. Trait matching maps extracted exposure/outcome entities to accepted GWAS
   datasets and chooses a preferred dataset for the current default run.
2. MR run planning combines accepted exposure datasets and accepted outcome
   datasets into dataset pairs.
3. MR execution selects SNP instruments from one exposure GWAS dataset, fetches
   those SNP associations from one outcome GWAS dataset, harmonizes alleles, and
   runs configured MR methods.

Accepted GWAS datasets are not the same as SNP instruments. A dataset pair is
the unit for one MR run; SNPs are the instruments used inside that run.

## Dataset Pair Strategies

After AI trait review returns accepted exposure and outcome datasets, each side
also has a preferred dataset. The current WebUI default run uses those preferred
datasets. As batch execution matures, the workflow can build exposure x outcome
dataset pairs from all accepted datasets. The pair execution strategy decides
which pairs become MR runs.

Planned strategies:

- `ai_best_match`: default strategy. Ask AI to choose the best dataset pair from
  accepted candidates using trait fit, ancestry/population compatibility,
  sample size, metadata completeness, and MR suitability.
- `top_ranked_pair`: choose the highest-ranked exposure dataset and highest-ranked
  outcome dataset using deterministic scores.
- `all_accepted_pairs`: run every accepted exposure/outcome dataset pair.
- `same_population_pairs`: run accepted pairs whose provider population labels
  are compatible, leaving mismatched ancestry pairs for separate analysis.

The AI trait reviewer should not invent GWAS identifiers and should not choose a
preferred dataset outside the accepted candidate lists. It should return both an
accepted/rejected summary and a separate short reason for the preferred dataset.
When full dataset-pair planning is implemented, `ai_best_match` should choose
which accepted pair or pairs to run first; it should not change which individual
GWAS datasets were accepted during trait matching.

## Trait Query Planning

GWAS trait matching starts with AI query generation when an AI client is
available. The generated queries are combined with deterministic fallback
queries from the extracted entity text and normalized name. Broad fallback
queries are kept in query metadata and searched after preferred queries.

If the first search produces no candidates, or AI review returns `no_match` or
`uncertain`, the workflow can run AI query refinement for a limited number of
rounds. Refined queries are searched and merged with the previous candidates
before trait review is rerun.

By default, each AI query generation or refinement step searches at most 5
queries, and query refinement runs at most 3 rounds. These values live under
`gwas.trait_search.max_generated_queries` and
`gwas.trait_search.max_refinement_rounds`; the WebUI can override them for one
run.

Short trait labels are not treated as substring matches. For example, `ON`
should not be ranked as a strong candidate for `uric acid production` just
because the letters appear inside `production`.

AI trait review cannot promote a local `weak_candidate` to a selected MR
dataset. If all AI-accepted candidates are below the local candidate threshold,
the workflow records `no_match` and stops or retries query refinement.

TODO: MR batch readiness currently requires normalized exposure and outcome
names. Add a fallback mode for relations without entity normalization so they
can still run MR trait matching from extracted entity text plus evidence
context.

## Trait Candidate Scores

The `Score` shown for top GWAS trait candidates is a local ranking score, not an
OpenGWAS score and not an MR estimate. The scoring structure stays in code, but
the numeric weights live under `gwas.trait_search.scoring` in `config/default.yml`
so they can be tuned without changing Python code. AI review still makes the
semantic accept/reject and preferred-dataset decision after rule-based ranking.

## Persistence

One `mr_run` represents one exposure/outcome GWAS dataset pair. The
`mr_gwas_dataset_selections` table stores the two dataset members used by that
run, one exposure row and one outcome row. Accepted candidate sets are reviewed
first; the dataset-pair execution strategy decides which accepted exposure and
outcome datasets become MR runs.

`mr_runs.relation_id` is optional. Runs started from a persisted
exposure-outcome relation keep that relation as provenance and are saved by
default in the WebUI. Manual MR runs can also be saved; their typed
exposure/outcome labels and evidence context are stored in `mr_runs.config_json`.

The `mr_gwas_dataset_selections.match_status` value describes the reviewed
selection status for that role in the run:

- `selected`: this dataset was selected for the MR run.
- `uncertain`: a dataset was retained for traceability, but the match should be
  treated as uncertain and should not be used for high-confidence conclusions.
- `no_match`: no suitable dataset was found. Because `gwas_dataset_id` is
  required, this status is normally represented at the workflow or `mr_runs`
  status level rather than as a row in `mr_gwas_dataset_selections`.

Candidate-scoring statuses such as `candidate` and `weak_candidate` belong to
the pre-review ranked candidate list. They can be stored inside `query_json` for
traceability, but they should not be used as final
`mr_gwas_dataset_selections.match_status` values.

OpenGWAS API response caching and database persistence are separate concerns.
The `.cache/mr-pipeline/opengwas` directory stores raw provider API responses
and can be deleted to force fresh requests. The `gwas_datasets` table stores
provider dataset metadata that the project has selected or used, so MR runs can
be traced back to stable provider dataset IDs.

In `gwas_datasets`, `metadata_json` stores extra metadata returned by the
provider that is not promoted into dedicated columns. For OpenGWAS this can
include fields such as notes, publication details, release-specific flags, and
other provider-specific values. The `population` column is provider metadata;
the WebUI can use known local values as suggestions, while `ALL` is only a UI
preference that means no population filter is applied.

Accepted candidate sets can initially be stored in run configuration or review
metadata. A dedicated table for accepted candidate sets can be added later if
batch planning and reruns need first-class persistence.

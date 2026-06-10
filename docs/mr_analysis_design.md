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

## Trait Candidate Scores

The `Score` shown for top GWAS trait candidates is a local ranking score, not an
OpenGWAS score and not an MR estimate. The scoring structure stays in code, but
the numeric weights live under `gwas.trait_search.scoring` in `config/default.yml`
so they can be tuned without changing Python code. AI review still makes the
semantic accept/reject and preferred-dataset decision after rule-based ranking.

## Persistence

One `mr_run` represents one exposure/outcome GWAS dataset pair. The
`mr_gwas_dataset_selections` table stores the two dataset members used by that
run, one exposure row and one outcome row.

Accepted candidate sets can initially be stored in run configuration or review
metadata. A dedicated table for accepted candidate sets can be added later if
batch planning and reruns need first-class persistence.

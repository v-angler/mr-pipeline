# Getting Started

This guide covers the local setup needed to run the biomedical literature
retrieval prototype and inspect the generated SQLite database.

## Environment

Create the project environment from `environment.yml`:

```bash
conda env create -f environment.yml
conda activate mr-pipeline
```

If the environment already exists, update it instead:

```bash
conda env update -f environment.yml
```

Register the environment as a Jupyter kernel:

```bash
python -m ipykernel install --user --name mr-pipeline --display-name "Python (mr-pipeline)"
```

## Configuration

Create a local configuration file:

```bash
cp config/local.example.yml config/local.yml
```

Most users should only edit `config/local.yml`. This file is ignored by Git and
is intended for local credentials, paths, and run limits.

## NCBI Access

The literature retrieval notebook uses NCBI E-utilities to query PubMed and PMC.
Set your email in `config/local.yml` so requests can be associated with a
contact address:

```yaml
literature:
  email: your.email@example.com
  ncbi_api_key: replace-me
```

An NCBI API key is optional for small test runs, but recommended for better
throughput and fewer rate-limit issues. Create one at
<https://account.ncbi.nlm.nih.gov>, then go to Account Settings > API Key
Management and copy the key into `literature.ncbi_api_key`.

## Literature Retrieval

Create a local notebook from the tracked template:

```bash
cp tests/literature_retrieval.example.ipynb tests/literature_retrieval.ipynb
```

Edit and run `tests/literature_retrieval.ipynb`, not the `.example.ipynb`
template. The local notebook is ignored by Git so execution outputs, local
paths, and credentials are not committed.

Open the local notebook:

```text
tests/literature_retrieval.ipynb
```

Select the `Python (mr-pipeline)` kernel. In the practical run cell, set the
search term directly in the notebook:

```python
QUERY = "mendelian randomization"
MAX_RECORDS = 10
RUN_NETWORK = True
```

The notebook saves standardized records to `data/pipeline.db` when
`SAVE_TO_DATABASE` is enabled.

## Database Browsing

After records have been saved to `data/pipeline.db`, inspect the database with
Datasette:

```bash
datasette data/pipeline.db
```

Datasette starts a local web interface for browsing tables, filtering records,
and running SQL queries against the generated SQLite database.

# MR Analysis Environment Notes

The first MR analysis implementation is planned as Python-first:

```text
OpenGWAS API / ieugwaspy
-> pandas tables
-> Genal
-> SQLite
-> notebooks and WebUI
```

`environment.yml` therefore installs the Python packages needed for that path:

- `ieugwaspy`: Python wrapper for querying IEU OpenGWAS API data.
- `genal-python`: Python package imported as `genal` for GWAS summary-data
  processing, clumping, harmonization, MR methods, and sensitivity analyses.

Genal may require PLINK v2.0 and reference data for LD-based operations such as
clumping or proxy lookup. Keep those as local setup concerns for now rather
than adding a system-specific binary path to the project configuration.

TwoSampleMR remains a possible reference backend later, but it is not part of
the base environment yet. Adding R and GitHub-installed MR packages now would
make the early project environment heavier before the MR analysis adapter is
implemented.

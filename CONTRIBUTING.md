# Contributing

Use Python 3.10 and create the Conda environment from `environment.yml`.

Before opening a change, run:

```bash
pytest -m "not live_ai" --cov
black --check <changed-python-files>
flake8 <changed-python-files> --max-line-length=88 --extend-ignore=E203,W503
python -m compileall -q src tests
```

Live provider probes are release checks and must not be added to the offline
test suite. Never commit `config/local.yml`, API keys, databases, caches, or
generated reports.

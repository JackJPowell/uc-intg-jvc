# Code Style

- Code line length: 120
- Use double quotes as default (don't mix and match for simple quoting, checked with pylint).
- Configuration:
    - `.pylint.rc` for pylint
    - `setup.cfg` for flake8 and isort

## Tooling

Install all code linting tools:

```shell
uv sync --locked
```

### Verify

Run the existing style checks locally:
```shell
uv run --locked pylint intg-jvc
uv run --locked flake8 intg-jvc --count --show-source --statistics
uv run --locked isort intg-jvc/. --check --verbose
uv run --locked black intg-jvc --check --verbose --line-length 120
```

Linting integration in PyCharm/IntelliJ IDEA:
1. Install plugin [Pylint](https://plugins.jetbrains.com/plugin/11084-pylint)
2. Open Pylint window and run a scan: `Check Module` or `Check Current File`

### Format Code
```shell
uv run --locked black intg-jvc --line-length 120
```

PyCharm/IntelliJ IDEA integration:
1. Go to `Preferences or Settings -> Tools -> Black`
2. Configure:
- Python interpreter
- Use Black formatter: `On code reformat` & optionally `On save`
- Arguments: `--line-length 120`

### Sort Imports

```shell
uv run --locked isort intg-jvc/.
```

### Regression tests

Run the entity and projector behavior tests without a physical projector:

```shell
uv run --locked python -m unittest discover -s tests -v
```

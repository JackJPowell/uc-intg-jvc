# Code Style

- Code line length: 120
- Use double quotes as default.
- Ruff, ty, and pytest are configured in `pyproject.toml`.

## Tooling

Install the `dev` group, which includes `test`, `lint`, `typing`, and `build`:

```shell
uv sync --locked
```

### Verify

Run lint and type checks locally:
```shell
uv run --locked ruff check intg-jvc tests
uv run --locked ruff format --check intg-jvc tests
uv run --locked ty check
```

### Format Code
```shell
uv run --locked ruff format intg-jvc tests
```

### Sort Imports

```shell
uv run --locked ruff check --select I --fix intg-jvc tests
```

### Regression tests

Run the entity and projector behavior tests without a physical projector:

```shell
uv run --locked pytest
```

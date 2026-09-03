# Project development

This is a Python project managed with uv.

## Environment

- Use `uv` for dependency management.
- Do not use `pip install` directly.
- Add runtime dependencies with `uv add`.
- Add development dependencies with `uv add --dev`.
- Run Python tools through `uv run`.

## Common commands

- Install/sync environment: `uv sync`
- Run tests: `uv run pytest`
- Lint: `uv run ruff check .`
- Format: `uv run ruff format .`

## Dependency files

- `pyproject.toml` defines project dependencies.
- `uv.lock` must be committed when dependency resolution changes.
- Do not manually edit `uv.lock`.

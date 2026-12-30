# Contributing to MCP AutoPage

Use CPython 3.11+ and [uv](https://docs.astral.sh/uv/). Each checkout is self-contained.
Run from its root in a fresh clone. The lock records the development environment.
Use an available interpreter in place of 3.13 if needed.

```sh
python -m pip install uv==0.14.0
uv sync --locked --python 3.13
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
uv run python -m build
uv run twine check --strict dist/*
```

Keep public signatures typed and document behavior changes in both READMEs and the changelog.
Include a regression test for fixes. Use synthetic fixtures, no live accounts or tokens.
Run the examples against an installed wheel before release. Refresh `uv.lock` with
`uv lock` if you change dependencies. CI checks Python 3.11 and 3.15 and never publishes.

## Manual releases

The separate [publish workflow](.github/workflows/publish.yml) runs only on manual dispatch
from `main`. Leave the upload option unchecked to build and test without publishing.
For a release, verify the project version and changelog and enable the upload option.
The publish job uses the `pypi` environment and [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/).
Do not commit or share an API token.

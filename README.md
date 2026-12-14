# labsheet
Extracts lab test results from PDFs and photos into a before/after comparison sheet, flags uncertain values for human review, and measures its own accuracy and resistance to prompt injection. Built on synthetic data.

## Getting started

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run labsheet --help
uv run pytest
```

Authentication uses the default mechanism of the `anthropic` SDK: run `ant auth login` locally
(short-lived token, no API key needed), or set `ANTHROPIC_API_KEY` in your environment
(see `.env.example`). The key is never stored in the repo or written to logs.

Settings, including model names, live in `config.yaml`.

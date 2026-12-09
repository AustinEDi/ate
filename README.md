# Atë

A polite page-fetching service for AI and local LLMs. Any program (a local model,
Claude, market_intel, Opint) asks Atë for a page and gets clean, predictable results.

Atë's job is to be a good web citizen that rarely gets limited: cache first, per-domain
pacing, APIs where they exist, and an honest `blocked` status instead of fighting a site.

## Status

Step 1 of the build: package scaffold, the shared fetcher interface, the plain HTTP
fetcher and a CLI. Standard library only, no browser, light enough for Termux.

Planned next: extractor (HTML to markdown), cache, per-domain governor, API layer.

## Install (Termux Debian / Linux / Windows)

```bash
python -m venv ~/ate-venv
source ~/ate-venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check
```

## Use

```bash
ate fetch https://example.com            # body to stdout, summary to stderr
ate fetch https://example.com --json     # full result as JSON
ate fetch https://example.com --timeout 10 --max-bytes 500000
```

Exit code is 0 when the status is `ok`, 1 otherwise, 2 for bad configuration.

Environment overrides: `ATE_USER_AGENT`, `ATE_TIMEOUT` (seconds), `ATE_MAX_BYTES`.

## Result

Every fetch returns a `FetchResult`:

| field | meaning |
| --- | --- |
| `status` | `ok`, `blocked` (401/403/407/429), `empty`, or `error` |
| `tier` | which fetcher served it (`http` for now) |
| `reason` | why it was not `ok` |
| `body` | page text, capped at `max_bytes` (`truncated` says if it was cut) |
| `url`, `final_url`, `http_status`, `content_type`, `fetched_at`, `elapsed_ms` | request details |

Fetchers never raise for network or HTTP problems; they report them in the result.

## Layout

```
src/ate/
  models.py        FetchResult, FetchStatus
  config.py        Config (+ environment overrides)
  fetchers/
    base.py        Fetcher interface (all tiers implement this)
    http.py        plain HTTP fetcher
  cli.py           `ate fetch <url>`
tests/             run against a local test server, no internet needed
```

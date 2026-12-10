# Atë

A polite page-fetching service for AI and local LLMs. Any program (a local model,
Claude, market_intel, Opint) asks Atë for a page and gets clean, predictable results.

Atë's job is to be a good web citizen that rarely gets limited: cache first, per-domain
pacing, APIs where they exist, and an honest `blocked` status instead of fighting a site.

## Status

- Step 1: package scaffold, the shared fetcher interface, the plain HTTP fetcher, a CLI.
- Step 2: extractor. Raw HTML in, clean markdown plus metadata and links out.

Standard library only, no browser, light enough for Termux.

Planned next: cache, per-domain governor, block/empty-page detection, API layer.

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
ate fetch https://example.com            # clean markdown to stdout, summary to stderr
ate fetch https://example.com --raw      # the original HTML, no extraction
ate fetch https://example.com --json     # result + extracted page as JSON
ate fetch https://example.com --timeout 10 --max-bytes 500000
```

Exit code is 0 when the status is `ok` and the page has readable text, 1 otherwise
(blocked, error, or a page that is empty without a browser), 2 for bad configuration.

In `--json` the raw `body` is left empty (the markdown is in `page.markdown`); add `--raw`
to keep the body and skip extraction.

## Extractor

`extract(html, url)` returns a `Page`:

| field | meaning |
| --- | --- |
| `markdown` | main content: headings, paragraphs, lists, tables, code, quotes, links |
| `title`, `description`, `author`, `published`, `language`, `site_name`, `canonical_url` | page facts from meta tags |
| `links` | links found in the main content, absolute and de-duplicated |
| `word_count` | words in the markdown |

It drops scripts, styles, menus, headers/footers, hidden elements, cookie banners and
similar boilerplate, prefers `<main>` or a single `<article>`, and never raises on bad HTML.
A page that is only a JavaScript shell gives empty markdown.

Environment overrides: `ATE_USER_AGENT`, `ATE_TIMEOUT` (seconds), `ATE_MAX_BYTES`.

## Result

Every fetch returns a `FetchResult`:

| field | meaning |
| --- | --- |
| `status` | `ok`, `blocked` (401/403/407/429), `empty`, or `error` |
| `tier` | which fetcher served it (`http` for now) |
| `reason` | why it was not `ok` |
| `body` | raw page text, capped at `max_bytes` (`truncated` says if it was cut) |
| `url`, `final_url`, `http_status`, `content_type`, `fetched_at`, `elapsed_ms` | request details |

Fetchers never raise for network or HTTP problems; they report them in the result.

## Layout

```
src/ate/
  models.py        FetchResult, FetchStatus
  config.py        Config (+ environment overrides)
  extract.py       HTML to markdown, metadata, links (Page)
  fetchers/
    base.py        Fetcher interface (all tiers implement this)
    http.py        plain HTTP fetcher
  cli.py           `ate fetch <url>`
tests/             run against a local test server, no internet needed
```

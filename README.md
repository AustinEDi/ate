# Atë

A polite page-fetching service for AI and local LLMs. Any program (a local model,
Claude, market_intel, Opint) asks Atë for a page and gets clean, predictable results.

Atë's job is to be a good web citizen that rarely gets limited: cache first, per-domain
pacing, APIs where they exist, and an honest `blocked` status instead of fighting a site.

## Status

- Step 1: package scaffold, the shared fetcher interface, the plain HTTP fetcher, a CLI.
- Step 2: extractor. Raw HTML in, clean markdown plus metadata and links out.
- Step 3: cache. Repeat requests are answered from a local SQLite file, not the web.

Standard library only, no browser, light enough for Termux.

Planned next: per-domain governor, block/empty-page detection, API layer.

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
ate fetch https://example.com --refresh  # skip the cached copy, store the new one
ate fetch https://example.com --no-cache # do not read or write the cache
ate fetch https://example.com --ttl 600  # keep this page fresh for 10 minutes
ate cache stats                          # path, entries, size
ate cache purge                          # remove expired entries
ate cache clear                          # remove everything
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

Environment overrides: `ATE_USER_AGENT`, `ATE_TIMEOUT` (seconds), `ATE_MAX_BYTES`,
`ATE_CACHE` (`on`/`off`), `ATE_CACHE_PATH`, `ATE_CACHE_TTL` (seconds), `ATE_NEGATIVE_TTL`
(seconds), `ATE_CACHE_MAX_MB`.

## Cache

Every fetch goes through the cache first (`CachedFetcher` wraps any fetcher):

- Successful pages stay fresh for `ATE_CACHE_TTL` (default 1 hour).
- `blocked` and `empty` results are remembered for `ATE_NEGATIVE_TTL` (default 5 minutes),
  so Atë does not keep asking a site that just refused it. Network errors are never cached.
- URLs are normalised for the cache key: scheme and host lower-cased, default ports,
  fragments and tracking parameters (`utm_*`, `fbclid`, `gclid`, ...) dropped.
- The file is capped at `ATE_CACHE_MAX_MB` (default 50). Bodies are stored compressed and
  the least recently used pages are evicted first.
- Default location: `~/.cache/ate/cache.db` (or `$XDG_CACHE_HOME/ate/`, `%LOCALAPPDATA%\ate\`
  on Windows). A corrupt file is moved to `cache.db.bad` and rebuilt; an unusable location
  only prints a warning, and fetching carries on without a cache.
- A cached result has `tier` = `cache` and `origin_tier` = the tier that fetched it;
  `fetched_at` is when the page was originally fetched.
- Per-domain lifetimes are supported by `CachePolicy(domain_ttls={"example.com": 300})`
  (covers subdomains, `0` means never cache); a config file for them comes with the governor.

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
  cache.py         SQLite cache, TTL policy, eviction
  urls.py          URL normalisation and domain helpers
  fetchers/
    base.py        Fetcher interface (all tiers implement this)
    http.py        plain HTTP fetcher
    cached.py      cache wrapper around any fetcher
  cli.py           `ate fetch <url>`
tests/             run against a local test server, no internet needed
```

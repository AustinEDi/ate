# Atë

A polite page-fetching service for AI and local LLMs. Any program (a local model,
Claude, market_intel, Opint) asks Atë for a page and gets clean, predictable results.

Atë's job is to be a good web citizen that rarely gets limited: cache first, per-domain
pacing, APIs where they exist, and an honest `blocked` status instead of fighting a site.

## Status

- Step 1: package scaffold, the shared fetcher interface, the plain HTTP fetcher, a CLI.
- Step 2: extractor. Raw HTML in, clean markdown plus metadata and links out.
- Step 3: cache. Repeat requests are answered from a local SQLite file, not the web.
- Step 4: governor. robots.txt, per-site pacing and back-off, and per-domain rules.
- Step 8: Python client (`Ate`, `AteClient`) and `ate batch` for many URLs at once.
- Step 7: MCP server (`ate mcp`) so Claude and other MCP clients can call Atë as a tool.
- Step 6: HTTP API (`ate serve`) so Claude, a local LLM or any script can fetch through Atë.
- Step 5: block detection. Challenge pages, captchas, access-denied and login walls, and
  empty JavaScript shells are reported as such instead of being passed off as content.

Standard library only, no browser, light enough for Termux.

Planned next: browser fetcher on a Linux machine.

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
ate domains                              # show the per-domain rules in effect
ate domains https://news.example.com/x   # ...and the rule that applies to this URL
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
| `links` | links found in the main content, absolute and de-duplicated (images and media are left out) |
| `word_count` | words in the markdown |

It drops scripts, styles, menus, headers/footers, hidden elements, cookie banners and
similar boilerplate, prefers `<main>` or a single `<article>`, and never raises on bad HTML.
A page that is only a JavaScript shell gives empty markdown.

Environment overrides: `ATE_USER_AGENT`, `ATE_TIMEOUT` (seconds), `ATE_MAX_BYTES`,
`ATE_CACHE` (`on`/`off`), `ATE_CACHE_PATH`, `ATE_CACHE_TTL` (seconds), `ATE_NEGATIVE_TTL`
(seconds), `ATE_CACHE_MAX_MB`, `ATE_MIN_DELAY` (seconds, 0 allowed), `ATE_MAX_WAIT` (seconds),
`ATE_MAX_CONCURRENCY`, `ATE_ROBOTS` (`on`/`off`), `ATE_DETECT` (`on`/`off`), `ATE_ALLOW_PRIVATE` (`on`/`off`, API only), `ATE_API_TOKEN`,
`ATE_DOMAINS_FILE`.

## Cache

Every fetch goes through the cache first (`CachedFetcher` wraps any fetcher):

- Successful pages stay fresh for `ATE_CACHE_TTL` (default 1 hour).
- `blocked`, `empty` and not-found (404/410) results are remembered for `ATE_NEGATIVE_TTL`
  (default 5 minutes), so Atë does not keep asking a site that just refused it. Network
  errors and server errors (5xx) are never cached, and neither are refusals made by Atë's
  own governor (they describe the moment, not the page).
- URLs are normalised for the cache key: scheme and host lower-cased, default ports,
  fragments and tracking parameters (`utm_*`, `fbclid`, `gclid`, ...) dropped.
- The file is capped at `ATE_CACHE_MAX_MB` (default 50). Bodies are stored compressed and
  the least recently used pages are evicted first.
- Default location: `~/.cache/ate/cache.db` (or `$XDG_CACHE_HOME/ate/`, `%LOCALAPPDATA%\ate\`
  on Windows). A corrupt file is moved to `cache.db.bad` and rebuilt; an unusable location
  only prints a warning, and fetching carries on without a cache.
- A cached result has `tier` = `cache` and `origin_tier` = the tier that fetched it;
  `fetched_at` is when the page was originally fetched.
- Per-domain lifetimes come from the domain rules file (see Governor), or in code from
  `CachePolicy(domain_ttls={"example.com": 300})` (covers subdomains, `0` means never cache).

## Governor

Every request that is not answered from the cache passes through the governor
(`GovernedFetcher` wraps any fetcher). The order of checks is: domain rules, robots.txt,
then the paced request. Anything refused comes back as `status: blocked`, `tier: governor`,
with a `reason`, and never touches the site.

- **robots.txt** is read once per site per hour (and kept in the cache between runs).
  Parsing follows RFC 9309, including the `*` and `$` wildcards and longest-match-wins.
  A missing file (4xx) means everything is allowed; a struggling site (429/5xx) is left
  alone for 5 minutes; a connection failure allows the request and asks again next time.
  Switch it off with `ATE_ROBOTS=off`, or for one site with `"robots": false` in the rules.
- **Pacing:** one request at a time per site, `ATE_MIN_DELAY` seconds (default 1) plus up to
  50% random jitter between requests, and a site's own `Crawl-delay` if it is longer.
  At most `ATE_MAX_CONCURRENCY` (default 4) requests run at once across all sites.
- **Back-off:** a `blocked` answer, a 429 or a 503 slows that site down: it honours
  `Retry-After` (up to an hour) or backs off 5, 10, 20, ... seconds (up to 5 minutes), and
  a good answer resets it.
- **Never hangs:** if the wait would be longer than `ATE_MAX_WAIT` (default 30 s), or too
  many requests are queued for one site, the caller gets `blocked` with `retry_after` set.
  The pacing state lives in the running process, so a single `ate fetch` never waits; the
  future API server will keep it between requests.

### Domain rules

Optional file, default `~/.config/ate/domains.json` (`ATE_DOMAINS_FILE` to move it):

```json
{
  "*":            {"min_delay": 2},
  "example.com":  {"min_delay": 5, "cache_ttl": 600},
  "private.org":  {"blocked": true},
  "friendly.io":  {"robots": false}
}
```

A rule covers the domain and its subdomains; the most specific rule wins, field by field,
and `"*"` applies to everything else. Settings: `min_delay` (seconds), `cache_ttl` (seconds,
`0` = never cache), `blocked` (refuse every request), `robots` (`false` skips robots.txt).
A mistake in the file is reported with its name and setting, and nothing is fetched.
`ate domains [url]` shows what is in effect.

## HTTP API

```
ate serve                     # http://127.0.0.1:8787
export ATE_API_TOKEN=...      # required to listen beyond this machine
ate serve --host 0.0.0.0 --port 8787
```

| call | what it does |
| --- | --- |
| `GET /health` | liveness and version, no token needed |
| `GET /fetch?url=...&raw=1&refresh=1&max_chars=N` | fetch one page |
| `POST /fetch` with `{"url": "...", "raw": false, "refresh": false, "max_chars": 0}` | same, as JSON |
| `GET /stats` | cache numbers |

`/fetch` answers with the same JSON as `ate fetch --json`, plus `markdown_truncated`. A fetch
that finished is always HTTP 200: read `status` and `kind` in the JSON (`ok`, `blocked`,
`empty`, `error`). HTTP errors mean a bad call: 400, 401 (token), 404, 405, 411/413, 503
(more than 32 requests in flight; retry).

```
curl -H "Authorization: Bearer $ATE_API_TOKEN" \
  "http://127.0.0.1:8787/fetch?url=https://example.com/&max_chars=4000"
```

Safety: it listens on 127.0.0.1 by default and refuses to listen elsewhere without a token.
Because a fetch service can be pointed at your own network, requests to loopback, private,
link-local and other non-public addresses (also via redirects, and also for pages already in
the cache) come back as `blocked`, `kind=private`. `--allow-private` or `ATE_ALLOW_PRIVATE=on`
lifts that. The name is resolved by the check and again by the HTTP client, so keep the API
on a network you trust. The server keeps pacing state, so one site is never hit faster than
its delay however many callers there are.

## Use from Python

```python
from ate import Ate, AteClient

with Ate() as ate:  # Atë inside your program, no server needed
    page = ate.fetch("https://example.com/")
    if page.ok:
        print(page.title, page.markdown)

client = AteClient("http://127.0.0.1:8787", token="...")  # or a running `ate serve`
pages = client.fetch_many(urls, workers=4)  # same order as `urls`
```

Both give `Fetched` objects: `ok`, `status`, `kind`, `markdown`, `title`, `page` (title,
links, ...), `result` (the full `FetchResult`). A page that cannot be read never raises; check
`ok`, or call `.require()` to raise `FetchFailedError` with the reason. `AteClient` raises
`AteClientError` only when the server cannot be reached or rejects the call (wrong token, bad
request). `AteClient` reads `ATE_URL` and `ATE_API_TOKEN` when you do not pass them.
`fetch_many` never raises; a failed call becomes a `Fetched` with status `error`, kind `client`.

`Ate()` uses the same settings, cache and domain rules as the CLI. Pass `guard=True` to refuse
private addresses, as the API does.

Pacing still applies: `fetch_many` overlaps different sites, but never sends two requests to one
site at once, so 50 URLs on one site are spread out politely.

### Batch from the shell

```
ate batch urls.txt > pages.jsonl          # one URL per line, # starts a comment
cat urls.txt | ate batch - --workers 8 --max-chars 4000
```

One JSON object per line, in the order of the URLs (the same shape as `ate fetch --json`).
Exit code 0 when every URL was read, 1 when any was not, 2 for a usage error. Up to 1000 URLs.

## MCP server

`ate mcp` speaks the Model Context Protocol over stdin/stdout, so an MCP client starts it
itself; there is no port and no token. Tools: `fetch_page` (`url`, `max_chars` up to 100000
with 20000 by default, `refresh`, `include_links`) and `cache_stats`. A blocked or empty page
comes back as a tool error with the reason and a hint. Page text is labelled as untrusted web
data. Like the API, it refuses private addresses unless you pass `--allow-private`.

Claude Code:

```
claude mcp add ate -- /path/to/ate-venv/bin/ate mcp
```

Claude Desktop (`claude_desktop_config.json`) and most other clients:

```
{ "mcpServers": { "ate": { "command": "/path/to/ate-venv/bin/ate", "args": ["mcp"] } } }
```

Use the full path to the `ate` script inside your virtualenv. Atë's `ATE_*` settings are read
from the client's environment (add an `"env"` block to set them).

## Block detection

Many sites answer a bot with HTTP 200 and a page that says "just a moment" or "verify you
are human". Atë looks at every successful HTML page and reports what it really is:

| `kind` | status | meaning |
| --- | --- | --- |
| `challenge` | blocked | bot-check page (Cloudflare, Imperva, PerimeterX, DataDome, Akamai, ...) |
| `captcha` | blocked | a captcha wall |
| `denied` | blocked | "Access denied" / "403 Forbidden" served as a normal page |
| `login` | blocked | a login form instead of the content |
| `javascript` | empty | a shell that needs JavaScript to show anything |
| `empty` | empty | no readable text |

Detection only fires on short pages (a long article that mentions a captcha is content),
and the body is kept so you can inspect it. Challenge, captcha and denied pages make the
governor back off from that site; a login wall does not. Atë does not try to solve or get
around any of these: it reports them honestly. Turn detection off with `ATE_DETECT=off` or
`ate fetch --no-detect`.

`kind` is also set for other non-ok results: `rate_limited`, `forbidden`, `auth`,
`proxy_auth`, `robots`, `rules`, `busy`, `backoff`, `private`.

The cache format changed in this step; an older cache file is rebuilt automatically.

## Result


Every fetch returns a `FetchResult`:

| field | meaning |
| --- | --- |
| `status` | `ok`, `blocked` (401/403/407/429), `empty`, or `error` |
| `tier` | which fetcher served it (`http` for now) |
| `reason` | why it was not `ok` |
| `kind` | short machine-readable reason (see Block detection) |
| `retry_after` | seconds the site asked us to wait, or how long Atë is backing off |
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
  governor.py      per-site pacing, back-off, concurrency limit
  robots.py        robots.txt parser (RFC 9309) and per-site checker
  domains.py       per-domain rules file
  client.py        Ate (in-process) and AteClient (HTTP) for Python programs
  api.py           HTTP API server
  mcp.py           MCP server over stdio
  stack.py         builds the fetcher chain for the CLI and API
  netguard.py      refuses non-public addresses for the API
  detect.py        block-page and empty-page classifier
  urls.py          URL normalisation and domain helpers
  fetchers/
    base.py        Fetcher interface (all tiers implement this)
    http.py        plain HTTP fetcher
    cached.py      cache wrapper around any fetcher
    checked.py     block/empty detection wrapper around any fetcher
    governed.py    rules + robots.txt + pacing wrapper around any fetcher
  cli.py           `ate fetch <url>`
tests/             run against a local test server, no internet needed
```

# Changelog

## 0.2.0 - 2026-12-29

### Changed behaviour (read this before upgrading)

- **A robots.txt that answers 408 or 429 now blocks the host** for the run.
  It used to be read as "no robots.txt, everything is allowed".
- **`User-agent` groups in robots.txt match the exact product token**, not a
  substring. `User-agent: kit` used to apply to `scrapekit`; it no longer does.
  A group now applies when its name equals the leading run of letters, `-` and
  `_` of your `user_agent`, compared without case. Recipes whose user agent
  relied on a partial match fall back to the `*` group.
- **A `Crawl-delay` above `request.max_crawl_delay` (default 60 s) skips the
  host**, with the reason in the progress output and the report. Before, the
  run waited that long between requests, so `Crawl-delay: 1e9` hung it. Raise
  the setting (up to 3600) to crawl such a site slowly.
- **URLs with credentials (`user:password@host`) are rejected.** A start URL
  of that form is a validation error; in links and redirects it is not
  followed. They used to be requested, and written to the report and cache.
- **Numbers in recipes have upper bounds** and must be finite, and a
  `pagination.template` that leaves the allowed hosts is a validation error
  (it used to be skipped at run time). Recipes with, for example,
  `retries: 50` or `timeout: .inf` are now rejected by `check`. The limits are
  listed in the README.
- **robots.txt is retried** like a page (network errors, 408, 429, 5xx), so a
  run against a site whose robots.txt is down takes `retries` attempts before
  it gives up. These attempts are counted in `retries` and `robots_requests`.
- **A robots.txt redirect to a host outside `allowed_hosts` is refused** and
  the host is treated as disallowed.
- **Expired cache entries are revalidated** instead of downloaded again when
  the server sent an `ETag` or `Last-Modified`. Such a page shows up as a cache
  hit that also cost one request.
- **Output is written through `<output>.part`.** While a run is in progress
  that file and `<output>.resume.jsonl` exist next to the output; they are
  removed when the run ends normally and kept when it is interrupted.
- The default `user_agent` is now `scrapekit/0.2`.
- The run report has new keys: `status`, `output.partial_path`,
  `totals.items_resumed` and `totals.revalidated`; `kind` can be `sitemap`.
- `scrapekit run --max-pages` accepts at most 100000.

### Added

- **Streaming, resumable output.** Items are written page by page, and the
  command line no longer keeps them in memory. An interrupted run (Ctrl+C or a
  crash) leaves the earlier output untouched, keeps a valid partial file and
  still writes the report (`"status": "interrupted"`).
  `scrapekit run --resume` / `run_recipe(resume=True)` continues it without
  requesting the finished pages again. `run_recipe(keep_items=False)` and
  `CrawlResult.item_count` are the library side of this.
- **Conditional requests.** `ETag` and `Last-Modified` are stored in the
  cache; an entry past its TTL is checked with `If-None-Match` /
  `If-Modified-Since`, and a `304 Not Modified` counts as a cache hit.
- **Sitemap seeding.** `start_urls` accepts
  `{sitemap: URL, match: PATTERN, limit: N}` entries: the sitemaps named in the
  site's robots.txt are fetched politely and their URLs, filtered by
  `allowed_hosts`, become start URLs. Example: `examples/books_sitemap.yml`.
- `request.max_crawl_delay`.
- `scrapekit check` warns when `user_agent` has no product token that a
  robots.txt could address.
- `python -m scrapekit --version` is covered by a test; the version is written
  in one place (`scrapekit/_version.py`).
- A `py.typed` marker, project URLs and classifiers for Python 3.11 to 3.14.
- CI: ruff, mypy, coverage with a floor, a build job, Python 3.11 to 3.14 on
  Ubuntu plus Windows.
- Tests for `scrapekit serve`: directory listing, path traversal, bad ports.

### Fixed

- Output files and the report are written atomically (temporary file, then
  rename), so a failure half way leaves the earlier file intact.

The entries below were made earlier in the 0.2.0 cycle.

### Added (earlier)

- `detail` section in recipes: follow a link from each item and merge fields
  from its detail page. Example: `examples/books_detail.yml`.
- `pagination.template` with `start`, `stop` and `step` as an alternative to
  `pagination.next`.
- `scrapekit run --report PATH` and `run_recipe(..., report_path=...)`: a JSON
  report with status, source, attempts and timing of every URL.
- `request.max_bytes`: size limit for page bodies, enforced while downloading.
  **The default is 10 MiB**; set it to `null` for the old, unlimited behaviour.
- `output.escape_formulas` (off by default): defuse spreadsheet formulas in CSV.
- `Retry-After` is also understood as an HTTP date, and `Crawl-delay` as a
  decimal number.

### Fixed (earlier)

Politeness:

- URLs with `..` or `%2e` segments were checked against robots.txt as written
  but requested in resolved form, so disallowed pages could be fetched.
- robots.txt files starting with a byte order mark lost their first group.
- On older Python versions (seen with 3.11) `Allow: /` before a `Disallow`,
  blank lines inside a group, and wildcards made disallowed pages look allowed.
  Rules now follow RFC 9309 on every version.
- Requests queued behind a slow response were sent in a burst, faster than
  `rate_limit`.
- Redirects of robots.txt were not rate limited.
- `Retry-After` only held back the request that received it.

Lost results:

- A run that could not fetch any page, for example because the site was down,
  replaced the previous output with an empty file and could still exit with 0.
  It now keeps the file and exits with 1.

Crashes that lost the whole crawl:

- Corrupt compressed responses, malformed URLs in links or `Location` headers,
  and an unusable cache directory.
- Text that the console encoding cannot represent.
- An output path that cannot be written is now reported before the crawl.
- Tracebacks for a recipe that is not UTF-8 and for `serve --port 99999`.

Wrong data:

- Pages that declare their encoding only in `<meta charset>` were decoded as
  UTF-8.
- `<base href>` was ignored when resolving links.
- The same page was extracted twice when start URLs differed only in their
  fragment or one redirected to another.
- `float` fields turned the words "nan" and "infinity" into numbers, which gave
  invalid JSON Lines.

Validation and documentation:

- Recipes are now rejected when a field is called `source_url` while
  `include_source` is on, when `user_agent` cannot be sent as a header, and when
  a start URL has an impossible port.
- A host whose robots.txt cannot be read is no longer reported as if a rule
  disallowed it.
- The recipe in the README's reference section was not valid YAML.

## 0.1.0

First version: YAML recipes with strict validation, CSS-selector extraction,
"next"-link pagination, robots.txt enforcement, per-host rate limiting,
retries with backoff, an on-disk cache, CSV and JSON Lines output, and the
`check`, `run` and `serve` commands with a bundled fixture site.

# Changelog

## 0.4.2 - 2027-01-01

### Changes you may notice

- **A retry run writes a new file every time.** When `out/books.retry.csv`
  exists, the next retry writes `out/books.retry2.csv`, then
  `out/books.retry3.csv`. `scrape(retry_failed=...)` without `output` now
  writes these files too, as the command does, and no longer the recipe's
  own output. `output.path` in the report is the file that was written.
- **A resumed run can end with exit code 1** where it ended with 0: it now
  counts the pages that failed before the interruption.
- Pages that say `gb2312`, `gbk`, `shift_jis`, `euc-kr`, `iso-8859-9` or
  `tis-620` can give different text than before, where there were `�`
  characters or wrong ones. Pages already in the cache keep their old text
  until they expire or `--refresh` is used.

### Fixed

- **A retry could overwrite items.** From Python (`scrape` and `run_recipe`)
  it replaced the output of the first run by the few retried items, and on
  the command line a second retry replaced the file of the first one. An
  output you name yourself (`-o`, `output=`) is still written as given;
  `run_recipe` takes `output=` for that.
- **`--resume` forgot what had failed.** A listing or detail page that failed
  before the interruption was missing from the report of the resumed run,
  which ended with exit code 0, so `--retry-failed` had nothing to fetch. The
  journal now notes every failure, and the resumed run reports them. They are
  not requested again. Journals of 0.4.1 can still be resumed.
- **`--retry-failed` ignored `--max-pages`** when it looked for the place of
  a failed page in a URL template. It fetched that page and not the pages
  behind it, and ended with exit code 0. A note now says so when the place
  of a page is still unknown.
- **Encoding names mean what they mean in a browser**, in the `Content-Type`
  header and in `<meta>`. Pages labelled `gb2312` or `shift_jis` often use
  characters from the larger encodings GB 18030 and windows-31j, which came
  out as `�`; `x-sjis` and `x-gbk` were not known at all.
- The release workflow accepts a release that was already published by hand:
  it leaves it as it is and only adds the files it lacks.

## 0.4.1 - 2026-12-31

### Security

- **A recipe's `name` can no longer lead the output out of the `out` folder.**
  Without `output.path` the file is named after the recipe, so
  `name: ../../x` wrote two folders further up. A name containing `/` or `\`
  is now an error unless the recipe sets `output.path`.

## 0.4.0 - 2026-12-29

This release makes scrapekit usable from other programs. Everything new is
off unless asked for; a recipe run without the new options behaves as in
0.3.0, apart from the four points below.

### Changed behaviour (read this before upgrading)

- **`-o -` now means standard output**, not a file called `-`. The items are
  written there as JSON Lines (CSV with `-f csv`) and everything else goes
  to standard error.
- **`--report` may no longer name the part file or the journal** of the same
  run (`<output>.part`, `<output>.resume.jsonl`); that is exit code 2 now.
  See "Fixed".
- The run report has five more keys: `schema_version` (1),
  `scrapekit_version`, `exit_code`, `retry`, and `outcome` in every entry of
  `detail_problems`. No key was removed or renamed.
- The default `user_agent` is now `scrapekit/0.4`.

The fixture site `examples/site` has a different blurb for each book (they
all had the same placeholder text), so a scrape of its detail pages gives
different `blurb` values than before.

### Added

- **A documented machine contract**, in `docs/integration.md`: what each
  command prints in a machine mode, with a captured example of each, and
  the exit codes. The examples are compared with real output by the tests.
  It will not change within 0.4.x.
- `scrapekit run --json`: the run report as one JSON object on standard
  output, progress on standard error.
- `scrapekit run -o -`: the items as JSON Lines on standard output, page by
  page.
- `scrapekit check --json`: the recipe (and the probe) as one JSON object;
  an invalid recipe gives `"valid": false` with the list of problems.
- **`scrapekit run --retry-failed REPORT`**: fetch only the pages that
  failed in an earlier run, from its report. Failed listing pages are
  fetched again and their chains go on; failed detail pages are fetched
  again and the items that link to them are written complete. robots.txt,
  `Crawl-delay`, the rate limit and both page limits apply as in any run.
  The report is treated as input: it must be a report of this version for
  this recipe, and one address outside the recipe's `allowed_hosts` makes
  it unusable before any request. The items go to `<output>.retry.<ext>`.
- **`scrapekit demo-site`**: serves a demo site that is part of the
  installed package, on 127.0.0.1 only (there is no option for another
  address), at a chosen or free port. `--json` prints its URL when it is
  ready; it ends with exit code 0 when stopped (Ctrl+C, SIGTERM, Ctrl+Break
  on Windows, or `--max-seconds`). `scrapekit demo-recipe` prints the recipe
  that scrapes it. No clone of the repository is needed.
- Python: `scrapekit.scrape()` runs a recipe and returns the run report as a
  `dict`; `demo_site()`, `demo_recipe_path()`, `load_retry_plan()`,
  `build_report()` and `REPORT_SCHEMA_VERSION` are exported;
  `run_recipe()` takes `items_out=` and `retry=`.
- A "Stability" section in the README.

### Fixed

- **A report written over the part file destroyed an interrupted run.**
  With `--report out/items.jsonl.part` (or the journal's name), an
  interruption replaced the items written so far with the report, and
  `--resume` then built the output on top of it. Found reviewing 0.3.0.
- A program that stops reading standard output (`scrapekit run -o - | head`)
  gets one error line and exit code 2 instead of a traceback at exit.

## 0.3.0 - 2026-12-29

### Changed behaviour (read this before upgrading)

- **A run stops after `request.max_total_pages` pages, 10000 by default.**
  Every page counts: listing pages, detail pages and sitemap files, cached or
  not. Before, only the pages per start URL were limited
  (`pagination.max_pages`), and detail pages not at all. Raise the setting (up
  to 1000000) or pass `--max-total-pages` for a larger crawl. A run that
  reaches the limit ends normally and says how many URLs it left out.
- **A `Crawl-delay` now also applies to the first page after robots.txt.**
  That request used to follow robots.txt after the recipe's own interval.
- **A page identical to the one before it ends the chain** with next-link
  pagination too, as it already did with a template. A site whose next link
  leads to the same page under another address no longer duplicates items.
- **A field is read from the innermost item around it.** Where items are
  nested (unclosed `<li>` elements, comment threads), an outer item no longer
  takes a missing value from an item inside it.
- **URLs whose host is not a host name or an address are rejected**
  (`http://<`, `http://a b/`); they used to be requested with a host such as
  `%3C`. IPv6 addresses are written in lower case.
- **`/a/%2e` is the directory `/a/`**, not `/a`, when dot segments are resolved.
- **A recipe path with a control character is a validation error**
  (`output.path`, `cache.dir`), and a recipe with more than a million values
  or 50 levels of nesting is refused.
- An interruption before the first page was finished leaves no part file
  behind for CSV output either (it left a file with only the header).
- The default `user_agent` is now `scrapekit/0.3`.
- `scrapekit check` prints a `page limit:` line; the run report has
  `totals.max_total_pages` and `totals.urls_not_fetched`.

### Added

- `request.max_total_pages` and `scrapekit run --max-total-pages N`;
  `CrawlResult.page_limit` and `CrawlResult.pages_left_out`.
- `scrapekit serve --routes FILE`: a JSON file that makes single paths of the
  local server redirect, fail a number of times, answer slowly or send extra
  headers. It exists for the fixture sites.
- `examples/shapes`: nine fixture sites (broken HTML, relative links,
  `<base>`, redirect chains, slow and failing pages, robots.txt with wildcards
  and a `Crawl-delay`, two kinds of pagination loops, non-UTF-8 pages), each
  with a recipe and the expected items.
- `scripts/score_shapes.py` scores them in-process on a virtual clock and
  measures the gaps between requests; `scripts/memory_per_page.py` measures
  the memory a run keeps per page. The numbers are in `docs/measurements.md`.
- Property-based tests (hypothesis) for URL normalisation, robots.txt,
  `Retry-After` and recipe validation.
- Documentation: `docs/tutorial.md`, `docs/reference.md`,
  `docs/troubleshooting.md`, `docs/measurements.md`, `docs/architecture.md`,
  `SECURITY.md` and `CONTRIBUTING.md`. Tests fail when a command-line option
  or recipe key is missing from the reference, and they run the examples of
  the README and the tutorial as written.
- A release workflow: pushing a tag `vX.Y.Z` builds the distributions and
  publishes a GitHub Release.

### Fixed

- **Passwords could appear in messages and the report.** The redaction of
  `user:password@host` missed passwords containing `@` or a space; messages
  cut a URL to 200 characters before redacting it, which could cut off the
  `@`; and for some malformed hosts the standard library's own error message,
  which quotes the host part, was passed on.
- Tracebacks from `scrapekit check` and `run` for a recipe file with an
  impossible date (`2001-13-45`), a number of more than 4300 digits, or an
  alias that contains itself; and for a null byte in `-o` or `--report`.
- Reading a sitemap with tens of thousands of URLs took minutes (each URL
  was looked up in a list); 40000 URLs now take a fraction of a second.
- The README said `-o` may differ between an interrupted run and its
  `--resume`. It may not: the part file is found through the output path.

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

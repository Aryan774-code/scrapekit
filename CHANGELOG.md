# Changelog

## 0.4.4 - 2027-01-02

### Security

- **`scrapekit serve` handed out files from outside its directory** when there
  was a symbolic link, or on Windows a junction, that led there. Only paths with an
  entry in a `--routes` file were checked. Such a path is now a 404, for `GET` and
  `HEAD`. The server only ever listened on 127.0.0.1.

### Changes you may notice

- **A retry run can end with exit code 1** where it ended with 0: when the page
  limit kept it from a failed listing page or from the pages behind it. A note says
  so, and another retry with its report goes on from there.
- **A retry does not replace the part file of an interrupted retry.** It writes
  to the next free name (`out/books.retry2.csv`) instead.
- **Pages that an interrupted run was waiting for are `skipped`** in its report,
  with the reason, and no longer `ok`. `totals.ok` is smaller and `totals.skipped`
  larger by their number.
- **`check` and `run` refuse a `default` that cannot be written**: a date without
  quotes, `.nan`, `.inf`. Until now CSV output took these. Put them in quotes to keep
  the text.
- **Pages can give different text than before** when their encoding was not
  found or was taken from the wrong place. Pages already in the cache keep their
  old text until they expire or `--refresh` is used.
- **A robots.txt can disallow more than before** for a site that puts a
  `Crawl-delay` between two `User-agent` lines.
- Reports have more keys: `requested` and `start_url` in `urls`, and `unplaced`,
  `unfinished_pages` and `already_fetched` in `retry`. Reports of 0.4.0 to 0.4.3 can
  still be retried from.

### Fixed

- **An interrupted run called pages fetched that it had never asked for.** A
  retry that was interrupted this way left nothing to retry in its report.
- **A retry forgot the pages behind a failed one** when that one had failed
  after a redirect, or stood after the first 20,000 pages of a URL template. The
  number is now read from the address that was asked for first. Pages of a start
  URL that came from a sitemap keep their place as well.
- **A retry forgot what the page limit left out.** It ended with exit code 0, and
  the next retry had nothing to do.
- **A retry wrote items again** when its pagination came to a page that the
  first run had fetched from another start URL. It now ends there.
- **A `<meta charset>` after a long script or comment was not found**, and one
  inside a comment, a script or a description counted. The whole head is read now.
  A `Content-Type` header with a name that is no encoding no longer hides the tag,
  and for HTML the tag comes before an XML declaration.
- **Finding the encoding could take very long.** A page of 3 MB made of unclosed
  `<meta` tags took 12 seconds, and four times as long at twice the size. Now it is
  less than a second.
- **A date, `.nan` or `.inf` as a `default` passed `check`** and then stopped
  the run with a Python error, or wrote lines that are not valid JSON.
- **An impossible date in `Retry-After` stopped the whole run.** It is now
  ignored, like any other value that cannot be read.
- **More than 20 sitemap files were cut off without a trace in the report.**
  There is now one `skipped` entry that says how many were not read.
- **`--resume` forgot the dropped items** of the first part in
  `totals.items_dropped`.
- **A `Crawl-delay` between two `User-agent` lines split the group**, so the
  rules below did not apply to the first name. RFC 9309 says that only a rule ends
  the list of names.
- **Starting a retry over recommended `--resume`**, which a retry does not take.

## 0.4.3 - 2027-01-02

### Changes you may notice

- **`-f jsonl` writes to `out/<name>.jsonl`** when the recipe has no
  `output.path`. It used to write JSON Lines into `out/<name>.csv`. A recipe
  that names its path is not affected, and neither is `-o`. To `--resume` a run
  that 0.4.2 left unfinished this way, name the old file with `-o out/<name>.csv`.
- **A retry run can end with exit code 1** where it ended with 0: when it did
  not get to a failed detail page again. A note says why.
- **A resumed run can end with exit code 0** where it ended with 1: when
  everything had been fetched before the interruption.
- The `retry` object of a report has two more keys, `unfinished` and
  `listing_errors`. Reports of 0.4.0 to 0.4.2 can still be retried from.
- Pages labelled `big5` or `euc-jp`, or with a name that was not known before
  (`x-cp1251`, `windows-949`, `x-mac-roman` and about 50 more), can give
  different text than before, where there were `�` characters or wrong ones.
  Pages already in the cache keep their old text until they expire or
  `--refresh` is used.

### Fixed

- **`-f jsonl` overwrote an earlier CSV file** with JSON Lines, because the
  default file name was made before `-f` was looked at.
- **A retry could give up a detail page without a word.** When its item was no
  longer on the listing page, nothing was written or requested, the exit code
  was 0 and the new report had nothing left to retry. Such a page now stays in
  the report.
- **A retry of a retry could fetch far too much.** When the listing page of a
  failed detail page failed in the first retry, the second one took it for a
  page of its own: it wrote all its items and followed every page behind it.
- **A complete resumed run could end with exit code 1**, when it was
  interrupted while asking for the page after the last one. If the pages before
  had no items, the output file was not written either.
- **More encoding names mean what they mean in a browser.** `big5` pages lost
  `碁`, `裏` and `恒`, `euc-jp` pages lost `①` and `㈱`, and the browsers' other
  names for known encodings were read as UTF-8.
- **Lists with unclosed `<li>` elements are read quickly.** 800 items took about
  15 seconds, and doubling the list took at least four times as long. Now it is a
  fraction of a second. The items are the same.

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

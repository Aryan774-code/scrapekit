# Reference

Every command, option, recipe setting and exit code of scrapekit 0.4. The
[tutorial](tutorial.md) is the place to start; this page is for looking
things up. Programs that run scrapekit and read its JSON have a page of
their own: [integration.md](integration.md).

## Commands

`python -m scrapekit` is the same program as the `scrapekit` command.

| Command | Purpose |
| --- | --- |
| `scrapekit --version` | print the version |
| `scrapekit check RECIPE` | validate a recipe; makes no request unless `--probe` is given |
| `scrapekit run RECIPE` | crawl and write the output file |
| `scrapekit serve DIRECTORY` | serve a directory on 127.0.0.1, for the fixture sites of the repository |
| `scrapekit demo-site [--port N]` | serve the demo site that is installed with scrapekit, on 127.0.0.1 |
| `scrapekit demo-recipe [--path]` | print the recipe that scrapes the demo site |

### Options of `check` and `run`

| Option | Meaning |
| --- | --- |
| `--var NAME=VALUE` | set or override a recipe variable (`${NAME}`); repeatable |
| `-v`, `--verbose` | log retries and other details to stderr |
| `-h`, `--help` | show the options of the command |

### Options of `check`

| Option | Meaning |
| --- | --- |
| `--probe` | also fetch the first page (and the detail page of its first item) through the same polite pipeline as `run`, and show what the selectors match |
| `--json` | print one JSON object about the recipe (and the probe) to standard output; the text goes to standard error. See [integration.md](integration.md) |

`check` also prints a warning when `user_agent` does not start with a name
made of letters, `-` or `_`: such a user agent can only be addressed by the
`User-agent: *` group of a robots.txt.

### Options of `run`

| Option | Meaning |
| --- | --- |
| `-o PATH`, `--output PATH` | override `output.path`; a `.csv` or `.jsonl` extension also sets the format unless `-f` is given. `-o -` writes the items to standard output instead, as JSON Lines unless `-f csv` is given, and sends everything else to standard error |
| `-f csv\|jsonl`, `--format csv\|jsonl` | override `output.format`; without `output.path` in the recipe the file is `out/<name>.<format>` with this format. An `output.path` in the recipe is used as it is |
| `--max-pages N` | override `pagination.max_pages` (pages per start URL), 1 to 100000 |
| `--max-total-pages N` | override `request.max_total_pages` (pages of every kind in the whole run), 1 to 1000000 |
| `--no-cache` | neither read nor write the response cache |
| `--refresh` | ignore cached responses (download again, without asking "has this changed?") but store the fresh ones |
| `--report PATH` | also write a JSON report about every URL of the run |
| `--resume` | continue an interrupted run from `<output>.part` instead of starting over |
| `--retry-failed REPORT` | fetch only the pages that failed in the run that wrote `REPORT` (see [Retrying failed pages](#retrying-failed-pages)) |
| `--json` | print the run report as one JSON object to standard output; progress goes to standard error |
| `-q`, `--quiet` | do not print one line per page |

### Options of `serve`

| Option | Meaning |
| --- | --- |
| `--port N` | port to listen on (default 8765; 0 picks a free one) |
| `--routes FILE` | a JSON file that makes single paths redirect, fail, answer slowly or send extra headers (see [Routes file](#routes-file)) |

The server only ever listens on 127.0.0.1.

### Options of `demo-site` and `demo-recipe`

`scrapekit demo-site` needs no directory: it serves the copy of
`examples/site` that is part of the installed package, so it also works
without a clone of the repository.

| Option | Meaning |
| --- | --- |
| `--port N` | port to listen on (default 8765; 0 picks a free one). The address is always 127.0.0.1; there is no option for it |
| `--json` | when the site is ready, print one JSON object with its URL, port and the path of the demo recipe to standard output |
| `--max-seconds N` | stop by itself after N seconds |
| `--path` (`demo-recipe`) | print the path of the installed recipe file instead of its text |

`demo-site` ends with exit code 0 when it is stopped (Ctrl+C, SIGTERM,
Ctrl+Break on Windows, or `--max-seconds`): being stopped is how it is meant
to end. `scrapekit run "$(scrapekit demo-recipe --path)"` scrapes it.

### Exit codes

| Code | `check` | `run` | `serve` | `demo-site` |
| --- | --- | --- | --- | --- |
| 0 | the recipe is valid (and the probe matched an item) | at least one page was fetched and none failed; or a `--retry-failed` run left nothing for another one (its report may name no failed page). After `--resume` the pages of the interrupted run count as fetched | - | it was stopped |
| 1 | the probe could not fetch the page or matched nothing | a page failed, no page was fetched at all, or `--retry-failed` did not get to a page again | - | - |
| 2 | the recipe is invalid, or the arguments are | invalid recipe or arguments, unwritable output or report, a `--resume` that does not fit, a report `--retry-failed` cannot use | the directory, port or routes file cannot be used | the port cannot be used |
| 130 | interrupted with Ctrl+C | interrupted with Ctrl+C; the part file is kept | stopped with Ctrl+C, which is how it is meant to end | - |

`demo-recipe` ends with 0. Code 1 is the "partial result" code: what could
be fetched was written, and the report says what failed.

A page that robots.txt disallows is reported as blocked and does not make a
run fail, as long as other pages were fetched. Reaching `max_pages` or
`max_total_pages` is not a failure either; the latter is reported at the end
of the run and in the report.

## Recipe

A recipe is one YAML mapping. Unknown keys, selectors that do not compile,
invalid regular expressions and unusable URLs are reported together, before
any request is made.

```yaml
name: books                       # optional, defaults to the file name; no "/" or "\" without output.path
description: Free text.

vars:                             # ${name} placeholders; override with --var name=value
  base_url: http://127.0.0.1:8765

start_urls:
  - ${base_url}/index.html
#  - sitemap: ${base_url}/        # or: the pages listed in the site's sitemaps (see below)
#    match: "/books/*"
#    limit: 500

user_agent: "my-bot/1.0 (contact: me@example.org)" # default: scrapekit/0.4
allowed_hosts: []                 # extra hosts pagination/redirects may reach;
                                  # the hosts of start_urls are always allowed

request:
  rate_limit: 1        # max requests per second, per host        (default 1)
  concurrency: 2       # max simultaneous requests overall         (default 2)
  timeout: 15          # seconds per network operation             (default 15)
  retries: 2           # extra attempts for network errors/429/5xx (default 2)
  backoff: 0.5         # first retry delay; doubles each retry     (default 0.5)
  max_bytes: 10485760  # largest page body, decompressed; null = no limit (default 10 MiB)
  max_crawl_delay: 60  # skip a host whose robots.txt asks for a longer Crawl-delay (default 60)
  max_total_pages: 10000  # pages of every kind in one run         (default 10000)

cache:
  enabled: true        # default true
  dir: .scrapekit-cache
  ttl: 86400           # seconds until an entry is revalidated or fetched again;
                       # null = never                              (default 86400)

items:
  selector: article.book          # one match = one output row
  fields:
    title: h2 a                   # shorthand for {selector: "h2 a"}
    sku:
      attr: data-sku              # no selector: read from the item element
    price:
      selector: .price
      regex: '(\d+\.\d{2})'       # first group, or the whole match without groups
      type: float                 # str (default), int or float
      required: true              # drop the item when this has no value
    in_stock:
      selector: .stock
      regex: '\((\d+)\)'
      type: int
      default: 0                  # used when nothing matches or conversion fails (text, finite numbers,
                                  # true, false, null, lists and mappings; put a date in quotes)
    tags:
      selector: .tag
      many: true                  # all matches, as a list
    url:
      selector: h2 a
      attr: href
      absolute: true              # resolve against the page URL

detail:                           # optional: add fields from the page each item links to
  link: h2 a                      # inside the item; omit if the item element is the link
  attr: href                      # attribute that holds the URL (default href)
  selector: article.book-detail   # part of the detail page to read (default: all of it)
  fields:                         # same options as items.fields
    blurb: .blurb

pagination:
  next: a.next                    # CSS selector of the link to the next page
  max_pages: 10                   # per start URL (default 10)
# or, instead of "next":
#  template: "?page={n}"          # resolved against each start URL
#  start: 1                       # first number (default 1)
#  stop: 20                       # last number, inclusive (default: until a page has no items)
#  step: 1                        # default 1

output:
  format: csv                     # csv or jsonl; inferred from the path if omitted
  path: out/books.csv             # default: out/<name>.<format>
  include_source: false           # add a source_url column
  escape_formulas: false          # CSV: put ' before text starting with = + - @ (see below)
```

### Every key

| Section | Keys |
| --- | --- |
| top level | `name`, `description`, `vars`, `start_urls`, `user_agent`, `allowed_hosts`, `request`, `cache`, `items`, `detail`, `pagination`, `output` |
| a `start_urls` sitemap entry | `sitemap`, `match`, `limit` |
| `request` | `rate_limit`, `concurrency`, `timeout`, `retries`, `backoff`, `max_bytes`, `max_crawl_delay`, `max_total_pages` |
| `cache` | `enabled`, `dir`, `ttl` |
| `items` | `selector`, `fields` |
| a field | `selector`, `attr`, `many`, `regex`, `type`, `default`, `required`, `absolute` |
| `detail` | `link`, `attr`, `selector`, `fields` |
| `pagination` | `next`, `max_pages`, `template`, `start`, `stop`, `step` |
| `output` | `format`, `path`, `include_source`, `escape_formulas` |

### Limits

Numbers must be finite and have upper bounds: `rate_limit` up to 1000,
`concurrency` 64, `timeout` 600, `retries` 10, `backoff` 60, `max_bytes`
1 GiB, `max_crawl_delay` 3600, `max_total_pages` 1000000, `cache.ttl` ten
years, `max_pages` 100000, a sitemap `limit` 100000. A single backoff pause
never exceeds 300 seconds, and a `Retry-After` is honoured up to 60 seconds.
A recipe may hold at most a million values and 50 levels of nesting, counted
after YAML aliases are expanded. `output.path` and `cache.dir` may not
contain control characters.

### Two page limits

- `pagination.max_pages` (default 10) bounds the chain of **one start URL**:
  how many listing pages are followed from it.
- `request.max_total_pages` (default 10000) bounds the **whole run**: every
  page scrapekit asks for counts, whatever its kind (listing page, detail
  page, sitemap file) and whether the network or the cache answers it. A
  redirect chain is one page; robots.txt files do not count. After
  `--resume`, the listing pages already in the part file count as well.

When the run-wide limit is used up, nothing more is requested. The run ends
normally (exit code 0 if nothing failed) and says how many URLs were left
out; the report has `totals.urls_not_fetched`. Items whose detail page fell
behind the limit are kept without their detail fields, like items whose
detail page failed. This limit is what bounds the memory of a run; see
[Limitations](../README.md#limitations).

### Notes on fields and output

- Text is whitespace-normalised (`"  Blue\n  Kettle "` becomes `"Blue Kettle"`).
- When items are nested inside each other (a comment thread, or `<li>`
  elements that were never closed), a field is read from the innermost item
  around it: an item does not borrow a missing value from an item inside it.
- In CSV, list values are joined with ` | ` and missing values are empty
  cells. JSON Lines keeps lists, numbers and `null` as they are.
- Scraped text that starts with `=`, `+`, `-` or `@` is run as a formula
  when a CSV file is opened in a spreadsheet. `escape_formulas: true`
  prevents that by changing the text, so it is off by default; turn it on if
  the file is meant for a spreadsheet and you do not trust the site.
- Relative `output.path` and `cache.dir` are resolved against the directory
  `scrapekit` is run from.
- URLs with credentials (`http://user:password@host/`) are not supported. As
  a start URL they are a validation error; found in a link or a redirect
  they are not followed. Messages, logs and the report show `***@` in their
  place.
- A URL whose host is not a host name or an IP address (`http://<`,
  `http://a b/`) is rejected the same way.

### Sitemaps

- A `sitemap` entry names a site, not a sitemap file. scrapekit reads the
  `Sitemap:` lines of that site's robots.txt, fetches those files like any
  page (robots.txt, rate limit, retries, size limit, cache and the run-wide
  page limit apply) and uses the URLs in their `<loc>` elements as start
  URLs, in the order listed.
- Only URLs on the site's own host or in `allowed_hosts` are kept, and
  sitemap files on other hosts are not fetched. `match` is a shell-style
  pattern (`*`, `?`) for the path and query; `limit` caps the number of URLs.
- Sitemap index files are followed, up to 20 sitemap files per entry. When
  there are more, the report has one `skipped` entry for the first file that was
  not read, with the number of them; this is not a failure.
  Compressed sitemaps (`.xml.gz`) are not read.
- A sitemap that cannot be fetched counts as a failed page (exit code 1). A
  site whose robots.txt names no sitemap gives no start URLs.
- Literal URLs and `sitemap` entries can be mixed; literal ones come first.

### Detail pages

- Detail pages are fetched like any other page: robots.txt, the rate limit,
  retries, the cache, `allowed_hosts` and `max_total_pages` all apply. Each
  one is a request, so a listing of 200 items takes at least 200 seconds at
  the default rate.
- A link that several items share is fetched once per run. Items dropped for
  a missing `required` listing field do not cause a request.
- Field names must be unique across `items.fields`, `detail.fields` and the
  `source_url` column; a collision is a validation error.
- When the link is missing or unusable (`mailto:`, `javascript:`, ...), or
  the page fails, is disallowed, or does not contain `detail.selector`, the
  item is **kept**. Its detail fields are empty (`null` in JSON Lines, not
  their `default`), and the reason is in `CrawlResult.detail_problems` and
  the run report. A detail page that fails makes the exit code 1, like a
  listing page.
- `default` and `required` apply to detail pages that could be read: an item
  whose page lacks a `required` detail field is dropped.

### Pagination

- A chain ends when there is no next link, at `max_pages`, at a page that
  was already visited in this run, or at a page whose content is identical
  to the page before it (some sites repeat their last page, or link to the
  same page under a new address forever).
- With `template`, the pages are exactly the template with `{n}` = `start`,
  `start + step`, ... The start URL is only the base it is resolved against
  and is **not** requested itself; `scrapekit check` prints the first
  resulting URL. The template must stay on the host of a start URL or on one
  of `allowed_hosts`.
- Counting also ends at `stop`, or at a page on which `items.selector`
  matches nothing. Without `stop`, a 404 or 410 after the first page is the
  normal end of the list; with `stop`, it is an error. Any other failure
  ends the chain, too.

## robots.txt

There is no setting for it and no way to switch it off.

| Response to `/robots.txt` | What scrapekit does |
| --- | --- |
| 2xx | parses the rules (RFC 9309: longest match wins, `*` and a final `$` are wildcards) |
| 401, 403 | treats the whole host as disallowed |
| 408, 429, 5xx, network error | retries like a page; if it still fails, treats the host as disallowed |
| other 4xx (for example 404) | no robots.txt: everything is allowed |
| a redirect to a host outside `allowed_hosts` | treats the host as disallowed |

A `User-agent` group applies when its name equals the product token of your
`user_agent` (the leading run of letters, `-` and `_`; `my-bot` for
`my-bot/1.0`), compared without case; otherwise the `*` group applies.
Several `User-agent` lines share the rules below them, also when other lines,
such as `Crawl-delay`, stand between them (RFC 9309, section 2.2.4).
`Crawl-delay` widens the gap between requests to that host when it is longer
than `1 / rate_limit`, starting with the request after robots.txt itself; a
delay above `request.max_crawl_delay` makes scrapekit skip the host.

## Output files, interrupting and resuming

Output is never written in place. Items go to `<output>.part` page by page,
with a journal `<output>.resume.jsonl` beside it, and the part file replaces
the output in one step when the crawl ends; the journal is then removed.
After an interruption both files stay, unless not a single page was finished.

`--resume` continues from them: pages already written are not requested
again. Pages that failed before the interruption are not requested again
either: they are in the report of the resumed run and count for its exit
code, so `--retry-failed` with that report fetches them. (A part file left by
scrapekit 0.4.1 or older can be resumed, but does not say what had failed.)
The part file is found through the output path, so **the output path
must be the same** in both runs (the same `-o`, or none). The selectors,
start URLs, pagination and output format must be unchanged as well;
otherwise `--resume` is an error, and running without it starts over.
Request settings, `--no-cache` and `--max-total-pages` may differ.

A run that ended normally cannot be resumed, even when pages failed. Use
`--retry-failed` for those. The report may not be written to the part file
or the journal (`<output>.part`, `<output>.resume.jsonl`).

## Retrying failed pages

`scrapekit run RECIPE --report run.json` followed by `scrapekit run RECIPE
--retry-failed run.json` fetches only what failed in the first run:

- A listing page whose request failed is fetched again, and pagination goes
  on from it: a failure ends a chain, so the pages behind it were never
  reached. It ends at a page that the report lists as fetched, so that no item
  is written twice. With a URL template the count carries on at the page's
  number, also when the page failed after a redirect;
  with a next link, up to `max_pages` pages are followed from it. If the
  first run used `--max-pages`, use it for the retry too: a page the template
  does not give within `max_pages` is fetched without the pages behind it,
  and a note says so.
- A detail page whose request failed is fetched again. Its listing page is
  read once more for the listing fields (from the cache if the cache is on
  and the entry is fresh, otherwise with one more request), and only the
  items that link to a failed detail page are written.
- A listing page that an interrupted run was waiting for, or had read but not
  written yet, is treated like a failed one.
- Pages that were blocked by robots.txt, not followed, or left out by the page
  limit of the first run are not retried, and neither are failed sitemap files.

The items go to `<output>.retry.<ext>` (`out/books.retry.csv`) unless `-o`
is given, so the output of the first run stays as it is. An earlier retry
file is not replaced either, nor the part file of an interrupted retry: the next
ones are `out/books.retry2.csv`, `out/books.retry3.csv` and so on. A file named with `-o` is written as
given. Merging the files is left to you; a detail retry writes complete items that replace the
rows the first run wrote without detail fields.

robots.txt is fetched and obeyed again, and `Crawl-delay`, the rate limit,
`max_pages` and `max_total_pages` apply as in any run. The report must have
been written by scrapekit 0.4 for a recipe of the same name, and every
address in it must be on the recipe's `allowed_hosts`; otherwise the command
ends with exit code 2 before any request. `--retry-failed` cannot be
combined with `--resume`.

The report of a retry run can be used for another retry. A failed listing page
that the page limit left out stays in it, under `retry.unfinished_pages`, also
when it only got as far as a page behind the failed one. A failed detail page
that the retry did not get to stays in it, under `retry.unfinished`: when its
listing page failed, when no item there links to it any more, or when the page
limit was reached. A note says how many there are and why, and the exit code is
1. If an item has moved to another listing page, a retry cannot find it: run the
recipe itself.

## Run report

`--report PATH` (or `run_recipe(recipe, report_path=...)`) writes one JSON
object with `schema_version` (1), `scrapekit_version`, `recipe`, `status`
(`complete` or `interrupted`), `exit_code`, `started_at` (UTC),
`duration_seconds`, `output`, `totals`, `urls`, `detail_problems` and
`retry`. `--json` prints the same object to standard output.
[integration.md](integration.md) has a complete example and explains every
key.
The report is also written when the run is interrupted; `output.partial_path`
then names the part file. `urls` has one entry per URL, in the order they
were finished, with redirects listed hop by hop:

```json
{
  "url": "http://127.0.0.1:8765/index.html",
  "kind": "page",
  "outcome": "ok",
  "status": 200,
  "source": "network",
  "attempts": 1,
  "seconds": 0.004,
  "items": 4,
  "detail": "",
  "requested": null,
  "start_url": null
}
```

- `kind` is `page`, `detail`, `sitemap` or `robots`. The outcome counts in
  `totals` leave the `robots` entries out.
- `totals.items` is the number of items in the output; after `--resume`,
  `totals.items_resumed` of them come from the interrupted run. Of the URLs
  of that run only the failed ones are listed again.
- `totals.max_total_pages` is the run-wide page limit and
  `totals.urls_not_fetched` the number of URLs left out because of it. Those
  URLs have no entry in `urls`.
- `outcome` is `ok`, `redirect`, `blocked` (robots.txt, including a host
  skipped for its `Crawl-delay`), `error`, `skipped` or `end` (pagination ran
  past the last page). `detail` says why. `skipped` is a URL that was not
  followed (host not allowed, or redirected to a page already visited), a
  sitemap file beyond the limit, and in the report of an interrupted run a page
  it was still waiting for, or had read without writing its items.
- `requested` is the address first asked for when a redirect led to this one,
  and `start_url` the start URL that a page of a URL template is counted from;
  both are `null` otherwise.
- `source` is `network`, `cache`, or `null` if nothing was requested. A
  stale cache entry that the server confirmed has `source: "cache"`,
  `status: 304` and one attempt; `totals.revalidated` counts them, and they
  are part of `totals.cache_hits` and of `totals.page_requests`.
- `seconds` is the time spent on requests, without rate-limit and retry waits.
- `detail_problems` lists the items kept without detail fields: `item_index`
  (0-based row of the output), `page_url`, `url`, `reason` and `outcome`
  (`error` when the request failed, which is what `--retry-failed` picks up;
  `blocked`, `skipped`, `no_link` or `no_match` otherwise).

## Routes file

`scrapekit serve DIRECTORY --routes FILE` reads a JSON object that maps URL
paths (no query string) to a rule. Paths without a rule are plain files.

```json
{
  "/old.html":   {"redirect": "/new.html", "status": 301},
  "/flaky.html": {"status": 503, "fail_first": 2},
  "/busy.html":  {"status": 429, "fail_first": 1, "headers": {"Retry-After": "3"}},
  "/dead.html":  {"status": 500},
  "/slow.html":  {"delay": 0.5},
  "/sjis.html":  {"headers": {"Content-Type": "text/html; charset=shift_jis"}}
}
```

| Key | Meaning |
| --- | --- |
| `redirect` | answer with a redirect to this URL (`status` defaults to 302) |
| `status` | answer with this status instead of the file: always, or only for the first `fail_first` requests |
| `fail_first` | how many requests get `status` before the file is served; needs `status` |
| `delay` | seconds to wait before answering, up to 30 |
| `headers` | headers added to the answer; `Content-Type` replaces the one the file would get |

It exists for the fixture sites under `examples/shapes`; it is a test tool,
not a web server.

## Library

```python
from scrapekit import scrape

report = scrape("examples/books.yml", {"base_url": "http://127.0.0.1:8765"})
print(report["exit_code"], report["totals"]["items"], report["output"]["path"])
```

`scrape(recipe, variables=None, *, output=None, report_path=None,
use_cache=True, retry_failed=None)` runs a recipe and returns the run
report as a `dict`. It is made of the steps below, which give you the
`CrawlResult` instead:

```python
from scrapekit import load_recipe, run_recipe

recipe = load_recipe("examples/books.yml", {"base_url": "http://127.0.0.1:8765"})
result = run_recipe(recipe)
print(result.item_count, result.blocked, [page.detail for page in result.errors])
```

`run_recipe` writes the output file page by page. `result.items` holds the
items as well, unless you pass `keep_items=False` (what the command line
does, so that memory use does not grow with the number of items);
`result.item_count` is always set. `resume=True` continues an interrupted
run, `report_path=` writes the report. `result.page_limit` and
`result.pages_left_out` tell whether `request.max_total_pages` cut the run
short. If the crawl is interrupted, the exception (`KeyboardInterrupt`, for
example) is passed on after the part file is closed and the report written.

`run_recipe(recipe, retry=load_retry_plan("run.json", recipe))` is
`--retry-failed`. It writes to the recipe's `output.path` when there is no
such file (and no part file) yet and to the next free `.retry` name otherwise;
`output="items.csv"` names the file to write, and `result.output_path` is the
one that was written. `run_recipe(recipe, items_out=sys.stdout.buffer)` is
`-o -`. `build_report(recipe, result)` gives the report of a result, and
`REPORT_SCHEMA_VERSION` is its `schema_version`. `demo_site(port=0)` is a
context manager that serves the bundled demo site on 127.0.0.1 and yields
its URL; `demo_recipe_path()` is the recipe for it.

`scrapekit.crawl(recipe)` is the async equivalent and returns the items
without writing a file. Errors scrapekit raises on purpose derive from
`scrapekit.ScrapekitError`; `RecipeError` lists every problem of a recipe in
`.problems`.

# scrapekit

A polite, config-driven web scraping toolkit for Python. You describe what to
extract in a YAML "recipe" (start URLs, CSS selectors, pagination, output) and
scrapekit does the fetching: asynchronously with `httpx`, but only as fast as
you allow, only where `robots.txt` permits, with retries, and with a disk cache
so that the same page is not downloaded twice while you work on a recipe.

It is a small project meant for
structured extraction from server-rendered pages you are allowed to scrape. It
does not run JavaScript and it is not a crawling framework like Scrapy.

## Responsible use

Scraping is a request for someone else's resources. Before pointing a recipe
at a site you do not operate:

- **robots.txt** - scrapekit fetches and obeys it for every host, including
  redirect targets, and there is deliberately no option to turn that off. If
  robots.txt cannot be read (a server error, a network failure, or a 408/429
  that says "not now") the host is treated as disallowed. A `Crawl-delay`
  longer than your own rate limit is honoured; one longer than
  `request.max_crawl_delay` (60 seconds by default) makes scrapekit skip the
  host instead of crawling it faster than it asked for.
- **Terms of service** - robots.txt is not the whole story. Read the site's
  terms; many forbid automated collection or reuse of their content, and an
  official API or data export is the better choice when one exists. scrapekit
  cannot check this for you.
- **Rate limits** - the default is one request per second per host with two
  concurrent requests overall. Keep it low, keep the cache on, and identify
  yourself with an honest `user_agent` that includes a way to contact you.
- **Data** - do not collect personal data or copyrighted material you have no
  right to store, and respect applicable law (for example GDPR).

Everything in this repository - the examples, the demo and the test suite -
runs against a fictional fixture site served from `examples/site` on
`127.0.0.1`. Nothing here contacts a real website.

## Features

- YAML recipes, validated strictly: unknown keys, selectors that do not
  compile, invalid regular expressions and non-HTTP URLs are reported together
  by `scrapekit check`, before any request is made.
- Field extraction with CSS selectors: text or attribute, optional regex,
  `int`/`float` conversion, defaults, required fields, multi-valued fields and
  absolute-URL resolution.
- Detail pages: follow a link from each item and merge fields from the page it
  leads to.
- Pagination by following a "next" link or by counting up a URL template
  (`?page={n}`), with a page cap per start URL.
- Start URLs from the sitemaps a site names in its robots.txt.
- Async fetching with a global concurrency limit and a per-host rate limiter.
- robots.txt enforcement per host, including on every redirect hop.
- Retries with exponential backoff for network errors and HTTP 429/5xx,
  honouring `Retry-After` (seconds or an HTTP date, up to 60 seconds).
- A size limit for page bodies, enforced while they are downloaded.
- On-disk response cache with a TTL; expired entries are revalidated with
  `ETag` / `Last-Modified`, so an unchanged page is not downloaded again.
- CSV and JSON Lines output, written page by page and swapped into place when
  the crawl ends. An interrupted run keeps a valid partial file and can be
  continued with `--resume`.
- An optional JSON report about every URL of a run.
- `--var` placeholders so one recipe can target different base URLs.

## Install

Requires Python 3.11 or newer. The project is not published on PyPI; install it
from a clone:

```bash
git clone https://github.com/Aryan774-code/scrapekit.git
cd scrapekit
python -m venv .venv

# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -e ".[dev]"
```

Runtime dependencies: [httpx](https://pypi.org/project/httpx/),
[beautifulsoup4](https://pypi.org/project/beautifulsoup4/) and
[PyYAML](https://pypi.org/project/PyYAML/). `[dev]` adds pytest, pytest-cov,
ruff, mypy, build and twine.

HTML is parsed with BeautifulSoup on top of the standard library's
`html.parser`, so no compiled parser is required. `selectolax` (which also
offered a Python 3.14 wheel when this was written) would be faster; the
pure-Python option was chosen to keep installation trivial on every platform
and Python version.

## Quick start

The demo needs two terminals: one serves the fixture site, the other scrapes
it. The output below was copied from real runs on Linux, except where a
transcript says it is illustrative (timings will differ on your machine).

```console
$ scrapekit serve examples/site
Serving examples/site at http://127.0.0.1:8765 (loopback only); press Ctrl+C to stop.
```

### Check a recipe

```console
$ scrapekit check examples/books.yml
OK: books (examples/books.yml)
  start URLs:  1
    http://127.0.0.1:8765/index.html
  user agent:  scrapekit-example/0.1 (local fixture demo)
  politeness:  2 request(s)/s per host, concurrency 2, 2 retries (backoff 0.5s), timeout 10s
  cache:       .scrapekit-cache (ttl 3600s)
  size limit:  10485760 bytes per page
  items:       article.book
    sku       (item element) @data-sku
    title     h2 a
    author    .author .name
    price     .price  (float, required, regex)
    in_stock  .stock  (int, regex)
    rating    .rating @data-rating  (int)
    tags      .tags .tag  (many)
    url       h2 a @href  (absolute)
  pagination:  follow 'a.next', at most 10 page(s) per start URL
  output:      out/books.csv (csv)
```

`check` makes no request. A broken recipe is rejected with every problem
listed, and exit code 2:

```console
$ scrapekit check bad.yml
error: bad.yml: 4 problems found
  - start_urls: 'example.com/books' is not an absolute http(s) URL
  - items.selector is not a valid CSS selector (Malformed attribute selector at position 3)
  - items.fields.price.type must be one of str, int, float
  - items.fields.title: unknown key 'atr'
```

`check --probe` additionally fetches the first page, and the detail page of its
first item if the recipe has a `detail` section (politely, through the same
pipeline as `run`), and shows what the selectors match, which is the
quickest way to develop a recipe:

```console
$ scrapekit check examples/books.yml --probe
  ...
  probe:       http://127.0.0.1:8765/index.html [HTTP 200]: 4 item(s) matched, 0 dropped
    first item: {"sku": "PL-001", "title": "The Quiet Orchard", "author": "Mira Halden", "price": 12.5, "in_stock": 7, "rating": 4, "tags": ["fiction", "rural"], "url": "http://127.0.0.1:8765/books/pl-001.html"}
    next page:  http://127.0.0.1:8765/page-2.html
```

### Run a recipe

```console
$ scrapekit run examples/books.yml
Recipe: books (1 start URL, 2 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-3.html  [200, 3 item(s)]
Done: 11 item(s) from 3 page(s) in 1.62s
  requests: 3 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out/books.csv (csv)
```

Four requests at two per second take about 1.5 seconds; that is the rate
limiter working, not the network. One of the twelve books on the fixture site
has no price, and `price` is marked `required`, so that item is dropped.

```console
$ head -4 out/books.csv
sku,title,author,price,in_stock,rating,tags,url
PL-001,The Quiet Orchard,Mira Halden,12.5,7,4,fiction | rural,http://127.0.0.1:8765/books/pl-001.html
PL-002,Signals in the Salt,Tomas Verrin,18.0,3,5,science | oceans,http://127.0.0.1:8765/books/pl-002.html
PL-003,A Ledger of Small Hours,Ines Okafor,9.99,0,4,poetry,http://127.0.0.1:8765/books/pl-003.html
```

Running it again answers every page from the cache; only robots.txt is
re-checked:

```console
$ scrapekit run examples/books.yml
Recipe: books (1 start URL, 2 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [cache, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [cache, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-3.html  [cache, 3 item(s)]
Done: 11 item(s) from 3 page(s) in 0.16s
  requests: 0 page + 1 robots.txt, cache hits: 3, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out/books.csv (csv)
```

### Detail pages and the run report

`examples/books_detail.yml` also follows the link of every book and adds two
fields from its detail page. `--report` writes a JSON file about the run:

```console
$ scrapekit run examples/books_detail.yml --report out/books_detail.report.json
Recipe: books_detail (1 start URL, 4 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [200, 4 item(s)]
  detail   http://127.0.0.1:8765/books/pl-001.html  [200]
  detail   http://127.0.0.1:8765/books/pl-002.html  [200]
  ...
Done: 11 item(s) from 3 page(s) in 3.60s
  detail pages: 11, items kept without detail fields: 0
  requests: 14 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out/books_detail.csv (csv)
Wrote out/books_detail.report.json (run report)

$ head -3 out/books_detail.csv
sku,title,price,detail_sku,blurb
PL-001,The Quiet Orchard,12.5,PL-001,Placeholder description for the fixture catalogue.
PL-002,Signals in the Salt,18.0,PL-002,Placeholder description for the fixture catalogue.
```

### robots.txt in action

The fixture site's robots.txt contains `Disallow: /private/`. The second
example recipe lists a page from that area as a start URL; it is reported as
blocked and never requested (`--refresh` ignores the cache from the runs
above):

```console
$ scrapekit run examples/catalogue_jsonl.yml --refresh
Recipe: catalogue_jsonl (2 start URLs, 4 request(s)/s per host)
  blocked  http://127.0.0.1:8765/private/staff-picks.html  [robots.txt]
  fetched  http://127.0.0.1:8765/index.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [200, 4 item(s)]
Done: 8 item(s) from 2 page(s) in 0.60s
  requests: 2 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 1, errors: 0, items dropped (missing required field): 0
Wrote out/catalogue.jsonl (jsonl)

$ head -3 out/catalogue.jsonl
{"title": "The Quiet Orchard", "tags": ["fiction", "rural"], "available": "In stock (7)", "source_url": "http://127.0.0.1:8765/index.html"}
{"title": "Signals in the Salt", "tags": ["science", "oceans"], "available": "In stock (3)", "source_url": "http://127.0.0.1:8765/index.html"}
{"title": "A Ledger of Small Hours", "tags": ["poetry"], "available": "Out of stock", "source_url": "http://127.0.0.1:8765/index.html"}
```

### Start URLs from a sitemap

`examples/books_sitemap.yml` has no literal start URL. It asks for the pages
listed in the sitemaps that the site's robots.txt names, and keeps those whose
path matches `/books/*`:

```yaml
start_urls:
  - sitemap: ${base_url}/          # any URL of the site; its robots.txt is read
    match: "/books/*"              # optional
    limit: 50                      # optional, default 500
```

```console
$ scrapekit run examples/books_sitemap.yml
Recipe: books_sitemap (0 start URLs + 1 sitemap source, 4 request(s)/s per host)
  sitemap  http://127.0.0.1:8765/sitemap.xml  [200, 12 of 15 URL(s) kept]
  fetched  http://127.0.0.1:8765/books/pl-001.html  [200, 1 item(s)]
  fetched  http://127.0.0.1:8765/books/pl-002.html  [200, 1 item(s)]
  ...
Done: 12 item(s) from 12 page(s) in 3.29s
  requests: 13 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 0
Wrote out/books_sitemap.jsonl (jsonl)
```

The fixture sitemap names `http://127.0.0.1:8765`, so this example only works
with `scrapekit serve` on its default port.

### Interrupting and resuming

Items are written to `<output>.part` as each page is finished. If you press
Ctrl+C (or the process dies), the output of an earlier run is untouched and
the part file holds the items of every completed page as whole rows:

```console
$ scrapekit run examples/books.yml
Recipe: books (1 start URL, 2 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [200, 4 item(s)]
^CThe items of the pages completed so far are in out/books.csv.part; run the same command with --resume to continue.
interrupted

$ scrapekit run examples/books.yml --resume
Recipe: books (1 start URL, 2 request(s)/s per host)
  resumed  out/books.csv.part  [4 item(s) from the interrupted run]
  fetched  http://127.0.0.1:8765/page-2.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-3.html  [200, 3 item(s)]
Done: 11 item(s) (4 of them from the interrupted run) from 2 page(s) in 1.03s
  ...
Wrote out/books.csv (csv)
```

(This transcript is illustrative: where the interruption lands depends on when
you press the key. The test suite does the same thing at fixed points.)

## Recipe reference

```yaml
name: books                       # optional, defaults to the file name
description: Free text.

vars:                             # ${name} placeholders; override with --var name=value
  base_url: http://127.0.0.1:8765

start_urls:
  - ${base_url}/index.html
#  - sitemap: ${base_url}/        # or: the pages listed in the site's sitemaps (see below)
#    match: "/books/*"
#    limit: 500

user_agent: "my-bot/1.0 (contact: me@example.org)" # default: scrapekit/0.2
allowed_hosts: []                 # extra hosts pagination/redirects may reach;
                                  # the hosts of start_urls are always allowed

request:
  rate_limit: 1        # max requests per second, per host        (default 1)
  concurrency: 2       # max simultaneous requests overall         (default 2)
  timeout: 15          # seconds per request                       (default 15)
  retries: 2           # extra attempts for network errors/429/5xx (default 2)
  backoff: 0.5         # first retry delay; doubles each retry     (default 0.5)
  max_bytes: 10485760  # largest page body, decompressed; null = no limit (default 10 MiB)
  max_crawl_delay: 60  # skip a host whose robots.txt asks for a longer Crawl-delay (default 60)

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
      default: 0                  # used when nothing matches or conversion fails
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

Notes:

- Text is whitespace-normalised (`"  Blue\n  Kettle "` becomes `"Blue Kettle"`).
- In CSV, list values are joined with ` | ` and missing values are empty cells.
  JSON Lines keeps lists, numbers and `null` as they are.
- Scraped text that starts with `=`, `+`, `-` or `@` is run as a formula when a
  CSV file is opened in a spreadsheet. `escape_formulas: true` prevents that by
  changing the text, so it is off by default; turn it on if the file is meant
  for a spreadsheet and you do not trust the site.
- Relative `output.path` and `cache.dir` are resolved against the directory
  `scrapekit` is run from.
- URLs with credentials (`http://user:password@host/`) are not supported. As a
  start URL they are a validation error; found in a link or a redirect they are
  not followed. Error messages, logs and the report show `***@` in their place.
- Numbers have upper bounds, and infinity is never accepted: `rate_limit` up
  to 1000, `concurrency` 64, `timeout` 600, `retries` 10, `backoff` 60,
  `max_bytes` 1 GiB, `max_crawl_delay` 3600, `cache.ttl` ten years,
  `max_pages` 100000, a sitemap `limit` 100000. A single backoff pause never
  exceeds 300 seconds.

### Sitemaps

- A `sitemap` entry names a site, not a sitemap file. scrapekit reads the
  `Sitemap:` lines of that site's robots.txt, fetches those files like any
  page (robots.txt, rate limit, retries, size limit and cache apply) and uses
  the URLs in their `<loc>` elements as start URLs, in the order listed.
- Only URLs on the site's own host or in `allowed_hosts` are kept, and sitemap
  files on other hosts are not fetched. `match` is a shell-style pattern
  (`*`, `?`) for the path and query; `limit` caps the number of URLs.
- Sitemap index files are followed, up to 20 sitemap files per entry.
  Compressed sitemaps (`.xml.gz`) are not read.
- A sitemap that cannot be fetched counts as a failed page (exit code 1). A
  site whose robots.txt names no sitemap gives no start URLs.
- Literal URLs and `sitemap` entries can be mixed; literal ones come first.

### Detail pages

- Detail pages are fetched like any other page: robots.txt, the rate limit,
  retries, the cache and `allowed_hosts` all apply. Each one is a request, so
  a listing of 200 items takes at least 200 seconds at the default rate.
- A link that several items share is fetched once per run. Items dropped for a
  missing `required` listing field do not cause a request.
- Field names must be unique across `items.fields`, `detail.fields` and the
  `source_url` column; a collision is a validation error.
- When the link is missing or unusable (`mailto:`, `javascript:`, ...), or the
  page fails, is disallowed, or does not contain `detail.selector`, the item is
  **kept**. Its detail fields are empty (`null` in JSON Lines, not their
  `default`), and the reason is in `CrawlResult.detail_problems` and the run
  report. A detail page that fails makes the exit code 1, like a listing page.
- `default` and `required` apply to detail pages that could be read: an item
  whose page lacks a `required` detail field is dropped.

### Template pagination

- The template must stay on the host of a start URL or on one of
  `allowed_hosts`; anything else is a validation error.
- The pages are exactly the template with `{n}` = `start`, `start + step`, ...
  The start URL is only the base it is resolved against and is **not** requested
  itself. `scrapekit check` prints the first resulting URL.
- Counting ends at `stop` or `max_pages`, or earlier at a page on which
  `items.selector` matches nothing, or one identical to the page before it (some
  sites repeat their last page forever). Without `stop`, a 404 or 410 after the
  first page is the normal end of the list; with `stop`, it is an error. Any
  other failure ends the chain, too.

## CLI

| Command | Purpose | Exit code |
| --- | --- | --- |
| `scrapekit check RECIPE [--probe] [--var K=V]` | validate; optionally test against the first page | 0 valid, 2 invalid, 1 if the probe matched nothing |
| `scrapekit run RECIPE [--var K=V] [-o PATH] [-f csv\|jsonl] [--max-pages N] [--no-cache] [--refresh] [--resume] [--report PATH] [-q] [-v]` | crawl and write the output file | 0 ok, 1 if any page failed or none was fetched, 2 invalid recipe or unwritable output, 130 interrupted |
| `scrapekit serve DIR [--port 8765]` | serve a directory on 127.0.0.1 for local demos | - |

`python -m scrapekit` is the same program as the `scrapekit` command.

`--no-cache` neither reads nor writes the cache; `--refresh` ignores cached
responses (it downloads again and does not ask "has this changed?") but stores
the fresh ones. `-v` logs retries to stderr. A page that
robots.txt disallows is reported as blocked and does not make the run fail, as
long as other pages were fetched. A run that fetches no page at all, for example
because the site is down, exits with 1 and leaves an existing output file as it
is.

Output is never written in place. Items go to `<output>.part` page by page,
with a journal `<output>.resume.jsonl` beside it, and the part file replaces
the output in one step when the crawl ends; the journal is then removed. After
an interruption both files stay. `--resume` continues from them: pages already
written are not requested again, and the recipe must be the same as before
(otherwise it is an error, and running without `--resume` starts over). Without
`--resume` a leftover part file is replaced. `-o`, `--no-cache` and request
settings may differ between the two runs; selectors, start URLs, pagination and
the output format may not.

`check` prints a warning when `user_agent` does not start with a name made of
letters, `-` or `_`: such a user agent can only be addressed by the
`User-agent: *` group of a robots.txt.

### Run report

`--report PATH` (or `run_recipe(recipe, report_path=...)`) writes one JSON
object with `recipe`, `status` (`complete` or `interrupted`), `started_at`
(UTC), `duration_seconds`, `output`, `totals`, `urls` and `detail_problems`.
The report is also written when the run is interrupted; `output.partial_path`
then names the part file. `urls` has one entry per URL, in the
order they were finished, with redirects listed hop by hop:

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
  "detail": ""
}
```

- `kind` is `page`, `detail`, `sitemap` or `robots`. The outcome counts in
  `totals` leave the `robots` entries out.
- `totals.items` is the number of items in the output; after `--resume`,
  `totals.items_resumed` of them come from the interrupted run, whose URLs are
  not listed again.
- `outcome` is `ok`, `redirect`, `blocked` (robots.txt, including a host skipped
  for its `Crawl-delay`), `error`, `skipped`
  (host not allowed, or redirected to a page already visited) or `end` (template
  pagination ran past the last page). `detail` says why.
- `source` is `network`, `cache`, or `null` if nothing was requested. A stale
  cache entry that the server confirmed has `source: "cache"`, `status: 304`
  and one attempt; `totals.revalidated` counts them, and they are part of
  `totals.cache_hits` and of `totals.page_requests`.
- `seconds` is the time spent on requests, without rate-limit and retry waits.
- `detail_problems` lists the items kept without detail fields: `item_index`
  (0-based row of the output), `page_url`, `url` and `reason`.

### As a library

```python
from scrapekit import load_recipe, run_recipe

recipe = load_recipe("examples/books.yml", {"base_url": "http://127.0.0.1:8765"})
result = run_recipe(recipe)
print(result.item_count, result.blocked, [page.detail for page in result.errors])
```

`run_recipe` writes the output file page by page. `result.items` holds the
items as well, unless you pass `keep_items=False` (what the command line does,
so that memory use does not grow with the number of items);
`result.item_count` is always set. `resume=True` continues an interrupted run.
If the crawl is interrupted, the exception (`KeyboardInterrupt`, for example)
is passed on after the part file is closed and the report written.

`scrapekit.crawl(recipe)` is the async equivalent and returns the items without
writing a file.

## Architecture

```
recipe.yml
    |
    v
recipe.py      parse + validate (selectors compiled with soupsieve)
    |
    v
engine.py      one chain per start URL: fetch -> extract -> detail pages -> next page
    |                                        |            |
    |                                        v            v
    |                                   extract.py    detail.py
    v
fetcher.py     robots check -> disk cache -> rate limit -> GET with retries
    |               |              |             |
    |           robots.py      cache.py     ratelimit.py
    v
writers.py     <output>.part, page by page -> output        report.py   JSON run report
```

`sitemap.py` sits beside `engine.py`: it turns `sitemap` entries into start
URLs before the chains begin, through the same `fetcher.py`.

| Module | Responsibility |
| --- | --- |
| `recipe.py` | frozen dataclasses for a recipe; strict validation with all problems collected |
| `urls.py` | one normal form for URLs, used for robots.txt, rate limits, cache and de-duplication |
| `fetcher.py` | the request pipeline; manual redirect handling so every hop is re-checked; logs every URL |
| `robots.py` | fetches robots.txt once per origin, applies RFC 9309 rules, exposes Crawl-delay and Sitemap lines |
| `sitemap.py` | start URLs from the sitemaps named in robots.txt |
| `ratelimit.py` | per-host queue and request spacing; a slow host does not hold up the others |
| `cache.py` | one JSON file per URL (SHA-256 name), TTL, validators for revalidation, atomic writes |
| `charset.py` | page encoding: BOM, `Content-Type`, `<meta>`, then UTF-8 |
| `extract.py` | item and field extraction, type conversion, next-link discovery |
| `detail.py` | follows item links, merges detail fields, fetches shared links once |
| `engine.py` | crawl loop, visited-URL de-duplication, stable result ordering, resuming |
| `results.py` | what a crawl returns: items, page outcomes, detail problems |
| `writers.py` | CSV and JSON Lines output: atomic writes, the part file and its journal |
| `report.py` | the JSON run report |
| `devserver.py` | loopback-only static server used by the demo and the tests |
| `cli.py` | argument parsing and output formatting |

Design decisions worth knowing:

- **Politeness is in the fetch path, not in the caller.** There is one way to
  get a page (`Fetcher.fetch`), and it always performs the robots.txt check and
  rate limiting. The engine and `check --probe` cannot bypass it by accident.
- **A rate-limit slot is taken when a request starts, not when it is queued.**
  Requests to one host wait in line, and only the first in line waits for a slot
  and then for a free connection. A slow response is therefore never followed by
  a burst, and `Retry-After` holds back everything still in the line.
- **robots.txt is checked against the URL that is sent.** `..` segments, `%2e`
  and default ports are resolved first, so no spelling of a disallowed path gets
  through.
- **Cache hits skip the rate limiter**, because they do not touch the network.
  robots.txt itself is not cached on disk: rules can change, and it is one
  request per host per run.
- **Unknown means no.** A robots.txt that answers 5xx, 408 or 429, or cannot be
  reached, is retried like a page; if it still fails, the host is blocked for
  the run instead of this being read as permission. A robots.txt that redirects
  to a host outside `allowed_hosts` is treated the same way.
- **User-agent groups match the exact product token.** `User-agent: kit` does
  not apply to `scrapekit`; a prefix or substring match would pick up rules
  meant for other crawlers, or miss the ones meant for this one.
- **What is on disk is always a prefix of the final output.** The chain of the
  first start URL writes each page as it finishes; later chains queue their
  pages until the chains before them are done. That keeps the order stable and
  makes resuming a matter of "continue after the last row". The price: with
  several start URLs, the pages of later chains wait in memory until it is
  their turn.
- **Results are ordered by start URL**, then by page, regardless of which
  request finished first. The exception: if the chains of two start URLs run
  into the same page, the one that gets there first keeps it.

## Tests

```bash
pip install -e ".[dev]"
python -m pytest                 # add --cov=scrapekit for coverage
python -m ruff check .
python -m mypy src
```

Unit tests cover recipe validation, extraction, the cache, the rate limiter,
robots.txt rules, sitemap parsing and the writers with fake clocks and no
sockets. Integration tests start a local HTTP server on `127.0.0.1` with an
ephemeral port, serve `examples/site` plus a few deliberately misbehaving
routes (503 then success, 429 with `Retry-After`, a throttled or redirected
robots.txt, redirects into a disallowed area, redirect loops, malformed links,
links with credentials, corrupt compression, conditional requests), record
every request the server receives, and assert on what scrapekit did and did not
ask for. Interrupted runs are simulated by raising `KeyboardInterrupt` at fixed
points of a crawl. No test needs internet access.

A GitHub Actions workflow (`.github/workflows/tests.yml`) runs ruff, mypy, the
test suite with a coverage floor on Ubuntu (Python 3.11 to 3.14) and Windows,
and builds the distributions, on pushes to `main` and on pull requests.

## Limitations

- **No JavaScript.** Only the HTML the server sends is parsed. Pages rendered
  in the browser need a different tool.
- **One listing shape per recipe**, and one level of detail pages: links on a
  detail page are not followed further.
- **Pagination is a "next" link or a counted URL.** No infinite scroll.
  Sitemaps are only found through robots.txt, and compressed ones are not read.
- **Memory.** The command line writes items page by page and does not keep
  them. What still grows with a crawl is small per URL: one record for the
  report, the set of visited URLs, and for recipes with a `detail` section the
  fields of each detail page (kept so that a link shared by several items is
  fetched once). With several start URLs, the pages of later chains wait in
  memory until the earlier chains are done. There is no limit on the number of
  detail pages other than `max_pages` times the items per page.
- **Resuming** continues after the last page that was written. It needs the
  part file and its journal from the interrupted run, and an unchanged recipe.
  A run that ended normally, even with failed pages, is not resumable; run it
  again and the cache answers the pages that worked.
- **`timeout` applies to each network operation**, not to a whole response, so a
  server that trickles data can hold a connection for long.
- **No authentication, cookies handling or form submission** beyond what a
  plain GET does. Sites that require login are out of scope.
- **robots.txt**: `Request-rate` and similar extensions are ignored. Your
  product name for matching `User-agent` lines is the leading run of letters,
  `-` and `_` in `user_agent` (`my-bot` for `my-bot/1.0`, `bot` for `bot2/1.0`).
  There is no way to switch robots.txt off.
- **`Retry-After` is capped at 60 seconds**; a server that asks for more is
  retried earlier than it wants.
- **The cache revalidates only what the server lets it**: an expired entry is
  checked with `ETag` / `Last-Modified` when the response had one, otherwise it
  is downloaded again. `Cache-Control` and `Expires` are not read; freshness is
  the TTL. Redirect responses are not cached.
- **HTTP/1.1 only**, and proxy settings are whatever `httpx` picks up from the
  environment.
- **Platform coverage.** Only run against the bundled local fixture site, never
  against a real website. The latest changes were tested locally on Linux;
  Windows is covered by the CI matrix only.

## Roadmap

Ideas, in rough order of usefulness; none of them is implemented:

- Compressed sitemaps (`.xml.gz`).
- XPath and JSON-in-`<script>` extractors next to CSS selectors.
- An optional `selectolax` backend for large pages.

## License

MIT, see [LICENSE](LICENSE).

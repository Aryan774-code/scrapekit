# scrapekit

A polite, config-driven web scraping toolkit for Python. You describe what to
extract in a YAML "recipe" (start URLs, CSS selectors, pagination, output) and
scrapekit does the fetching: asynchronously with `httpx`, but only as fast as
you allow, only where `robots.txt` permits, with retries, and with a disk cache
so that the same page is not downloaded twice while you work on a recipe.

It is a small project (about 1,600 lines including docstrings) meant for
structured extraction from server-rendered pages you are allowed to scrape. It
does not run JavaScript and it is not a crawling framework like Scrapy.

## Responsible use

Scraping is a request for someone else's resources. Before pointing a recipe
at a site you do not operate:

- **robots.txt** - scrapekit fetches and obeys it for every host, including
  redirect targets, and there is deliberately no option to turn that off. If
  robots.txt cannot be read because of a server error or a network failure,
  the host is treated as disallowed. A `Crawl-delay` longer than your own rate
  limit is honoured.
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
- Pagination by following a "next" link, with a page cap per start URL.
- Async fetching with a global concurrency limit and a per-host rate limiter.
- robots.txt enforcement per host, including on every redirect hop.
- Retries with exponential backoff for network errors and HTTP 429/5xx,
  honouring a numeric `Retry-After`.
- On-disk response cache with a TTL.
- CSV and JSON Lines output.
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
[PyYAML](https://pypi.org/project/PyYAML/). `[dev]` adds pytest.

HTML is parsed with BeautifulSoup on top of the standard library's
`html.parser`, so no compiled parser is required. `selectolax` (which also
offered a Python 3.14 wheel when this was written) would be faster; the
pure-Python option was chosen to keep installation trivial on every platform
and Python version.

## Quick start

The demo needs two terminals: one serves the fixture site, the other scrapes
it. All output below was copied from real runs on Windows 11 with Python 3.14
(timings will differ on your machine).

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

`check --probe` additionally fetches the first start URL (politely, through
the same pipeline as `run`) and shows what the selectors match, which is the
quickest way to develop a recipe:

```console
$ scrapekit check examples/books.yml --probe
  ...
  probe:       http://127.0.0.1:8765/index.html [cache]: 4 item(s) matched, 0 dropped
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
Done: 11 item(s) from 3 page(s) in 1.78s
  requests: 3 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out\books.csv (csv)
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
Done: 11 item(s) from 3 page(s) in 0.41s
  requests: 0 page + 1 robots.txt, cache hits: 3, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out\books.csv (csv)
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
Done: 8 item(s) from 2 page(s) in 0.69s
  requests: 2 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 1, errors: 0, items dropped (missing required field): 0
Wrote out\catalogue.jsonl (jsonl)

$ head -3 out/catalogue.jsonl
{"title": "The Quiet Orchard", "tags": ["fiction", "rural"], "available": "In stock (7)", "source_url": "http://127.0.0.1:8765/index.html"}
{"title": "Signals in the Salt", "tags": ["science", "oceans"], "available": "In stock (3)", "source_url": "http://127.0.0.1:8765/index.html"}
{"title": "A Ledger of Small Hours", "tags": ["poetry"], "available": "Out of stock", "source_url": "http://127.0.0.1:8765/index.html"}
```

## Recipe reference

```yaml
name: books                       # optional, defaults to the file name
description: Free text.

vars:                             # ${name} placeholders; override with --var name=value
  base_url: http://127.0.0.1:8765

start_urls:
  - ${base_url}/index.html

user_agent: my-bot/1.0 (contact: me@example.org)   # default: scrapekit/0.1
allowed_hosts: []                 # extra hosts pagination/redirects may reach;
                                  # the hosts of start_urls are always allowed

request:
  rate_limit: 1        # max requests per second, per host        (default 1)
  concurrency: 2       # max simultaneous requests overall         (default 2)
  timeout: 15          # seconds per request                       (default 15)
  retries: 2           # extra attempts for network errors/429/5xx (default 2)
  backoff: 0.5         # first retry delay; doubles each retry     (default 0.5)

cache:
  enabled: true        # default true
  dir: .scrapekit-cache
  ttl: 86400           # seconds; null = never expires             (default 86400)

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

pagination:
  next: a.next                    # CSS selector of the link to the next page
  max_pages: 10                   # per start URL (default 10)

output:
  format: csv                     # csv or jsonl; inferred from the path if omitted
  path: out/books.csv             # default: out/<name>.<format>
  include_source: false           # add a source_url column
```

Notes:

- Text is whitespace-normalised (`"  Blue\n  Kettle "` becomes `"Blue Kettle"`).
- In CSV, list values are joined with ` | ` and missing values are empty cells.
  JSON Lines keeps lists, numbers and `null` as they are.
- Relative `output.path` and `cache.dir` are resolved against the directory
  `scrapekit` is run from.

## CLI

| Command | Purpose | Exit code |
| --- | --- | --- |
| `scrapekit check RECIPE [--probe] [--var K=V]` | validate; optionally test against the first page | 0 valid, 2 invalid, 1 if the probe matched nothing |
| `scrapekit run RECIPE [--var K=V] [-o PATH] [-f csv\|jsonl] [--max-pages N] [--no-cache] [--refresh] [-q] [-v]` | crawl and write the output file | 0 ok, 1 if any page failed, 2 invalid recipe |
| `scrapekit serve DIR [--port 8765]` | serve a directory on 127.0.0.1 for local demos | - |

`--no-cache` neither reads nor writes the cache; `--refresh` ignores cached
responses but stores the fresh ones. `-v` logs retries to stderr. A page that
robots.txt disallows is reported as blocked and does not make the run fail.

### As a library

```python
from scrapekit import load_recipe, run_recipe

recipe = load_recipe("examples/books.yml", {"base_url": "http://127.0.0.1:8765"})
result = run_recipe(recipe)
print(len(result.items), result.blocked, [page.detail for page in result.errors])
```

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
engine.py      one chain per start URL: fetch -> extract -> follow "next"
    |                                        |
    |                                        v
    |                               extract.py   BeautifulSoup + CSS selectors
    v
fetcher.py     robots check -> disk cache -> rate limit -> GET with retries
    |               |              |             |
    |           robots.py      cache.py     ratelimit.py
    v
writers.py     CSV / JSON Lines
```

| Module | Responsibility |
| --- | --- |
| `recipe.py` | frozen dataclasses for a recipe; strict validation with all problems collected |
| `fetcher.py` | the request pipeline; manual redirect handling so every hop is re-checked |
| `robots.py` | fetches robots.txt once per origin, decides allow/deny, exposes Crawl-delay |
| `ratelimit.py` | per-host slot reservation; hosts never delay each other |
| `cache.py` | one JSON file per URL (SHA-256 name), TTL, atomic writes |
| `extract.py` | item and field extraction, type conversion, next-link discovery |
| `engine.py` | crawl loop, visited-URL de-duplication, stable result ordering |
| `writers.py` | CSV and JSON Lines output |
| `devserver.py` | loopback-only static server used by the demo and the tests |
| `cli.py` | argument parsing and output formatting |

Design decisions worth knowing:

- **Politeness is in the fetch path, not in the caller.** There is one way to
  get a page (`Fetcher.fetch`), and it always performs the robots.txt check and
  rate limiting. The engine and `check --probe` cannot bypass it by accident.
- **The rate limiter reserves slots synchronously.** A coroutine reads and
  advances the host's "next free slot" without awaiting in between, so
  concurrent chains always get distinct slots.
- **Cache hits skip the rate limiter**, because they do not touch the network.
  robots.txt itself is not cached on disk: rules can change, and it is one
  request per host per run.
- **Unknown means no.** A 5xx or unreachable robots.txt blocks the host for the
  run instead of being read as permission.
- **Results are ordered by start URL**, then by page, regardless of which
  request finished first, so two runs produce identical files.

## Tests

```bash
pip install -e ".[dev]"
python -m pytest
```

The suite has 80 tests. Unit tests cover recipe validation, extraction, the
cache, the rate limiter, robots.txt rules and the writers with fake clocks and
no sockets. Integration tests start a local HTTP server on `127.0.0.1` with an
ephemeral port, serve `examples/site` plus a few deliberately misbehaving
routes (503 then success, 429 with `Retry-After`, redirects into a disallowed
area, redirect loops), record every request the server receives, and assert on
what scrapekit did and did not ask for. No test needs internet access.

Last local result (Windows 11, Python 3.14.6):

```
80 passed in 10.91s
```

A GitHub Actions workflow (`.github/workflows/tests.yml`) runs the same command
on Ubuntu and Windows with Python 3.11 and 3.14 on every push.

## Limitations

- **No JavaScript.** Only the HTML the server sends is parsed. Pages rendered
  in the browser need a different tool.
- **One listing shape per recipe.** Items come from the pages in the
  pagination chain; following links into detail pages and merging their fields
  is not supported.
- **Pagination is "next link" only.** No page-number templates, no infinite
  scroll, no sitemap discovery.
- **Results are held in memory** and written when the crawl ends, so very large
  crawls are not what this is for. Response bodies are also read fully into
  memory; there is no size cap.
- **No authentication, cookies handling or form submission** beyond what a
  plain GET does. Sites that require login are out of scope.
- **robots.txt parsing is the standard library's**: no wildcard (`*`, `$`)
  path matching beyond what `urllib.robotparser` implements, and only integer
  `Crawl-delay` values. `Retry-After` is honoured only in its numeric form.
- **The cache does not revalidate** (no ETag / If-Modified-Since); freshness is
  a TTL. Redirect responses are not cached.
- **HTTP/1.1 only**, and proxy settings are whatever `httpx` picks up from the
  environment.
- **Platform coverage.** Developed and run on Windows 11 with Python 3.14 and
  only against the bundled local fixture site. It has not been run against any
  real website, and the CI matrix has not been exercised locally.

## Roadmap

Ideas, in rough order of usefulness; none of them is implemented:

- Follow a link from each item into a detail page and merge its fields.
- Streaming output so memory use does not grow with the crawl.
- Conditional requests (ETag / Last-Modified) for cache revalidation.
- URL-template pagination (`?page={n}`) and sitemap-based start URLs.
- XPath and JSON-in-`<script>` extractors next to CSS selectors.
- A per-run report file (JSON) with every URL, status and timing.
- An optional `selectolax` backend for large pages.

## License

MIT, see [LICENSE](LICENSE).

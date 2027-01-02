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

- YAML recipes, validated strictly: every problem is reported by
  `scrapekit check`, before any request is made.
- Field extraction with CSS selectors: text or attribute, optional regex,
  `int`/`float` conversion, defaults, required and multi-valued fields.
- Detail pages: follow a link from each item and merge fields from its page.
- Pagination by a "next" link or a counted URL template (`?page={n}`), and
  start URLs from the sitemaps a site names in its robots.txt.
- Async fetching with a concurrency limit and a per-host rate limiter;
  robots.txt enforced per host and on every redirect hop.
- Retries with exponential backoff for network errors and HTTP 429/5xx,
  honouring `Retry-After`; a size limit per page and a page limit per run.
- On-disk cache with a TTL; expired entries are revalidated with `ETag` /
  `Last-Modified`.
- CSV and JSON Lines output, written page by page and swapped into place at
  the end. An interrupted run can be continued with `--resume`.
- An optional JSON report about every URL of a run, and `--retry-failed` to
  fetch only the pages that failed in it.

## Install

Requires Python 3.11 or newer.

> **Do not `pip install scrapekit` by name.** This project is not on PyPI; a
> package of that name there is a different project.

### From a clone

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

### Install a release

Each release on the
[Releases page](https://github.com/Aryan774-code/scrapekit/releases) has a
wheel (`.whl`) and a source archive attached. Download the wheel and install
the file:

```bash
python -m venv .venv && source .venv/bin/activate
pip install ./scrapekit-0.4.3-py3-none-any.whl
```

A release has the program and one demo site (`scrapekit demo-site`), but not
the other example sites; clone the repository to follow the tutorial.

Runtime dependencies: [httpx](https://pypi.org/project/httpx/),
[beautifulsoup4](https://pypi.org/project/beautifulsoup4/) and
[PyYAML](https://pypi.org/project/PyYAML/). `[dev]` adds pytest, pytest-cov,
hypothesis, ruff, mypy, build and twine. HTML is parsed with BeautifulSoup on
the standard library's `html.parser`, so no compiled parser is needed.

## Quick start

Two terminals: one serves the fixture site, the other scrapes it. The output
was copied from real runs on Linux (timings will differ on your machine).

```console
$ scrapekit serve examples/site
Serving examples/site at http://127.0.0.1:8765 (loopback only); press Ctrl+C to stop.
```

```console
$ scrapekit check examples/books.yml --probe
  ...
  probe:       http://127.0.0.1:8765/index.html [HTTP 200]: 4 item(s) matched, 0 dropped
    first item: {"sku": "PL-001", "title": "The Quiet Orchard", "author": "Mira Halden", "price": 12.5, "in_stock": 7, "rating": 4, "tags": ["fiction", "rural"], "url": "http://127.0.0.1:8765/books/pl-001.html"}
    next page:  http://127.0.0.1:8765/page-2.html

$ scrapekit run examples/books.yml
Recipe: books (1 start URL, 2 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [cache, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-3.html  [200, 3 item(s)]
Done: 11 item(s) from 3 page(s) in 1.03s
  requests: 2 page + 1 robots.txt, cache hits: 1, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out/books.csv (csv)

$ head -3 out/books.csv
sku,title,author,price,in_stock,rating,tags,url
PL-001,The Quiet Orchard,Mira Halden,12.5,7,4,fiction | rural,http://127.0.0.1:8765/books/pl-001.html
PL-002,Signals in the Salt,Tomas Verrin,18.0,3,5,science | oceans,http://127.0.0.1:8765/books/pl-002.html
```

The first page came from the cache because the probe had just fetched it;
three requests at two per second take about a second, which is the rate
limiter working; and one of the twelve books has no price, which the recipe
marks as `required`, so it is dropped.

A broken recipe is rejected with every problem listed, and exit code 2:

```console
$ scrapekit check bad.yml
error: bad.yml: 4 problems found
  - start_urls: 'example.com/books' is not an absolute http(s) URL
  - items.selector is not a valid CSS selector (Malformed attribute selector at position 3)
  - items.fields.price.type must be one of str, int, float
  - items.fields.title: unknown key 'atr'
```

The [tutorial](docs/tutorial.md) goes on from here: robots.txt at work,
detail pages, the page limit, and the awkward fixture sites.

## Documentation

- [docs/tutorial.md](docs/tutorial.md): a five-minute walk-through with the
  bundled site.
- [docs/reference.md](docs/reference.md): every command, option, recipe
  setting, exit code, the run report and the library interface.
- [docs/integration.md](docs/integration.md): running scrapekit from another
  program: the JSON it prints, the exit codes, the demo site.
- [docs/troubleshooting.md](docs/troubleshooting.md): the messages you are
  most likely to meet, and what to do.
- [docs/measurements.md](docs/measurements.md): what was measured and how.
- [docs/architecture.md](docs/architecture.md): the modules and the design
  decisions behind them.
- [SECURITY.md](SECURITY.md): how to report a problem, and what the tool
  does and does not protect against.
- [CONTRIBUTING.md](CONTRIBUTING.md): set-up, the checks, and the rules.
- [CHANGELOG.md](CHANGELOG.md): what changed in each version.

## Commands

| Command | Purpose | Exit code |
| --- | --- | --- |
| `scrapekit check RECIPE [--probe]` | validate; optionally test against the first page | 0 valid, 2 invalid, 1 if the probe matched nothing |
| `scrapekit run RECIPE` | crawl and write the output file | 0 ok, 1 if any page failed or none was fetched, 2 invalid recipe or unwritable output, 130 interrupted |
| `scrapekit serve DIR [--port N] [--routes FILE]` | serve a directory on 127.0.0.1 for the fixture sites | 2 if it cannot start |
| `scrapekit demo-site [--port N] [--json]` | serve the demo site inside the package, on 127.0.0.1 only | 0 when stopped, 2 if it cannot start |
| `scrapekit demo-recipe [--path]` | print the recipe for the demo site | 0 |

`run` takes `--var NAME=VALUE`, `-o PATH` (`-o -` for standard output),
`-f csv|jsonl`, `--max-pages N`, `--max-total-pages N`, `--no-cache`,
`--refresh`, `--resume`, `--report PATH`, `--retry-failed REPORT`, `--json`,
`-q` and `-v`; all of them are described in the
[reference](docs/reference.md). `python -m scrapekit` is the same program.

## Using it from another program

```bash
scrapekit demo-site --port 8765 --json        # in one terminal, or started by your program
scrapekit run "$(scrapekit demo-recipe --path)" --var base_url=http://127.0.0.1:8765 -o out/demo_books.jsonl --json -q
```

The first serves a demo site from inside the package on `127.0.0.1` (there
is no option for another address) and prints its URL as JSON; the second
scrapes it and prints the run report as one JSON object. Standard output
then carries only JSON; everything else goes to standard error. `-o -`
writes the items there instead, as JSON Lines, and `from scrapekit import
scrape` does it from Python. [docs/integration.md](docs/integration.md) has
the shapes, the exit codes and a captured example of each.

## Stability

scrapekit stays at 0.x. The JSON shapes and exit codes in
[docs/integration.md](docs/integration.md) will not change within 0.4.x.
Everything else may: the text printed for people, recipe defaults, the
Python interface beyond what that page names, and the files a run keeps
while it works.

## How well does it work?

Measured on nine small fixture sites under `examples/shapes`, each with one
awkward property: broken HTML, relative and `<base>` links, redirect chains,
slow and failing pages, a robots.txt with wildcards and a `Crawl-delay`,
pagination loops, and pages that are not UTF-8.

- **Extraction:** **67 of 68** expected items come out exactly right (190 of
  191 fields), with no item that should not be there. The first run of the
  set gave 66 of 68 and one duplicate; it exposed three bugs, which were
  fixed, so this is not an independent result for those cases. The remaining
  miss is an unknown HTML entity that loses its semicolon.
- **Politeness:** in 95 simulated requests across the nine runs, no two
  requests to a host are closer than the configured interval (the rate
  limit, or a longer `Crawl-delay`); a test asserts this on a virtual clock,
  so the comparison is exact.

**This data is synthetic and was written alongside the tool.** It says that
these cases work, not how scrapekit does on websites in general; it has
never been run against a real website. Details, the before-and-after and the
memory figures are in [docs/measurements.md](docs/measurements.md);
`python scripts/score_shapes.py` reproduces the numbers.

## Tests

```bash
pip install -e ".[dev]"
python -m pytest && python -m ruff check . && python -m mypy src
```

Unit tests use fake clocks and no sockets. Integration tests serve
`examples/site` and deliberately misbehaving routes on `127.0.0.1` and assert
on what scrapekit did and did not ask for. Property-based tests (hypothesis)
cover URL normalisation, robots.txt, `Retry-After` and recipe validation.
The examples in this README and in the tutorial are run by the test suite.
No test needs internet access.

GitHub Actions runs ruff, mypy, the tests on Ubuntu (Python 3.11 to 3.14)
and Windows, and builds the distributions. Pushing a version tag publishes a
GitHub Release with the wheel and source archive.

## Limitations

- **No JavaScript.** Only the HTML the server sends is parsed.
- **One listing shape per recipe**, and one level of detail pages.
- **Pagination is a "next" link or a counted URL.** No infinite scroll.
  Sitemaps are only found through robots.txt; compressed ones are not read.
- **Memory is bounded by `request.max_total_pages`** (default 10000, at most
  1000000), not by the size of the site. The command line writes items page
  by page and does not keep them. What a run keeps is bookkeeping per page:
  a record for the report, the visited set, and for recipes with a `detail`
  section the fields of each detail page. Measured, that is about 1 to 2 KiB
  per page, so roughly 10 to 20 MiB at the default limit and 1 to 2 GiB at
  the maximum. One thing comes on top: with several start URLs, the items of
  later start URLs wait in memory until the earlier chains are done, so in
  the worst case the items of the whole run are held; put the long chain
  first, or use one start URL per run, if that matters.
- **Resuming** needs the part file and journal of an interrupted run, the
  same output path and an unchanged recipe.
- **`--retry-failed` writes a file of its own, a new one each time**; it does
  not merge the items into the first output. It retries failed requests only,
  not pages that were blocked, skipped or left out by the page limit, and not
  failed sitemap files. It has only been tried against the local fixture sites.
- **Reaching the page limit keeps items without their detail fields** when
  the limit falls in the middle of a listing page.
- **`timeout` applies to each network operation**, not to a whole response.
- **No authentication, cookies or form submission.** Sites that need a login
  are out of scope.
- **robots.txt**: `Request-rate` and similar extensions are ignored. There
  is no way to switch robots.txt off.
- **`Retry-After` is capped at 60 seconds.**
- **The cache** revalidates with `ETag` / `Last-Modified` only;
  `Cache-Control` and `Expires` are not read. Redirects are not cached.
- **HTML parsing** is `html.parser`: forgiving, but not a browser. An
  unknown entity (`&foo;`) loses its semicolon, and unclosed elements nest
  instead of closing each other.
- **HTTP/1.1 only**; proxy settings are whatever `httpx` reads from the
  environment.
- **Platform coverage.** Only ever run against the bundled local fixture
  sites. Developed on Linux; Windows is covered by the CI matrix only, and
  macOS is not tested.

## Roadmap

Ideas, none of them implemented: compressed sitemaps (`.xml.gz`), XPath and
JSON-in-`<script>` extractors, a faster parser, merging a retry into its run.

## License

MIT, see [LICENSE](LICENSE).

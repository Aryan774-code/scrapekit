# Architecture

How scrapekit is put together, for people who want to change it.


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
| `charset.py` | page encoding: BOM, `Content-Type`, `<meta>` in the head, XML declaration, then UTF-8; labels are read as browsers read them |
| `extract.py` | item and field extraction, type conversion, next-link discovery |
| `detail.py` | follows item links, merges detail fields, fetches shared links once |
| `engine.py` | crawl loop, visited-URL de-duplication, stable result ordering, resuming |
| `errors.py` | the exception types |
| `results.py` | what a crawl returns: items, page outcomes, detail problems |
| `writers.py` | CSV and JSON Lines output: atomic writes, the part file and its journal |
| `report.py` | the JSON run report and its `schema_version` |
| `retry.py` | `--retry-failed`: checks a report against the recipe and says which pages to fetch again |
| `api.py` | `scrape()`: load, run and return the report in one call |
| `demo/` | the demo site and its recipe, installed as package data; a copy of `examples/site` |
| `devserver.py` | loopback-only static server used by the demo and the tests, with optional per-path routes |
| `cli.py` | argument parsing and output formatting; in a machine mode only JSON goes to standard output |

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
- **A report says what the output lacks.** A failed page is an `error`; a page
  that an interrupted run was waiting for, or held in memory, is `skipped` with the
  reason; what a retry did not reach is under `retry`. `retry.py` builds its plan
  from these alone. It reads a page's number out of the address first asked for
  and ends a chain at a page the report lists as fetched.
- **Results are ordered by start URL**, then by page, regardless of which
  request finished first. The exception: if the chains of two start URLs run
  into the same page, the one that gets there first keeps it.
- **One page budget for the whole run, kept by the fetcher.** `Fetcher.fetch`
  counts every page it lets through and refuses the next one when
  `request.max_total_pages` is used up, so listing pages, detail pages and
  sitemap files cannot each bring their own loophole. A refused URL leaves no
  record behind: the limit exists to keep the bookkeeping bounded.
- **The rate limiter reads the event loop's clock**, the same one
  `asyncio.sleep` goes by. Tests replace the loop with one whose clock jumps
  (`scripts/score_shapes.py`), which makes the gaps between requests exact
  numbers instead of timings.

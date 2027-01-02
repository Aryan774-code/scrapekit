# Running scrapekit from another program

This page is the contract for programs that start scrapekit and read what
it prints. Everything on it stays as it is for the whole of 0.4.x (see
[Stability](../README.md#stability)). The [reference](reference.md) describes
the commands for people.

Nothing here needs the network: the examples were captured from real runs
against the demo site that ships inside scrapekit and is only ever served on
`127.0.0.1`.

## Rules

- **Standard output carries only JSON in a machine mode.** The machine modes
  are `run --json`, `run -o -`, `check --json` and `demo-site --json`. What
  is meant for people (progress, warnings, errors) goes to standard error.
  Without one of these options the commands print text for people, and that
  text is not a contract.
- **One JSON object, on one line**, for `run --json`, `check --json` and
  `demo-site --json`. Non-ASCII characters are escaped (`\uXXXX`), so the
  line is plain ASCII whatever the console encoding is.
- **Item lines are JSON Lines**: one object per item, UTF-8, each line ended
  by `\n` (also on Windows).
- **`schema_version` is `1`** in every object. It changes when a key is
  removed or changes its meaning. Keys may be added without a change:
  ignore keys you do not know.
- Give arguments as a list, not as a shell string. `python -m scrapekit` is
  the same program as `scrapekit`.

## Exit codes

| Code | Meaning | Standard output in a machine mode |
| --- | --- | --- |
| 0 | success. `run`: at least one page was fetched and none failed (a retry run that leaves nothing for another retry also ends with 0, for example when its report names no failed page; after `--resume`, the pages of the interrupted run count as fetched). `check`: the recipe is valid and, with `--probe`, an item matched. `demo-site`: it was stopped | the JSON |
| 1 | partial or empty result. `run`: a page failed, no page was fetched at all, or a retry run did not get to a page again (`retry.unfinished_pages`, `retry.unfinished`); what could be fetched was written. `check --probe`: the first page could not be fetched or no item matched | the JSON, complete |
| 2 | bad usage or bad input: unknown option, invalid or unreadable recipe, unwritable output or report, a report that `--retry-failed` cannot use, a port that cannot be opened. The two cannot be told apart by the code; the message on standard error says which | empty, except `check --json`, which prints an object with `"valid": false` |
| 130 | interrupted with Ctrl+C (`check`, `run`, `serve`) | empty; `run --report PATH` still writes the report, with `"status": "interrupted"` |

`run` tells "some pages failed" (`totals.ok` > 0) from "nothing was fetched"
(`totals.ok` = 0) in the report, not in the exit code. (After `--resume`,
`totals.ok` counts the pages of the second part only.) A page that robots.txt
disallows is not a failure. The `exit_code` key of the report and of the
`check` object repeats the code the command ends with.

## `scrapekit run RECIPE --json`: the run report

```console
$ scrapekit run demo.yml --json -q
```

Runs the recipe, writes the items to the output file, and prints the run
report. `--report PATH` writes the same object to a file (indented), with or
without `--json`. `-q` leaves out the line per page on standard error.

<!-- example: run-report -->
```json
{
  "schema_version": 1,
  "scrapekit_version": "0.4.4",
  "recipe": "demo_books",
  "status": "complete",
  "exit_code": 0,
  "started_at": "2026-12-29T14:44:15+00:00",
  "duration_seconds": 0.741,
  "output": {
    "path": "out/demo_books.jsonl",
    "format": "jsonl",
    "partial_path": null
  },
  "totals": {
    "items": 11,
    "items_resumed": 0,
    "items_dropped": 1,
    "items_without_detail": 0,
    "urls": 15,
    "ok": 14,
    "redirect": 0,
    "blocked": 1,
    "error": 0,
    "skipped": 0,
    "end": 0,
    "page_requests": 14,
    "robots_requests": 1,
    "retries": 0,
    "cache_hits": 0,
    "revalidated": 0,
    "max_total_pages": 10000,
    "urls_not_fetched": 0
  },
  "urls": [
    {"url": "http://127.0.0.1:8765/robots.txt", "kind": "robots", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0164, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/private/staff-picks.html", "kind": "page", "outcome": "blocked", "status": null, "source": null, "attempts": 0, "seconds": 0.0, "items": null, "detail": "disallowed by robots.txt", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/index.html", "kind": "page", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.002, "items": 4, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-001.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0027, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-002.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0024, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-003.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0033, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-004.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0032, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/page-2.html", "kind": "page", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0027, "items": 4, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-005.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0027, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-006.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0029, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-007.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.002, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-008.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0018, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/page-3.html", "kind": "page", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0029, "items": 3, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-009.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0023, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-011.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0031, "items": null, "detail": "", "requested": null, "start_url": null},
    {"url": "http://127.0.0.1:8765/books/pl-012.html", "kind": "detail", "outcome": "ok", "status": 200, "source": "network", "attempts": 1, "seconds": 0.0029, "items": null, "detail": "", "requested": null, "start_url": null}
  ],
  "detail_problems": [],
  "retry": null
}
```

| Key | Meaning |
| --- | --- |
| `schema_version` | `1` |
| `scrapekit_version` | the version that wrote the report |
| `recipe` | the recipe's `name` |
| `status` | `complete`, or `interrupted` (only in a `--report` file) |
| `exit_code` | 0, 1 or 130: what the command ended with |
| `started_at` | start of the run, UTC, ISO 8601 |
| `duration_seconds` | wall-clock time of the whole run, rate-limit waits included |
| `output.path` | the file the items are in, as given (relative paths are relative to the working directory); `"-"` when they went to standard output; `null` when no page was fetched, in which case nothing was written |
| `output.format` | `jsonl` or `csv` |
| `output.partial_path` | the part file of an interrupted run, otherwise `null` |
| `totals.items` | items written |
| `totals.items_dropped` | items left out because a `required` field had no value |
| `totals.items_without_detail` | items written without the fields of their detail page; equals the length of `detail_problems` |
| `totals.items_resumed` | items taken over from an interrupted run by `--resume` |
| `totals.urls` | entries of `urls` that are not robots.txt files; the sum of the six outcome counts |
| `totals.ok` | **pages fetched** (listing pages, detail pages and sitemap files; from the network or the cache) |
| `totals.blocked` | **pages skipped because of robots.txt** (disallowed, robots.txt unreadable, or a `Crawl-delay` above `request.max_crawl_delay`) |
| `totals.error` | **pages that failed** (after the retries the recipe allows); after `--resume`, those that failed before the interruption are included |
| `totals.redirect`, `totals.skipped`, `totals.end` | redirect hops; URLs not followed or not fetched (host not allowed, already visited, sitemap files beyond the limit of 20, and the pages an interrupted run was waiting for); pagination that ran past the last page |
| `totals.page_requests`, `totals.robots_requests`, `totals.retries` | HTTP requests sent for pages and for robots.txt, retries included; how many of them were retries |
| `totals.cache_hits`, `totals.revalidated` | pages answered from the cache; how many of those the server confirmed with 304 |
| `totals.max_total_pages`, `totals.urls_not_fetched` | the run-wide page limit, and the number of URLs left out because of it (those have no entry in `urls`) |
| `urls[]` | one entry per URL, in the order they were finished; a redirect gives one entry per hop. After `--resume` the list begins with the pages that failed before the interruption; the others of that run are not listed again |
| `urls[].kind` | `page` (listing page), `detail`, `sitemap` or `robots` |
| `urls[].outcome` | `ok`, `redirect`, `blocked`, `error`, `skipped` or `end` |
| `urls[].status` | last HTTP status, `null` when nothing was requested |
| `urls[].source` | `network`, `cache`, or `null` when nothing was requested |
| `urls[].attempts` | requests sent for it, retries included |
| `urls[].seconds` | **time spent on those requests**, without rate-limit and backoff waits |
| `urls[].items` | items matched on a listing page, otherwise `null` |
| `urls[].detail` | the reason for an outcome other than `ok`, otherwise `""` |
| `urls[].requested` | the address first asked for, when a redirect led from there to `url`, otherwise `null` |
| `urls[].start_url` | for a listing page of a recipe with `pagination.template`, the start URL it is counted from, otherwise `null` |
| `detail_problems[]` | `item_index` (0-based line of the output), `page_url`, `url`, `reason` and `outcome`: `error` (the request failed), `blocked`, `skipped`, `no_link` or `no_match` |
| `retry` | `null`, or for a `--retry-failed` run the object shown [below](#scrapekit-run-recipe---retry-failed-report) |

## `scrapekit run RECIPE -o -`: the items as JSON Lines

```console
$ scrapekit run demo.yml -o - -q
```

Writes the items to standard output instead of a file, page by page, as
JSON Lines (`-f csv` gives CSV instead). Each line has the fields of the
recipe, in the recipe's order, and nothing else; there is no
`schema_version` in an item. `-o -` cannot be combined with `--json` or
`--resume`; use `--report PATH` to get the run report of such a run. The
first three of the eleven lines of the demo:

<!-- example: items -->
```json
{"sku": "PL-001", "title": "The Quiet Orchard", "author": "Mira Halden", "price": 12.5, "in_stock": 7, "rating": 4, "tags": ["fiction", "rural"], "url": "http://127.0.0.1:8765/books/pl-001.html", "blurb": "A widow inherits an apple orchard in the hill country and spends one harvest season deciding whether to sell it."}
{"sku": "PL-002", "title": "Signals in the Salt", "author": "Tomas Verrin", "price": 18.0, "in_stock": 3, "rating": 5, "tags": ["science", "oceans"], "url": "http://127.0.0.1:8765/books/pl-002.html", "blurb": "A popular account of how researchers use underwater sound to follow currents and whales across the open ocean."}
{"sku": "PL-003", "title": "A Ledger of Small Hours", "author": "Ines Okafor", "price": 9.99, "in_stock": 0, "rating": 4, "tags": ["poetry"], "url": "http://127.0.0.1:8765/books/pl-003.html", "blurb": "Forty short poems about night shifts, written between two and four in the morning."}
```

To get the items in a file instead, use `-o PATH` (a `.jsonl` extension
selects JSON Lines) and read `output.path` from the report.

## `scrapekit run RECIPE --retry-failed REPORT`

```console
$ scrapekit run demo.yml --retry-failed first.json --json
```

Fetches only what failed in the run that wrote `REPORT` (a `--report` file,
or the saved output of `--json`):

- every `urls` entry with `kind: page` and `outcome: error` is fetched
  again, and pagination goes on from it, because the pages behind a failed
  page were never reached. It ends at a page that the report lists as
  fetched: what comes after that one was read by the earlier run;
- every `urls` entry with `kind: page` that is `skipped` because the run was
  stopped, and every `retry.unfinished_pages` entry of the report of a retry
  run, is treated the same way;
- every `detail_problems` entry with `outcome: error` has its detail page
  fetched again. Its listing page is read once more to get the listing
  fields (from the cache when the cache is on and the entry is fresh;
  otherwise it is one more request), and only the items that link to a
  failed detail page are written;
- every `retry.unfinished` entry, in the report of a retry run, is treated the
  same way;
- failed sitemap files are not retried (`retry.sitemaps_not_retried`).

The items go to a file of their own: `<output>.retry.<ext>` beside the
recipe's output (`out/books.csv` gives `out/books.retry.csv`) unless `-o`
is given. When that file exists, from an earlier retry, or its part file does,
from an interrupted one, the next free name is
used: `out/books.retry2.csv`, `out/books.retry3.csv` and so on. Read
`output.path` from the report to know which one it was. A file named with
`-o` is replaced. The output of the first run is not changed; merging is up
to you.

A retry run is as polite as any other: robots.txt is read again and obeyed,
`Crawl-delay` and the rate limit apply, and so do `request.max_total_pages`
and `pagination.max_pages`.

**A report is input and is not trusted.** It must have `schema_version: 1`
and the `recipe` name of the recipe it is used with, and every address taken
from it must be on one of the recipe's `allowed_hosts`. If one is not, the
command ends with exit code 2 before a single request is made. Addresses that
are not usable http(s) URLs are left out and counted in `retry.unusable`.
A report can still make scrapekit ask for any page on the recipe's own hosts
that robots.txt allows, so treat a report from somebody else like a recipe
from somebody else.

The report of a retry run has the same shape as any run report, with:

<!-- example: retry -->
```json
{"report": "first.json", "pages": 1, "detail_pages": 0, "sitemaps_not_retried": 0, "unusable": 0, "unplaced": 0, "unfinished": [], "unfinished_pages": [], "listing_errors": [], "already_fetched": []}
```

`unfinished` lists the failed detail pages that this run did not get to, each
with `page_url`, `url` and `reason`: the listing page failed or is now blocked,
no item on it links to the detail page any more, or the page limit was reached.
Nothing was written for them, except that an item whose detail page fell behind
the page limit is written without its detail fields. When the list is not empty
the exit code is 1, and another retry with this report tries them again. A detail
page that was requested and failed again is in `detail_problems`, as in any run.
`listing_errors` names the pages in `urls` that failed and were only read for
their detail links, so that a further retry does not follow the pages behind
them.

`unfinished_pages` lists the failed listing pages that this run did not get to
because the page limit was reached, each with `url`, `requested`, `start_url`
(as in `urls[]`) and `reason`. The pages behind them were not reached either.
When the list is not empty the exit code is 1, and another retry with this report
goes on from them. `already_fetched` names the listing pages that earlier runs
wrote, so that a further retry does not write them again; it is empty when
nothing is left to retry. `unplaced` counts the failed listing pages that
`pagination.template` does not give within `max_pages`: they are fetched, but not
the pages behind them, and that alone does not make the exit code 1.

These keys are new in 0.4.4 (`unfinished` and `listing_errors` in 0.4.3), and so
are `urls[].requested` and `urls[].start_url`. Reports of 0.4.0 to 0.4.3 can still
be retried from. Two things cannot be known from them: pages that an earlier
retry left out without saying so, and which pages an interrupted run had written.

The report of an interrupted run can be used as well. Together with the part file
(`output.partial_path`) the retry then makes up the whole. For a run that was not a
retry itself, `--resume` does the same and leaves one file.

A report that names no failed page gives exit code 0, no request and no
output file.

## `scrapekit check RECIPE --json`

```console
$ scrapekit check demo.yml --json --probe
```

<!-- example: check -->
```json
{
  "schema_version": 1,
  "command": "check",
  "valid": true,
  "exit_code": 0,
  "path": "demo.yml",
  "problems": [],
  "recipe": {
    "name": "demo_books",
    "start_urls": [
      "http://127.0.0.1:8765/index.html",
      "http://127.0.0.1:8765/private/staff-picks.html"
    ],
    "sitemaps": [],
    "allowed_hosts": [
      "127.0.0.1:8765"
    ],
    "user_agent": "scrapekit-demo/0.4 (bundled demo site on 127.0.0.1)",
    "fields": [
      "sku",
      "title",
      "author",
      "price",
      "in_stock",
      "rating",
      "tags",
      "url",
      "blurb"
    ],
    "output": {
      "path": "out/demo_books.jsonl",
      "format": "jsonl"
    },
    "rate_limit": 20.0,
    "max_total_pages": 10000
  },
  "probe": {
    "ok": true,
    "url": "http://127.0.0.1:8765/index.html",
    "outcome": "ok",
    "reason": "",
    "status": 200,
    "from_cache": false,
    "items_matched": 4,
    "items_dropped": 0,
    "first_item": {
      "sku": "PL-001",
      "title": "The Quiet Orchard",
      "author": "Mira Halden",
      "price": 12.5,
      "in_stock": 7,
      "rating": 4,
      "tags": [
        "fiction",
        "rural"
      ],
      "url": "http://127.0.0.1:8765/books/pl-001.html",
      "blurb": "A widow inherits an apple orchard in the hill country and spends one harvest season deciding whether to sell it."
    },
    "next_page": "http://127.0.0.1:8765/page-2.html"
  }
}
```

`probe` is `null` without `--probe`. With it, `probe.ok` is true when at
least one item matched; `probe.outcome` is `ok`, `blocked`, `skipped` or
`error`, and `probe.reason` says why when `ok` is false. `first_item` has
the fields of the recipe.

An invalid recipe gives exit code 2 and:

<!-- example: check-invalid -->
```json
{
  "schema_version": 1,
  "command": "check",
  "valid": false,
  "exit_code": 2,
  "path": "bad.yml",
  "problems": [
    "start_urls: 'example.com' is not an absolute http(s) URL",
    "items.selector is not a valid CSS selector (Malformed attribute selector at position 3)"
  ],
  "recipe": null,
  "probe": null
}
```

## `scrapekit demo-site`: a site to scrape, without the network

```console
$ scrapekit demo-site --port 8765 --json
```

Serves the demo site that is installed with scrapekit: a fictional book
catalogue of three listing pages, twelve book pages and a robots.txt that
disallows `/private/`. **It listens on `127.0.0.1` and there is no option to
make it listen anywhere else.** `--port 0` picks a free port.

With `--json` it prints one line as soon as the site accepts connections:

<!-- example: demo-site -->
```json
{"schema_version": 1, "command": "demo-site", "url": "http://127.0.0.1:8765", "host": "127.0.0.1", "port": 8765, "pid": 12345, "recipe": "/path/to/site-packages/scrapekit/demo/recipe.yml", "site": "/path/to/site-packages/scrapekit/demo/site"}
```

`url` is what to pass to the recipe as `base_url`; `recipe` is the path of
the installed demo recipe. The command then runs until it is stopped, and
ends with **exit code 0** when it receives SIGINT (Ctrl+C) or SIGTERM, on
Windows Ctrl+C or Ctrl+Break, or after `--max-seconds N`. A process that is
killed outright (`SIGKILL`, `TerminateProcess`) ends with whatever code the
operating system gives it; nothing is left behind either way, because the
site writes no files.

`scrapekit demo-recipe` prints the demo recipe, and `scrapekit demo-recipe
--path` prints where it is installed. The whole demo, from another program:

```console
$ scrapekit demo-site --port 8765 --json
$ scrapekit run "$(scrapekit demo-recipe --path)" --var base_url=http://127.0.0.1:8765 -o out/demo_books.jsonl --json -q
```

That run always gives the same result: exit code 0, 11 items, `totals.ok`
14 (3 listing pages and 11 detail pages), `totals.blocked` 1,
`totals.error` 0 and `totals.items_dropped` 1. It takes about a second: the
recipe allows 20 requests a second, which is meant for this local site only.

## From Python

```python
from scrapekit import demo_recipe_path, demo_site, scrape

with demo_site() as base_url:                      # 127.0.0.1, a free port
    report = scrape(demo_recipe_path(), {"base_url": base_url}, output="out/demo_books.jsonl")
print(report["exit_code"], report["totals"]["items"], report["output"]["path"])
```

`scrape(recipe, variables=None, *, output=None, report_path=None,
use_cache=True, retry_failed=None)` runs a recipe file (or a `Recipe`) and
returns the run report as a `dict`, the same object `run --json` prints. It
raises `scrapekit.ScrapekitError` where the command would end with exit
code 2. With `retry_failed` and no `output` it picks the file name the way
the command does. `demo_site(port=0)` is a context manager that serves the demo site
in a background thread and gives its URL. `load_recipe`, `run_recipe`,
`load_retry_plan` and `build_report` are the steps `scrape` is made of; the
[reference](reference.md#library) describes them.

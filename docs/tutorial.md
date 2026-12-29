# Tutorial: five minutes with the bundled site

Everything here runs against a fictional book shop that ships with the
repository (`examples/site`) and is served on your own machine. No request
leaves it. The output below was copied from real runs on Linux; timings will
differ on yours.

You need a clone with scrapekit installed (see the README) and two terminals,
both in the repository folder.

## 1. Start the site

Terminal 1:

```console
$ scrapekit serve examples/site
Serving examples/site at http://127.0.0.1:8765 (loopback only); press Ctrl+C to stop.
```

Leave it running. Open `http://127.0.0.1:8765/` in a browser if you want to
see what is about to be scraped: three catalogue pages with twelve books.

## 2. Check the recipe

A recipe is a YAML file that says where to start, what an item is, and which
fields to read from it. `examples/books.yml` is the one for this site.
Terminal 2:

```console
$ scrapekit check examples/books.yml
OK: books (examples/books.yml)
  start URLs:  1
    http://127.0.0.1:8765/index.html
  user agent:  scrapekit-example/0.1 (local fixture demo)
  politeness:  2 request(s)/s per host, concurrency 2, 2 retries (backoff 0.5s), timeout 10s
  page limit:  10000 page(s) per run, of every kind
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

`check` made no request. It only read the file, so it is safe to run on a
recipe for any site.

## 3. Probe the first page

`--probe` fetches one page and shows what the selectors find, which is the
quickest way to get a recipe right:

```console
$ scrapekit check examples/books.yml --probe
  ...
  probe:       http://127.0.0.1:8765/index.html [HTTP 200]: 4 item(s) matched, 0 dropped
    first item: {"sku": "PL-001", "title": "The Quiet Orchard", "author": "Mira Halden", "price": 12.5, "in_stock": 7, "rating": 4, "tags": ["fiction", "rural"], "url": "http://127.0.0.1:8765/books/pl-001.html"}
    next page:  http://127.0.0.1:8765/page-2.html
```

## 4. Run it

```console
$ scrapekit run examples/books.yml
Recipe: books (1 start URL, 2 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [cache, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-3.html  [200, 3 item(s)]
Done: 11 item(s) from 3 page(s) in 1.03s
  requests: 2 page + 1 robots.txt, cache hits: 1, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out/books.csv (csv)
```

Three things to notice:

- The first page came from the **cache**: the probe in step 3 had already
  downloaded it, and scrapekit does not ask a site twice for the same page
  within the cache's lifetime.
- Three requests (robots.txt and two pages) took a second. That is the
  **rate limit** of two requests per second, not the network.
- **One item was dropped.** One of the twelve books has no price, and the
  recipe marks `price` as `required`.

```console
$ head -4 out/books.csv
sku,title,author,price,in_stock,rating,tags,url
PL-001,The Quiet Orchard,Mira Halden,12.5,7,4,fiction | rural,http://127.0.0.1:8765/books/pl-001.html
PL-002,Signals in the Salt,Tomas Verrin,18.0,3,5,science | oceans,http://127.0.0.1:8765/books/pl-002.html
PL-003,A Ledger of Small Hours,Ines Okafor,9.99,0,4,poetry,http://127.0.0.1:8765/books/pl-003.html
```

Run it again and every page comes from the cache; only robots.txt is asked
for again:

```console
$ scrapekit run examples/books.yml
Recipe: books (1 start URL, 2 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [cache, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [cache, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-3.html  [cache, 3 item(s)]
Done: 11 item(s) from 3 page(s) in 0.05s
  requests: 0 page + 1 robots.txt, cache hits: 3, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 1
Wrote out/books.csv (csv)
```

## 5. See robots.txt at work

The site's robots.txt says `Disallow: /private/`. The next recipe lists a
page from that area as a start URL; it is reported and never requested
(`--refresh` ignores the cache from the runs above):

```console
$ scrapekit run examples/catalogue_jsonl.yml --refresh
Recipe: catalogue_jsonl (2 start URLs, 4 request(s)/s per host)
  blocked  http://127.0.0.1:8765/private/staff-picks.html  [robots.txt]
  fetched  http://127.0.0.1:8765/index.html  [200, 4 item(s)]
  fetched  http://127.0.0.1:8765/page-2.html  [200, 4 item(s)]
Done: 8 item(s) from 2 page(s) in 0.54s
  requests: 2 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 1, errors: 0, items dropped (missing required field): 0
Wrote out/catalogue.jsonl (jsonl)
```

There is no option that turns this off.

## 6. Follow links into detail pages, with a limit

`examples/books_detail.yml` follows the link of every book and adds two
fields from the page behind it. Every detail page is one more request, so
this is where a crawl gets long. `--max-total-pages` caps the whole run:

```console
$ scrapekit run examples/books_detail.yml --max-total-pages 4 -o out/first.csv --refresh
Recipe: books_detail (1 start URL, 4 request(s)/s per host)
  fetched  http://127.0.0.1:8765/index.html  [200, 4 item(s)]
  detail   http://127.0.0.1:8765/books/pl-001.html  [200]
  detail   http://127.0.0.1:8765/books/pl-002.html  [200]
  detail   http://127.0.0.1:8765/books/pl-003.html  [200]
  limit    request.max_total_pages (4) reached; 2 URL(s) were not fetched
Done: 4 item(s) from 1 page(s) in 1.04s
  detail pages: 3, items kept without detail fields: 1
  requests: 4 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 0, errors: 0, items dropped (missing required field): 0
  stopped at request.max_total_pages (4): 2 URL(s) were not fetched; raise the limit or use --max-total-pages to get them
Wrote out/first.csv (csv)
```

One listing page and three detail pages are four pages; the fourth book kept
its listing fields and has empty detail fields. Without the option the limit
is 10000 pages, and the full run gives all eleven books.

## 7. Awkward sites

`examples/shapes` holds nine more small sites, each with one property that
real sites have and tidy fixtures do not: broken HTML, redirect chains, pages
that fail, a robots.txt with wildcards, pages that are not UTF-8. Stop the
server in terminal 1 (Ctrl+C) and start the one with redirects; its routes
file tells the server which paths redirect where:

```console
$ scrapekit serve examples/shapes/redirects/site --routes examples/shapes/redirects/routes.json
Serving examples/shapes/redirects/site at http://127.0.0.1:8765 (loopback only, with 13 route(s) from examples/shapes/redirects/routes.json); press Ctrl+C to stop.
```

```console
$ scrapekit run examples/shapes/redirects/recipe.yml
Recipe: shape_redirects (2 start URLs, 5 request(s)/s per host)
  fetched  http://127.0.0.1:8765/list.html  [200, 5 item(s)]
  detail   http://127.0.0.1:8765/d/1.html  [200]
  blocked  http://127.0.0.1:8765/go/4  [robots.txt]
  error    http://127.0.0.1:8765/go/5  [redirect to http://elsewhere.test/d/5.html leaves the allowed hosts]
  detail   http://127.0.0.1:8765/d/2.html  [200]
  skipped  http://127.0.0.1:8765/start  [redirects to http://127.0.0.1:8765/list.html, which was already visited]
  error    http://127.0.0.1:8765/go/3  [more than 5 redirects]
  fetched  http://127.0.0.1:8765/list-2.html  [200, 2 item(s)]
  detail   http://127.0.0.1:8765/d/6.html  [200]
  detail   http://127.0.0.1:8765/d/7.html  [200]
  skipped  http://127.0.0.1:8765/back  [redirects to http://127.0.0.1:8765/list.html, which was already visited]
Done: 7 item(s) from 2 page(s) in 4.85s
  detail pages: 4, items kept without detail fields: 3
  requests: 24 page + 1 robots.txt, cache hits: 0, retries: 0
  blocked by robots.txt: 1, errors: 2, items dropped (missing required field): 0
Wrote out/shape_redirects.jsonl (jsonl)
```

The exit code of this run is 1, because two detail pages failed: one
redirects in a circle and one to another host. That is what the fixture is
for; `expected.json` next to the recipe lists exactly this outcome, and
`python scripts/score_shapes.py` checks all nine shapes at once (see
[measurements](measurements.md)).

## Where next

- [reference.md](reference.md): every option and recipe key.
- [troubleshooting.md](troubleshooting.md): when a run does not do what you
  expected.
- Before pointing a recipe at a site you do not run, read "Responsible use"
  in the README.

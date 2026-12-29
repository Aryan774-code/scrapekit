# Measurements

What was measured, how, and what it does and does not show.

## Items extracted from awkward sites

`examples/shapes` holds nine small fixture sites. Each has one property that
real sites have: broken HTML, relative and `<base>` links, redirect chains,
slow and failing pages, a robots.txt with wildcards and a `Crawl-delay`,
pagination that loops, pages that are not UTF-8. Each comes with a recipe and
an `expected.json`: the items a correct run gives, written by hand from what
a browser shows for that page.

**The data is synthetic and was written alongside the tool**, by the same
author, in the same session as the fixes below. It shows that these 68 items
come out right; it is not an estimate of how scrapekit does on websites in
general, and nothing here was run against a real website.

`python scripts/score_shapes.py` runs all nine recipes and compares. The
sites are answered in-process and time is virtual, so it takes a second.

| Shape | Expected items exactly right | Fields right | Items that should not be there |
| --- | --- | --- | --- |
| `base-href` | 5 of 5 | 20 of 20 | 0 |
| `broken-html` | 6 of 7 | 27 of 28 | 0 |
| `encodings` | 11 of 11 | 22 of 22 | 0 |
| `pagination-loops` | 8 of 8 | 16 of 16 | 0 |
| `pagination-template` | 6 of 6 | 12 of 12 | 0 |
| `redirects` | 7 of 7 | 21 of 21 | 0 |
| `relative-links` | 12 of 12 | 48 of 48 | 0 |
| `robots-wildcards` | 5 of 5 | 10 of 10 | 0 |
| `slow-failing` | 7 of 7 | 14 of 14 | 0 |

In total **67 of 68** expected items and 190 of 191 fields, with no item
that should not be there. The numbers of failed and blocked pages match the
expected ones in every shape (5 errors and 8 blocked URLs in all).

### Before and after

The first run of this set, against the code as it was in 0.2.0 plus the
review fixes, gave **66 of 68** items, 189 of 191 fields and 1 item that
should not be there. The set exposed three bugs, which were then fixed, so
the table above is not an independent result for those cases:

1. `broken-html`: an item without a price took the price of the next item,
   because unclosed `<li>` elements nest in the parser. Fixed: a field
   belongs to the innermost item around it.
2. `pagination-loops`: a next link to the same page under another address
   (`?s=1`) duplicated its item. Fixed: a page identical to the one before
   it ends the chain, for next links as it already did for templates.
3. `robots-wildcards`: the politeness check below failed. See there.

One miss remains and is not fixed: an unknown entity (`&unknown;`) loses its
semicolon in the text. That comes from the HTML parser (BeautifulSoup on
`html.parser`); a browser keeps it.

## Politeness: the gaps between requests

The same simulated runs record the (virtual) time of every request,
robots.txt and retries included. The test
`test_no_two_requests_to_a_host_are_closer_than_the_interval` asserts, for
each of the nine shapes, that no two consecutive requests to the host are
closer than the interval that applies: `1 / rate_limit`, or the
`Crawl-delay` of robots.txt when that is longer. Because the clock is
virtual, the comparison is exact (to float rounding) and does not depend on
how fast the machine is.

| Shape | Requests | Interval asked for | Smallest gap measured |
| --- | --- | --- | --- |
| `base-href` | 9 | 0.20 s | 0.20 s |
| `broken-html` | 2 | 0.25 s | 0.25 s |
| `encodings` | 12 | 0.20 s | 0.20 s |
| `pagination-loops` | 7 | 0.20 s | 0.20 s |
| `pagination-template` | 5 | 0.20 s | 0.20 s |
| `redirects` | 25 | 0.20 s | 0.20 s |
| `relative-links` | 15 | 0.20 s | 0.20 s |
| `robots-wildcards` | 6 | 2.00 s (Crawl-delay) | 2.00 s |
| `slow-failing` | 14 | 0.50 s | 0.50 s |

That is 95 requests in nine runs. Before the fix, `robots-wildcards` showed
a smallest gap of 0.20 s against the 2.00 s asked for: the first page
followed the robots.txt request after the recipe's own interval, because the
`Crawl-delay` was only known once robots.txt had been read. Now the delay
also applies to the request after robots.txt.

Further tests on the `slow-failing` run check that a `Retry-After: 3` holds
back every request to the host for three seconds and that a five-second
answer is not followed by a burst. What this does not show: behaviour over a
real network, where the gap between two requests arriving at a server also
depends on latency. `test_requests_to_one_host_are_spaced_out` checks the
spacing once over a loopback socket with a real clock.

## Memory per page

`python scripts/memory_per_page.py` crawls a made-up site in-process the way
the command line does (items are written out, not kept) and reports the peak
of traced Python memory divided by the number of pages. On CPython 3.12,
Linux, x86-64:

| Recipe | Pages | Peak per page |
| --- | --- | --- |
| listing pages only, 10 items each | 2000 | 1.0 KiB |
| listing pages only, 10 items each | 6000 | 0.7 KiB |
| 1 listing page per 10 detail pages | 2000 | 2.0 KiB |
| 1 listing page per 10 detail pages | 6000 | 1.8 KiB |

So a run at the default `request.max_total_pages` of 10000 keeps on the
order of 10 to 20 MiB of bookkeeping, and one at the maximum of 1000000 on
the order of 1 to 2 GiB. The detail figure grows with the size of the detail
fields (here about 330 characters per page), since they are kept so that a
link shared by several items is fetched once. Not included: the items of
later start URLs that wait for earlier chains, see the README.

## Property-based tests

`tests/test_properties.py` uses hypothesis (200 examples per property,
derandomised, so every run uses the same examples). While the tests were
written they were also run with fresh random examples, 2000 per property,
several times. They found three bugs, all in URL handling, each now a
regression test with the failing input:

- `http://<` was accepted, with the host `%3C`, and normalising the result
  again gave `%3c`. Hosts that are not a name or an address are now refused.
- `http://h.test/%2e` came out without a path and `/a/%2e` as `/a` instead
  of `/a/`. Dot segments are now resolved as RFC 3986 describes.
- `http://0000:000⁇@host.test`: the standard library refuses the host part
  with a message that quotes it, password included, and that message was
  passed on. It is now replaced by one with the credentials redacted.

No failure was found for robots.txt parsing (which also agrees with
`urllib.robotparser` wherever the order of rules does not matter, and with a
regular-expression reference for wildcards), for `Retry-After`, or for
recipe validation.

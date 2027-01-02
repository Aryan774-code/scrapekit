# Troubleshooting

The messages a new user is most likely to meet, and what to do about them.
Add `-v` to any command to see retries and waits on stderr, and `--report
run.json` to `run` to get the reason for every URL in one file.

## Installing and starting

**`pip install scrapekit` installed something else, or nothing.** scrapekit
is not on PyPI; a package of that name there is not this project. Install
from a clone or from a release file, as the README describes.

**`scrapekit: command not found`.** The virtual environment is not active.
Activate it (`source .venv/bin/activate`, on Windows `.venv\Scripts\activate`)
or run `python -m scrapekit` with the environment's Python.

**`error: cannot serve examples/site on port 8765: [Errno 98] Address already
in use`** (the wording differs on Windows and macOS). Another `scrapekit
serve` is still running, or another program uses the port. Stop it, or use
`--port 8766` and pass `--var base_url=http://127.0.0.1:8766` to `check` and
`run`. The sitemap example only works on port 8765, because the fixture
sitemap names that port.

## Recipes

**`error: recipe.yml: 3 problems found`.** Every problem is listed with the
key it belongs to; fix them all and run `scrapekit check` again. Common ones:

- `unknown key 'atr'`: a typo. The keys are in [reference.md](reference.md).
- `is not a valid CSS selector`: quote selectors that contain `#`, `[` or
  `:` in YAML, for example `next: 'a[rel="next"]'`.
- `is not a valid regular expression`: write regular expressions in single
  quotes (`'(\d+)'`), so that YAML leaves the backslashes alone.
- `undefined variable '${base_url}'`: define it under `vars` or pass
  `--var base_url=...`.
- `contains credentials`: URLs of the form `user:password@host` are not
  supported.
- `must be a number > 0 and <= 1000` and the like: the limits are in the
  reference.

**`invalid YAML`.** The file is not YAML at all: a tab used for indentation,
an unclosed quote or bracket, or a value YAML reads as an impossible date.
The message gives the line.

## Runs that fetch nothing

**`blocked ... [robots.txt]`.** The site's robots.txt disallows that URL for
your `user_agent`. This is the site's decision and there is no option to
override it.

**`blocked ... [host disallowed, robots.txt unreachable: ...]` or `[... HTTP
503]`.** robots.txt could not be read, so scrapekit does not know the rules
and stays away. Check that the site is up (for the examples: that `scrapekit
serve` is running, on the port the recipe uses).

**`blocked ... [host skipped: robots.txt asks for a Crawl-delay of ...]`.**
The site asks for a longer pause between requests than
`request.max_crawl_delay` (60 seconds by default). Raise that setting, up to
3600, if you are willing to wait that long per page.

**`No page was fetched, so out/items.csv was not written`**, exit code 1. An
existing output file is left as it was. The lines above say why each start
URL failed.

**`skipped ... [host not in allowed_hosts]`.** A next link, a detail link or
a redirect leaves the hosts of your start URLs. Add the host to
`allowed_hosts` if you mean to follow it. Note that `www.example.org` and
`example.org` are different hosts, and so is a different port.

## Runs that fetch something, but not what you wanted

**0 items on a page that has them in the browser.** Use `check --probe`. If
it reports `0 item(s) matched`, the selector does not fit the HTML the
server sends. View the page source (not the browser's inspector): if the
items are not in it, the page builds them with JavaScript, which scrapekit
does not run.

**Items dropped (missing required field).** A field marked `required` had no
value: the selector matched nothing in that item, or the `regex` or `type`
did not fit the text. Remove `required` for a moment to see the items with
an empty field.

**Only ten pages.** `pagination.max_pages` is 10 by default, per start URL.
Raise it in the recipe or with `--max-pages`.

**`stopped at request.max_total_pages (10000)`.** The run-wide page limit
was reached. Raise `request.max_total_pages` (up to 1000000) or pass
`--max-total-pages`; see the README on what that means for memory.

**Strange characters in the text.** The page declares one encoding and uses
another, or declares none. scrapekit follows the byte order mark, then the
`Content-Type` header, then `<meta charset>` anywhere in the head of the page,
then an XML declaration, then assumes UTF-8; a name that is no encoding
(`charset=none`) is passed over, as browsers do. A page served as XML goes by its
XML declaration before `<meta>`. Bytes that do not fit become `�`. Encoding names are read as
browsers read them: `gb2312` is GB 18030, `shift_jis` is windows-31j,
`euc-kr` is windows-949, `iso-8859-9` is windows-1254, `big5` includes the
Hong Kong characters and `euc-jp` the ones Windows added, such as `①`. Pages
cached by scrapekit 0.4.3 or older keep the text they were stored with; use
`--refresh` once.

**An unknown entity such as `&foo;` loses its semicolon** (`&foo`). That is
how the HTML parser scrapekit uses reads it; see the measurements page.

**The run is slow.** That is usually the rate limit doing its job: one
request per second per host by default, and a `Crawl-delay` in robots.txt
can make it slower. `-v` shows retries and backoff waits.

**It keeps returning old data.** Pages are cached for `cache.ttl` seconds
(a day by default). Use `--refresh` to download again, or `--no-cache`.

## Interrupting and resuming

**`error: cannot resume out/items.csv.part: the recipe or the output format
changed since the interrupted run`.** `--resume` only continues with the
same selectors, start URLs, pagination and format. Undo the change, or run
without `--resume` to start over.

**`note     nothing to resume for ...; starting from the beginning`.** There
is no part file next to that output path. The output path (`-o`) must be the
same as in the interrupted run, and a run that ended normally leaves no part
file.

**Some pages failed and I want only those again.** Run with `--report
run.json`, then `scrapekit run RECIPE --retry-failed run.json`. The retried
items go to `<output>.retry.<ext>`; the first output is not changed, and a
second retry writes `<output>.retry2.<ext>`.

**`note     2 listing page(s) could not be fetched again, nor the pages behind
them`**, exit code 1. The retry reached `request.max_total_pages`. Retry once more
with the report of this retry (`--report`); it goes on where this one stopped.

**`note     that run was interrupted`.** The report comes from a run that was
stopped. The retry fetches what that run had not finished; its part file has the
rest. If that run was not a retry itself, run the recipe with `--resume` instead,
which gives one complete file.

**`note     1 failed detail page(s) could not be fetched again`**, exit code 1. The
retry reads the listing page again to find the item. The lines below the note say
what was in the way. If the listing page failed, retry once more with the report
of this retry. If no item links to the detail page any more, the site has changed:
run the recipe itself.

**`note     2 page(s) that failed before the interruption are not fetched
again now`.** `--resume` only goes on with what was not done yet. Use
`--retry-failed` with the report of the resumed run to fetch them.

**`note     1 failed listing page(s) are not among the pages that
pagination.template gives up to max_pages`.** The page is fetched, but not
the ones behind it, because its place in the list is not known. If the first
run had `--max-pages`, use the same value for the retry.

**`error: cannot retry from run.json: its schema_version is null, not 1`.**
The report was written by scrapekit 0.3 or older. Run the recipe again with
`--report` to get a report that can be retried from.

**`error: cannot retry from run.json: it names 1 address(es) outside the
recipe's allowed_hosts`.** The report does not belong to this recipe, the
recipe's start URLs changed (another port, for example), or the file was
edited. Nothing was requested. Use the report with the recipe and the
`--var` values of the run that wrote it.

## Windows

- Use `.venv\Scripts\activate` and `python -m scrapekit` if the `scrapekit`
  command is not found.
- Output files are UTF-8. Excel opens UTF-8 CSV correctly through "Data >
  From Text/CSV"; a double click may show accented letters wrongly.
- A title the console cannot display is printed with `\x..` escapes rather
  than stopping the run; the output file is not affected.

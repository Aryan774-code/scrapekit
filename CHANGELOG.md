# Changelog

## Unreleased

### Added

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

### Fixed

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

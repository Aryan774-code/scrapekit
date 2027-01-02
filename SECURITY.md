# Security

## Reporting a problem

Please report security problems privately, through GitHub's private
vulnerability reporting: on the repository page
(<https://github.com/Aryan774-code/scrapekit>) open the **Security** tab and
choose **Report a vulnerability**. Do not open a public issue for something
that could put users at risk.

Say which version you used, what you did and what happened; a recipe and a
few lines of HTML that reproduce it are ideal. This is a small project
maintained in spare time: there is no guaranteed response time and no bounty.
Fixes go into the next release; only the latest release is maintained.

## What scrapekit does to protect you and the sites you scrape

scrapekit downloads pages from servers you do not control and reads recipe
files you may have copied from somewhere. It treats both as untrusted.

- **Recipes are data.** They are read with `yaml.safe_load`; a recipe cannot
  run code. Numbers have upper bounds, and a file that YAML aliases blow up
  to more than a million values is refused.
- **Where requests go.** Only `http` and `https` URLs are requested. Next
  links, detail links, sitemap URLs and redirects may not leave the hosts of
  the start URLs and `allowed_hosts`, and every redirect hop is checked.
- **robots.txt is always obeyed**, for every host and every redirect hop,
  against the URL that is really sent (`..` and `%2e` resolved first). When
  it cannot be read, the host is not crawled. There is no switch for this.
- **Load on the site** is bounded by a per-host rate limit, a concurrency
  limit, capped retries, `Crawl-delay`, `Retry-After`, and a limit on the
  pages of one run.
- **Size.** Page bodies are limited while they are downloaded (10 MiB by
  default, after decompression), robots.txt to 512 KiB, sitemaps are read
  without an XML parser (no entity expansion), and the number of pages per
  run is capped, which bounds memory.
- **Credentials.** URLs of the form `user:password@host` are refused, and
  messages, logs, the report and the cache show `***@` in their place.
- **Output.** Files are written atomically. CSV cells can be defused for
  spreadsheets with `output.escape_formulas: true`.
- **A run report is input.** `--retry-failed` takes addresses from a report
  file, so it checks every one of them: it must be a usable http(s) URL on
  the recipe's `allowed_hosts`, and one address that is not makes the whole
  report unusable before any request. What passes goes through the same
  pipeline as any page: robots.txt, the rate limit, `Crawl-delay` and the
  page limits.
- **The bundled servers** (`scrapekit serve`, `scrapekit demo-site`) listen
  on 127.0.0.1 only; neither has an option for another address. `serve`
  serves nothing outside the directory it was given, also not through a
  symbolic link or a junction in it, and `demo-site` only the demo site inside
  the package. (A program that can change the directory while it is served can
  get around the check.)

## What it does not protect against

- **The content you scrape.** Text from a page is written to your output as
  it is. If you load it into a spreadsheet (without `escape_formulas`), a
  database, a shell or a web page, treating it safely is up to you.
- **Requests to private addresses.** A recipe can name any host, including
  `localhost` and addresses inside your network, and a host name can resolve
  to one. Do not run recipes you have not read on a machine that can reach
  services you would not show to the recipe's author. `allowed_hosts` limits
  where links and redirects lead, not what a start URL may be.
- **Where a recipe writes.** `output.path` and `cache.dir` are any path the
  user running scrapekit may write to; an existing file at the output path
  is replaced. Check them in a recipe you did not write. Without `output.path`
  the file is always directly inside `out`: a recipe whose `name` contains
  `/` or `\` is refused.
- **A report from somebody else.** Within the recipe's own hosts, a report
  decides which pages `--retry-failed` asks for (robots.txt permitting).
  Treat a report you did not write like a recipe you did not write.
- **The cache directory.** Cached pages are stored unencrypted, and anyone
  who can write to that directory can change what a later run reads.
- **A password with `/`, `?` or `#` in it.** In a URL the host part ends at
  those characters, so `http://user:pa/ss@host/` is not recognised as
  carrying credentials and is shown as written. Percent-encode them, or
  better, do not put passwords in URLs.
- **Slow servers.** `timeout` applies to each network operation, not to a
  whole response; a server that trickles data can hold a connection for long.
- **TLS and proxies** are whatever `httpx` does by default with your
  environment.
- **Legal and ethical questions.** Whether you may scrape a site, and what
  you may do with the data, is not something a tool can decide. See
  "Responsible use" in the README.

"""Allow ``python -m scrapekit`` as an alternative to the console script."""

from scrapekit.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

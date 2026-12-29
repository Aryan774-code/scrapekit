"""scrapekit: a polite, config-driven web scraping toolkit.

Typical library use::

    from scrapekit import scrape

    report = scrape("examples/books.yml", {"base_url": "http://127.0.0.1:8765"})
    print(report["totals"]["items"], "items written to", report["output"]["path"])

``scrape`` returns the run report as a ``dict`` (see ``docs/integration.md``).
``load_recipe`` and ``run_recipe`` are the two steps it is made of, for when
you want the :class:`CrawlResult` itself.
"""

from scrapekit._version import __version__
from scrapekit.api import scrape
from scrapekit.demo import demo_recipe_path, demo_site
from scrapekit.engine import crawl, run_recipe
from scrapekit.errors import FetchError, RecipeError, RobotsDisallowed, ScrapekitError
from scrapekit.recipe import Recipe, load_recipe, parse_recipe
from scrapekit.report import REPORT_SCHEMA_VERSION, build_report
from scrapekit.results import CrawlResult
from scrapekit.retry import load_retry_plan

__all__ = [
    "REPORT_SCHEMA_VERSION",
    "CrawlResult",
    "FetchError",
    "Recipe",
    "RecipeError",
    "RobotsDisallowed",
    "ScrapekitError",
    "__version__",
    "build_report",
    "crawl",
    "demo_recipe_path",
    "demo_site",
    "load_recipe",
    "load_retry_plan",
    "parse_recipe",
    "run_recipe",
    "scrape",
]

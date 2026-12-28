"""scrapekit: a polite, config-driven web scraping toolkit.

Typical library use::

    from scrapekit import load_recipe, run_recipe

    recipe = load_recipe("examples/books.yml")
    result = run_recipe(recipe)
    print(len(result.items), "items written to", result.output_path)
"""

from scrapekit.engine import crawl, run_recipe
from scrapekit.errors import FetchError, RecipeError, RobotsDisallowed, ScrapekitError
from scrapekit.recipe import Recipe, load_recipe, parse_recipe
from scrapekit.results import CrawlResult

__version__ = "0.1.0"

__all__ = [
    "CrawlResult",
    "FetchError",
    "Recipe",
    "RecipeError",
    "RobotsDisallowed",
    "ScrapekitError",
    "__version__",
    "crawl",
    "load_recipe",
    "parse_recipe",
    "run_recipe",
]

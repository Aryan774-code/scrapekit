"""Score scrapekit against the fixture site shapes in ``examples/shapes``.

Every shape is a small site with one awkward property (broken HTML, redirect
chains, pages that fail, ...), a recipe, and ``expected.json``: the items a
correct run gives, written by hand from what a browser shows. This script
runs each recipe and counts how many expected items and fields it got.

Nothing is sent anywhere. The sites are answered in-process (an ``httpx``
mock transport reads the files and applies ``routes.json``), and time is
virtual: the event loop's clock jumps forward instead of waiting, so a crawl
with a two-second ``Crawl-delay`` takes milliseconds, and the gaps between
requests can be measured exactly. The smallest gap per host is reported next
to the interval the recipe and robots.txt ask for.

    python scripts/score_shapes.py            # table
    python scripts/score_shapes.py --json     # the same as JSON
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from scrapekit.devserver import Routes
from scrapekit.engine import crawl
from scrapekit.recipe import Recipe, load_recipe
from scrapekit.results import CrawlResult
from scrapekit.robots import parse_rules

SHAPES = Path(__file__).resolve().parent.parent / "examples" / "shapes"


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next timer instead of waiting for it."""

    def __init__(self) -> None:
        super().__init__()
        self._now = 0.0
        real_select = self._selector.select

        def select(timeout: float | None = None) -> Any:
            if timeout is None:  # nothing is scheduled: only a real event could wake the loop up
                return real_select(0.05)
            self._now += max(timeout, 0.0)
            return real_select(0)

        self._selector.select = select  # type: ignore[method-assign]

    def time(self) -> float:
        return self._now


@dataclass
class Request:
    """One request the simulated sites received."""

    host: str
    target: str  # path and query
    time: float  # virtual seconds since the loop started


@dataclass
class Sites:
    """Answers requests for several host names from directories, without a socket."""

    roots: dict[str, Path]
    routes: dict[str, Routes] = field(default_factory=dict)
    requests: list[Request] = field(default_factory=list)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.netloc.decode("ascii")
        target = request.url.raw_path.decode("ascii")
        self.requests.append(Request(host, target, asyncio.get_running_loop().time()))
        if host not in self.roots:
            return httpx.Response(404, text="unknown host")
        reply = self.routes.get(host, Routes()).respond(self.roots[host], target)
        if reply.delay:
            await asyncio.sleep(reply.delay)
        return httpx.Response(reply.status, headers=reply.headers, content=reply.body)

    def gaps(self, host: str) -> list[float]:
        """Seconds between consecutive requests to ``host``, robots.txt and retries included."""
        times = sorted(request.time for request in self.requests if request.host == host)
        return [later - earlier for earlier, later in zip(times, times[1:])]


def simulate(recipe: Recipe, sites: Sites) -> CrawlResult:
    """Crawl ``recipe`` against ``sites`` on a virtual clock."""

    async def run() -> CrawlResult:
        async with httpx.AsyncClient(transport=httpx.MockTransport(sites.handle),
                                     headers={"User-Agent": recipe.user_agent}) as client:
            return await crawl(recipe, use_cache=False, client=client)

    with asyncio.Runner(loop_factory=VirtualTimeLoop) as runner:
        return runner.run(run())


@dataclass
class Score:
    """How one shape went."""

    shape: str
    expected_items: int
    exact_items: int  # expected items that came out with every field right
    missing_items: int
    extra_items: int  # items that should not be there, duplicates included
    expected_fields: int
    correct_fields: int
    expected_errors: int
    errors: int
    expected_blocked: int
    blocked: int
    requests: int
    interval: float  # seconds the recipe and robots.txt ask for between requests to the host
    smallest_gap: float | None  # None when the host got fewer than two requests
    wrong: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return (self.exact_items == self.expected_items and not self.extra_items
                and (self.errors, self.blocked) == (self.expected_errors, self.expected_blocked))


def shape_names() -> list[str]:
    return sorted(path.name for path in SHAPES.iterdir() if (path / "recipe.yml").is_file())


def load_shape(shape: str, host: str | None = None) -> tuple[Recipe, Sites, dict[str, Any], str]:
    """Return the recipe (pointed at a made-up host), the simulated site, what is expected, and the base URL."""
    directory = SHAPES / shape
    host = host or f"{shape}.test"
    base = f"http://{host}"
    recipe = load_recipe(directory / "recipe.yml", {"base_url": base})
    routes_file = directory / "routes.json"
    sites = Sites({host: directory / "site"}, {host: Routes.load(routes_file)} if routes_file.is_file() else {})
    expected = json.loads((directory / "expected.json").read_text(encoding="utf-8").replace("{base}", base))
    return recipe, sites, expected, base


def requested_interval(recipe: Recipe, sites: Sites, host: str) -> float:
    """The gap this host is owed: the recipe's rate limit, or the Crawl-delay of its robots.txt if that is longer."""
    robots = (sites.roots[host] / "robots.txt").read_text(encoding="utf-8")
    delay = parse_rules(robots).crawl_delay(recipe.user_agent) or 0.0
    return max(1.0 / recipe.request.rate_limit, delay)


def score_shape(shape: str) -> Score:
    recipe, sites, expected, base = load_shape(shape)
    host = base.removeprefix("http://")
    result = simulate(recipe, sites)

    wanted: dict[str, dict[str, Any]] = {item["id"]: item for item in expected["items"]}
    seen: set[str] = set()
    exact = extra = correct_fields = 0
    wrong: list[str] = []
    for item in result.items:
        key = item.get("id")
        if key not in wanted or key in seen:
            extra += 1
            wrong.append(f"extra item {key!r}")
            continue
        seen.add(key)
        right = [name for name, value in wanted[key].items() if item.get(name) == value]
        correct_fields += len(right)
        if len(right) == len(wanted[key]):
            exact += 1
        else:
            wrong.extend(f"{key}.{name}: expected {value!r}, got {item.get(name)!r}"
                         for name, value in wanted[key].items() if name not in right)
    missing = [key for key in wanted if key not in seen]
    wrong.extend(f"missing item {key!r}" for key in missing)
    gaps = sites.gaps(host)
    return Score(shape=shape, expected_items=len(wanted), exact_items=exact, missing_items=len(missing),
                 extra_items=extra, expected_fields=sum(len(item) for item in wanted.values()),
                 correct_fields=correct_fields, expected_errors=expected["errors"], errors=len(result.errors),
                 expected_blocked=expected["blocked"], blocked=len(result.blocked), requests=len(sites.requests),
                 interval=requested_interval(recipe, sites, host), smallest_gap=min(gaps) if gaps else None,
                 wrong=wrong)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the scores as JSON")
    args = parser.parse_args(argv)
    scores = [score_shape(shape) for shape in shape_names()]
    if args.json:
        print(json.dumps([{**vars(score), "passed": score.passed} for score in scores], indent=2, ensure_ascii=True))
        return 0 if all(score.passed for score in scores) else 1
    print(f"{'shape':<20} {'items':>7} {'fields':>9} {'extra':>5} {'errors':>7} {'blocked':>7} {'requests':>8} "
          f"{'interval':>8} {'min gap':>8}")
    for score in scores:
        gap = "-" if score.smallest_gap is None else f"{score.smallest_gap:.2f}s"
        print(f"{score.shape:<20} {score.exact_items:>3}/{score.expected_items:<3} "
              f"{score.correct_fields:>4}/{score.expected_fields:<4} {score.extra_items:>5} "
              f"{score.errors:>3}/{score.expected_errors:<3} {score.blocked:>3}/{score.expected_blocked:<3} "
              f"{score.requests:>8} {score.interval:>7.2f}s {gap:>8}")
        for line in score.wrong:
            print(f"    {line}".encode("ascii", "backslashreplace").decode("ascii"))
    items = sum(score.exact_items for score in scores), sum(score.expected_items for score in scores)
    fields = sum(score.correct_fields for score in scores), sum(score.expected_fields for score in scores)
    print(f"{'total':<20} {items[0]:>3}/{items[1]:<3} {fields[0]:>4}/{fields[1]:<4} "
          f"{sum(score.extra_items for score in scores):>5}")
    print("errors and blocked are 'seen/expected'. Shapes that came out exactly as expected: "
          f"{sum(score.passed for score in scores)} of {len(scores)}")
    return 0 if all(score.passed for score in scores) else 1


if __name__ == "__main__":
    sys.exit(main())

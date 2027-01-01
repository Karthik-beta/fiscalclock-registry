"""Finds leads without an AI model: listed companies from Wikidata (CC0), and their reports with a local Firecrawl.

    python phileas/discover.py list COUNT [SKIP]     # companies.json, the most prominent first, continent by continent
    python phileas/discover.py find SHARD SHARDS     # leads.json, for one shard of companies.json

A lead is a name and links. Phileas reads the dates, so a wrong link gives no entry.
"""

import functools
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pipeline  # noqa: E402

API = "http://localhost:3002/v2"
COUNTRIES = "SELECT DISTINCT ?country ?iso WHERE { VALUES ?continent { %s } ?country wdt:P30 ?continent ; wdt:P297 ?iso }"
CONTINENTS = "wd:Q15 wd:Q48 wd:Q49 wd:Q18 wd:Q55643"  # not Europe, which has its own source
# One country at a time: Wikidata cuts off a query that asks for a whole continent.
QUERY = "SELECT ?c ?web ?links WHERE { ?c wdt:P17 wd:%s ; wdt:P414 [] ; wdt:P856 ?web ; wikibase:sitelinks ?links }"
NAMES = 'SELECT ?c ?name WHERE { VALUES ?c { %s } ?c rdfs:label ?name . FILTER(lang(?name) = "en") }'  # apart, or the query takes too long
REPORT = re.compile(r"(annual|integrated)[\W_]*(integrated[\W_]*)?(report|review)|annualreport|memoria|relat[oó]rio[\W_]*anual|20-?F|[\W_]AR[\W_]?20[12]\d", re.I)
PAGES = (re.compile(r"annual|integrated|memoria|relatorio", re.I), re.compile(r"investor|inversor|shareholder|financ|report|/ir\b|^https?://ir\.|//ri\.", re.I))
BUDGET = 150  # seconds for one company


def ask(query):
    """The rows that Wikidata gives. It sometimes cuts a long answer off, so a broken one is asked again."""
    url = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(query)
    for attempt in range(6):
        try:
            return json.loads(pipeline.get(url), strict=False)["results"]["bindings"]
        except (OSError, ValueError) as problem:
            print(f"  Wikidata, attempt {attempt + 1}: {problem}", flush=True)
            time.sleep(30 * (attempt + 1))
    raise SystemExit("Wikidata gave no complete answer")


def companies(count, skip=0):
    known = {path.stem for path in (pipeline.ROOT / "entries").rglob("*.json")}
    continents, seen = defaultdict(list), set()
    rows = []
    for country in ask(COUNTRIES % CONTINENTS):
        iso = country["iso"]["value"]
        if iso != "JP" and iso in pipeline.FOLDERS:
            found = ask(QUERY % country["country"]["value"].rsplit("/", 1)[-1])
            rows += [{key: value["value"] for key, value in row.items()} | {"iso": iso} for row in found]
    ids, names = sorted({"wd:" + row["c"].rsplit("/", 1)[-1] for row in rows}), {}
    for start in range(0, len(ids), 300):
        names |= {one["c"]["value"]: one["name"]["value"] for one in ask(NAMES % " ".join(ids[start:start + 300]))}
    rows = [row | {"name": names[row["c"]]} for row in rows if row["c"] in names]
    for row in sorted(rows, key=lambda row: (-int(row["links"]), row["name"], row["web"])):
        slug = re.sub(r"[^a-z0-9]+", "-", row["name"].lower()).strip("-")
        if slug and slug not in known and row["web"] not in seen and row["iso"] in pipeline.FOLDERS:
            seen |= {row["web"]}
            known.add(slug)
            continents[pipeline.FOLDERS[row["iso"]].split("/")[0]].append({"name": row["name"], "web": row["web"], "country": row["iso"]})
    turns = (one for group in zip_longest(*continents.values()) for one in group if one)
    return turns[skip:skip + count]


@functools.cache
def rules(host):
    return pipeline.allowed(host)


def post(path, body):
    request = urllib.request.Request(API + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as r:
        answer = json.load(r)
    found = answer.get("links") or (answer.get("data") or {}).get("links") or []
    return [one if isinstance(one, str) else one["url"] for one in found]


def allowed(url):
    parts = urllib.parse.urlsplit(url)
    return rules(f"{parts.scheme}://{parts.netloc}/") and pipeline.allowed(url)


def report_year(url):
    """The year of an annual report's link, or None."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
    if not (url.startswith("https://") and path.lower().endswith(".pdf") and REPORT.search(path)):
        return None
    name = path.rsplit("/", 1)[-1]
    years = re.findall(r"(?<!\d)20[12]\d(?!\d)", name) or re.findall(r"(?<!\d)20[12]\d(?!\d)", path)
    return int(years[-1]) if years else None


def pair(years):
    """Two reports one or two years apart, the newest first, or None."""
    return next(([years[a], years[b]] for a in sorted(years, reverse=True) for b in (a - 2, a - 1) if b in years), None)


def find(site):
    """{year: url} of the annual reports that a walk from the home page reaches."""
    end, years, seen = time.monotonic() + BUDGET, {}, set()
    if not rules(urllib.parse.urljoin(site, "/")):
        return years
    queue = {site: 9}
    try:
        queue |= {url: 0 for url in post("/map", {"url": site, "limit": 500})}
    except Exception as problem:
        print(f"  {site}: {problem}")
    home = urllib.parse.urlsplit(site).netloc.removeprefix("www.").split(".", 1)[0]

    def score(url):
        return queue[url] or next((2 - i for i, kind in enumerate(PAGES) if kind.search(url)), 0)

    for _ in range(12):
        for url in list(queue):
            if year := report_year(url):
                years.setdefault(year, url)
        todo = [url for url in queue if url not in seen and score(url) and ".pdf" not in url.lower() and home in urllib.parse.urlsplit(url).netloc]
        if pair(years) and len(years) > 2 or not todo or time.monotonic() > end:
            break
        url = max(todo, key=lambda url: (score(url), -len(url)))
        seen.add(url)
        try:
            if allowed(url):
                for link in post("/scrape", {"url": url, "formats": ["links"]}):
                    queue.setdefault(link, 0)
        except Exception as problem:
            print(f"  {url}: {problem}")
    return years


if __name__ == "__main__":
    if sys.argv[1] == "list":
        found = companies(*map(int, sys.argv[2:4]))
        Path("companies.json").write_text(json.dumps(found), encoding="utf-8")
        print(f"{len(found)} companies")
    else:
        shard, shards = int(sys.argv[2]), int(sys.argv[3])
        mine, leads = json.loads(Path("companies.json").read_text(encoding="utf-8"))[shard::shards], []
        for one in mine:
            try:
                years = find(one["web"])
            except Exception as problem:
                years = {}
                print(f"  {one['name']}: {problem}")
            if found := pair(years):
                reports = [{"title": f"Annual report {report_year(url)}", "url": url} for url in found]
                leads.append({"country": one["country"], "name": one["name"], "reports": reports})
            print(f"{one['name']} ({one['country']}): {len(years)} report years", flush=True)
            Path("leads.json").write_text(json.dumps(leads), encoding="utf-8")
        print(f"{len(leads)} leads from {len(mine)} companies")

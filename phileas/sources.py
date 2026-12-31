"""The sources that list companies. Each gives candidates, the most prominent first.

A source is one function here and one adapter in pipeline.py, which reads a company's year.
candidates(state, year) gets the plan's State and the current year. It may raise pipeline.Reject.
"""

import json
import re
import sys
import time
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

import pipeline

from .plan import Candidate

EACH = 10  # new companies of one country in a European batch
EACH_SLOW = 10 * 60  # seconds for one country, so that a slow one leaves time for the others
SLOW = 30 * 60  # seconds for the European source, well inside the 90 minutes of the workflow's plan job
FILINGS = "https://filings.xbrl.org/api/filings"
VEHICLE = re.compile(r"\b(FUNDS?|TRUST|FINANCE|FUNDING|SICAV|CAPITAL MARKETS|SECURITI[SZ]ATION)\b", re.I)


def patient(url, sleep=time.sleep):
    """The JSON at url. A source can drop connections for minutes at a time."""
    for left in range(3, -1, -1):
        try:
            return json.loads(pipeline.get(url))
        except pipeline.Reject as reason:
            if not left:
                raise
            print(reason, file=sys.stderr, flush=True)
            sleep(60)


def japan(state, year):
    """Listed companies in the EDINET code list, the largest share capital first."""
    return listed_in_japan(pipeline.edinet_rows())


def listed_in_japan(rows):
    found = [r for r in rows if r["上場区分"] == "上場" and r["提出者名（英字）"] and r["決算日"]]
    found.sort(key=lambda r: (-int(r["資本金"] or 0), r["ＥＤＩＮＥＴコード"]))
    return [Candidate("JP", r["提出者名（英字）"], r["ＥＤＩＮＥＴコード"]) for r in found]


def filing_pages(country):
    number, last = 1, 1
    while number <= last:
        page = patient(f"{FILINGS}?filter%5Bcountry%5D={country}&page%5Bsize%5D=100&page%5Bnumber%5D={number}&include=entity")
        last = -(-page["meta"]["count"] // 100)
        number += 1
        yield page


def filers(pages):
    """Companies with three annual reports or more, the most first. The source gives no size."""
    names, ends, places = {}, defaultdict(set), {}
    for page in pages:
        lei = {e["id"]: e["attributes"]["identifier"] for e in page.get("included", [])}
        names |= {e["attributes"]["identifier"]: e["attributes"]["name"] for e in page.get("included", [])}
        for one in page["data"]:
            if one["attributes"]["json_url"]:
                key = lei[one["relationships"]["entity"]["data"]["id"]]
                ends[key].add(one["attributes"]["period_end"])
                places[key] = one["attributes"]["country"]
    keys = sorted((k for k in ends if len(ends[k]) > 2 and names[k]), key=lambda k: (-len(ends[k]), names[k]))
    return [Candidate(places[k], names[k], k) for k in keys if places[k] in pipeline.FOLDERS and not VEHICLE.search(names[k])]


def within(pages, end, clock):
    """pages, but no further page is asked for after end."""
    for page in pages:
        yield page
        if clock() > end:
            raise pipeline.Reject("slow: the source used its time for this run")


def europe(state, year, clock=time.monotonic):
    """Only as many countries as a batch needs, so that the source has little to send."""
    end = clock() + SLOW
    records, found, down = state.records(), [], 0
    for country in sorted((c for c, f in pipeline.FOLDERS.items() if f.startswith("europe/")), key=lambda c: (records[c], c)):
        if len(state.fresh("esef", found)) >= SOURCES["esef"].limit or down == 2 or clock() > end:
            break
        try:
            offered = filers(within(filing_pages(country), min(end, clock() + EACH_SLOW), clock))
        except pipeline.Reject as reason:
            print(f"{country} is left out of this batch: {reason}", file=sys.stderr, flush=True)
            down += 1
            continue
        new = {t.key for t in state.fresh("esef", offered)[:EACH]}
        found += [one for one in offered if one.key in new]
    return found


def latvia(state, year):
    """Companies of the Latvian commercial register, the most employees first."""
    rows = patient(pipeline.latvian_url("reports", {"year": str(year - 1)}, sort="employees desc", limit=5000))["result"]["records"]
    order = list(dict.fromkeys(str(r["legal_entity_registration_number"]) for r in rows if r["employees"]))
    names = {}
    for i in range(0, len(order), 100):
        for r in patient(pipeline.latvian_url("register", {"regcode": order[i:i + 100]}, limit=100))["result"]["records"]:
            if r["type"] in ("AS", "SIA") and not r["terminated"]:
                names[str(r["regcode"])] = r["name_in_quotes"] or r["name"]
    return [Candidate("LV", names[k], k) for k in order if k in names]


@dataclass(frozen=True)
class Source:
    candidates: Callable | None  # None if someone has to find the companies (leads.py)
    limit: int  # AGENTS.md, rule 8: 50 of one country, 100 of a continent
    place: str


SOURCES = {
    "edinet": Source(japan, 50, "Japan"),
    "esef": Source(europe, 100, "Europe"),
    "latvia": Source(latvia, 50, "Latvia"),
    "document": Source(None, 100, "company reports"),
}

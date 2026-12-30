# SPDX-FileCopyrightText: The fiscalclock contributors
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Turn recorded source text into registry entries. AGENTS.md says how to run a batch.

    python pipeline.py select 20 [--country NO]  the next targets, least covered country first
    python pipeline.py quotes URL                the names, rules and dated years that a PDF report prints
    python pipeline.py fetch ID ... [--refresh]  download sources, write pipeline/records/
    python pipeline.py build [--check]           write entries from the records; needs no network
    python pipeline.py status                    every target and why it has no entry
    python pipeline.py recheck ID ...            compare the sources today with the records
    python pipeline.py recheck --slice N         the same for one of 13 parts of the entries
    python pipeline.py sample                    the entries that a person reads for the quarterly sample

A record holds only text copied from a source. The build step alone reads dates and rules out
of that text, so the same records always give the same entries. Quoted PDFs need pdftotext.
"""

import argparse
import calendar
import csv
import functools
import hashlib
import http.client
import io
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import fiscalclock

import validate

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "pipeline"
CACHE = ROOT / ".cache"
AGENT = "fiscalclock-registry-pipeline/0"
DELAY = 3  # seconds between two requests to one host
SLICES = 13  # one a week, so each entry is rechecked once a quarter
SAMPLE = 59  # no error in 59 random entries: 95% confidence that under 5% are wrong (0.95**59 < 0.05)
DAY = timedelta(days=1)
MONTHS = [m.lower() for m in calendar.month_name[1:]]
WEEKDAYS = [d.lower() for d in calendar.day_name]
MONTH = f"({'|'.join(m[:3] + '(?:' + m[3:] + ')?' for m in MONTHS)})"
WEEKDAY = f"({'|'.join(WEEKDAYS)})"


with (DATA / "countries.csv").open(encoding="utf-8", newline="") as f:
    FOLDERS = {row["code"]: f"{row['continent']}/{row['folder']}" for row in csv.DictReader(f)}


class Reject(Exception):
    """A target that gives no entry. The message is the recorded reason."""


# Reading dates and rules out of recorded text.

def month_number(name):
    return [m[:3] for m in MONTHS].index(name[:3].lower()) + 1


def month_end(year, month):
    return calendar.monthrange(year, month)[1]


def is_month_end(day):
    return (day + DAY).day == 1


def numeric_date(text, year_end):
    """DD-MM-YYYY. The year end's day must be above 12, which rules out MM-DD-YYYY."""
    day, month, year = map(int, re.split(r"[-/.]", text))
    if month > 12 or year_end and day <= 12:
        raise Reject(f"ambiguous_date: {text}")
    return date(year, month, day)


def parse_quoted_year(text):
    """Every dated year in a quoted sentence, as (start, end, weeks); start and weeks may be None."""
    day_month = rf"(?:(\d{{1,2}})(?:st|nd|rd|th)? {MONTH}|{MONTH} (\d{{1,2}}))"
    day = rf"{day_month},? (\d{{4}})"
    found = []
    for m in re.finditer(rf"(?:(5[23])[- ]weeks? (?:period )?|years? )(?:and )?(?:ended|ending|to) (?:on )?{day}((?:,? (?:and )?\d{{4}}\b)*)", text, re.I):
        weeks, d1, m1, m2, d2, year, more = m.groups()
        end = date(int(year), month_number(m1 or m2), int(d1 or d2))
        found.append((None, end, weeks and int(weeks)))
        for other in map(int, re.findall(r"\d{4}", more)):  # "years ended December 31, 2024, 2023 and 2022"
            if m[0][:5].lower() != "years" or end.year - other != 1 or (end.month, end.day) == (2, 29):
                break
            end = end.replace(year=other)
            found.append((None, end, None))
    for m in re.finditer(rf"\byear from {day_month}(?:,? (\d{{4}}))? to {day}", text, re.I):
        d1, m1, m2, d2, y1, d3, m3, m4, d4, y2 = m.groups()
        start = date(int(y1 or y2), month_number(m1 or m2), int(d1 or d2))
        end = date(int(y2), month_number(m3 or m4), int(d3 or d4))
        if not twelve_months(start, end):
            raise Reject(f"not_a_year: {text!r}")
        found.append((start, end, None))
    number = r"\d{2}[-/.]\d{2}[-/.]\d{4}"
    for m in re.finditer(rf"\byear .*?\b({number})(?: (?:to |[-–] )?({number}))?", text, re.I):
        end = numeric_date(m[2] or m[1], True)
        start = numeric_date(m[1], False) if m[2] else None
        if start and not twelve_months(start, end):
            raise Reject(f"not_a_year: {text!r}")
        found.append((start, end, None))
    if not found:
        raise Reject(f"no_year_in_quote: {text!r}")
    return found


def parse_rule(text):
    """("week", weekday, month, "last" | "nearest") or ("fixed", month, day | "last")."""
    rules = set()
    for m in re.finditer(rf"\blast {WEEKDAY} (?:in|of) {MONTH}\b", text, re.I):
        rules.add(("week", m[1].lower(), month_number(m[2]), "last"))
    near = rf"\b{WEEKDAY} (?:that is )?(?:nearest|closest)(?: to)? "
    for m in re.finditer(rf"{near}(?:the end of {MONTH}\b|{MONTH} (\d+)|(\d+) {MONTH}\b)", text, re.I):
        month = month_number(m[2] or m[3] or m[6])
        day = m[4] or m[5]
        if day and int(day) != month_end(2001, month):
            raise Reject(f"rule_not_supported: {text!r}")
        rules.add(("week", m[1].lower(), month, "nearest"))
    for m in re.finditer(rf"\byear (?:ends|ending) (?:on )?(?:(\d+) {MONTH}|{MONTH} (\d+))\b(?!,? \d{{4}})", text, re.I):
        rules.add(("fixed", month_number(m[2] or m[3]), int(m[1] or m[4])))
    day = rf"(?:(\d+) {MONTH}|{MONTH} (\d+))"
    for m in re.finditer(rf"\b{day} (?:to|[-–]) {day}\b(?!,? \d{{4}})", text, re.I):
        d1, m1, m2, d2, d3, m3, m4, d4 = m.groups()
        start, end = (month_number(m1 or m2), int(d1 or d2)), (month_number(m3 or m4), int(d3 or d4))
        if first_day(*end) == {"month": start[0], "day": start[1]}:
            rules.add(("fixed", *end))
    if len(rules) != 1:
        raise Reject(f"rule_not_parsed: {len(rules)} rules in {text!r}")
    return rules.pop()


def parse_register_day(text):
    m = re.fullmatch(r"(\d+)月(?:(\d+)日|末日)", text)
    if not m:
        raise Reject(f"rule_not_parsed: {text!r}")
    return "fixed", int(m[1]), int(m[2]) if m[2] else "last"


def parse_xbrl_period(text):
    """An xBRL-JSON period, whose end is the midnight after the last day."""
    start, end = (date.fromisoformat(part[:10]) for part in text.split("/"))
    return [(start, end - DAY, None)]


# Building an entry from a record.

def first_day(month, day):
    """The first day of a year that ends on this month and day, as a definition's start."""
    if day == "last" or day == month_end(2001, month) and month != 2:
        return {"month": month % 12 + 1, "day": 1}
    if day > 27:
        raise Reject(f"end_day_not_supported: {month}-{day}")
    return {"month": month, "day": day + 1}


def observed_start(ends):
    if len({e.month for e in ends}) == 1 and all(map(is_month_end, ends)):
        return first_day(ends[0].month, "last")
    if len({(e.month, e.day) for e in ends}) == 1:
        return first_day(ends[0].month, ends[0].day)
    raise Reject(f"needs_rule: the year ends move ({', '.join(map(str, ends))}), and several rules fit them")


def months(start):
    return {"type": "calendar_months", "month_start_day": start["day"], "quarters": [3, 3, 3, 3]}


def twelve_months(start, end):
    after = end + DAY
    return (after.year, after.month, after.day) == (start.year + 1, start.month, start.day)


def observed_definition(years):
    """The definition blocks that at least three consecutive reported years show."""
    if len(years) < 3:
        raise Reject(f"too_few_years: {len(years)} reported, 3 needed")
    starts = [y[0] for y in years]
    if None in starts:
        ends = [y[1] for y in years]
        if any(b.year - a.year != 1 for a, b in zip(ends, ends[1:])):
            raise Reject("gap: the reported year ends are not one year apart")
        start = observed_start(ends)
        return {"year": {"type": "fixed_date", "start": start}, "subdivision": months(start)}
    if any(b[0] != a[1] + DAY for a, b in zip(years, years[1:])):
        raise Reject("gap: the reported years do not follow one another")
    odd = [i for i, (s, e, *_) in enumerate(years) if not twelve_months(s, e)]
    if not odd or all(360 <= (e - s).days <= 372 for s, e, *_ in years):
        start = observed_start([y[1] for y in years])
        return {"year": {"type": "fixed_date", "start": start}, "subdivision": months(start)}
    i = odd[0]
    if len(odd) > 1 or i in (0, len(years) - 1):
        raise Reject("change_not_covered: the years before and after the change are not both reported")
    before, after = (observed_start([y[1] for y in part]) for part in (years[:i], years[i + 1:]))
    begin, new = years[i][0], years[i][1] + DAY
    if (begin.day, new.day) != (1, 1):
        raise Reject("change_not_covered: the transition is not whole calendar months")
    count = 12 * (new.year - begin.year) + new.month - begin.month
    return {
        "year": {"type": "fixed_date", "start": before},
        "subdivision": months(before),
        "exceptions": {"history": [{
            "from": str(new),
            "transition": {"start": str(begin), "subdivision": {
                "type": "calendar_months", "month_start_day": 1,
                "quarters": [3] * (count // 3) + [count % 3] * (count % 3 > 0),
            }},
            "year": {"type": "fixed_date", "start": after},
            "subdivision": months(after),
        }]},
    }


def ruled_definition(rule):
    if rule[0] == "fixed":
        start = first_day(*rule[1:])
        return {"year": {"type": "fixed_date", "start": start}, "subdivision": months(start)}, "monday"
    _, weekday, month, which = rule
    return {
        "year": {"type": "week_based", "anchor": {"edge": "end", "month": month, "day": "last", "rule": which}},
        "subdivision": {
            "type": "week_pattern", "periods": [4, 4, 5] * 4, "quarters": [3, 3, 3, 3], "extra_week": {"period": 12},
        },
    }, WEEKDAYS[(WEEKDAYS.index(weekday) + 1) % 7]


PARSERS = {  # adapter: (rule reader, year reader)
    "document": (parse_rule, parse_quoted_year),
    "edinet": (parse_register_day, None),
    "esef": (None, parse_xbrl_period),
    "latvia": (None, lambda text: [(*(date.fromisoformat(part[:10]) for part in text.split("/")), None)]),
    "supersociedades": (None, lambda text: [(None, date.fromisoformat(text[:10]), None)]),
}
NO_WEEKS = "No source describes weeks; the format requires the block."
NO_QUARTERS = "No recorded source text gives quarters or periods; the format requires the block."


def read_years(items, read):
    """[(start, end, weeks, item)] by date, without the periods that lie inside a longer one."""
    years = {}
    for item in items:
        for start, end, weeks in read(item["text"]):
            old = years.get((start, end))
            if not old or weeks and not old[2]:
                years[start, end] = (start, end, weeks, item)
    found = [y for y in years.values() if not any(
        o[0] and y[0] and (o[0], o[1]) != (y[0], y[1]) and o[0] <= y[0] and y[1] <= o[1] for o in years.values()
    )]
    full = {y[1] for y in found if y[0]}
    return sorted((y for y in found if y[0] or y[1] not in full), key=lambda y: y[1])


def build_entry(record):
    """The entry for a record. Raises Reject with the reason when there is none."""
    if "error" in record:
        raise Reject(record["error"])
    read_rule, read_year = PARSERS[record["adapter"]]
    dated = read_years(record["years"], read_year)
    for _, end, _, item in dated:
        if str(end) > record["sources"][item["source"]]["retrieved"]:
            raise Reject(f"not_ended: {end}")
    starts_on = "monday"
    if record.get("rule"):
        evidence = "register" if record["adapter"] == "edinet" else "rule_quoted"
        blocks, starts_on = ruled_definition(read_rule(record["rule"]["text"]))
    else:
        evidence = "observed"
        blocks = observed_definition(dated)
    history = blocks.get("exceptions")
    illustrative = {"week": NO_WEEKS, "subdivision": NO_QUARTERS}
    if blocks["year"]["type"] == "week_based":
        illustrative = {"week.numbering": "No recorded source text numbers weeks.", "subdivision": NO_QUARTERS}
    if history:
        illustrative["exceptions.history[0].transition.subdivision"] = NO_QUARTERS
        illustrative["exceptions.history[0].subdivision"] = NO_QUARTERS
    illustrative["naming"] = "No recorded source text names a year; the format requires the block."

    sources = [
        {**source, "quotes": [
            {"text": text, "where": where} for text, where in dict.fromkeys(
                (item["text"], item["where"])
                for item in [record.get("rule"), *record["years"]] if item and item["source"] == i
            )
        ]}
        for i, source in enumerate(record["sources"])
    ]
    reported = [
        {"level": "year", **({"start": str(start)} if start else {}), "end": str(end),
         "source": item["source"], "where": item["where"]}
        for start, end, _, item in reversed(dated)
    ]
    schema = validate.load(ROOT / "schema/entry.schema.json")
    errors = []
    for number in ("end", "start", "majority"):  # the first that never gives two years one number
        entry = {
            "$schema": "../../../schema/entry.schema.json",
            "entry_version": 1,
            "id": record["id"],
            "name": record["name"],
            "evidence": evidence,
            "definition": {
                "spec_version": 1,
                "year": blocks["year"],
                "week": {"starts_on": starts_on, "numbering": "contains_start"},
                "subdivision": blocks["subdivision"],
                "naming": {"default": "fy", "schemes": {"fy": {"year_number": number, "templates": {"year": "FY{yyyy}"}}}},
                **({"exceptions": history} if history else {}),
            },
            "illustrative": illustrative,
            "sources": sources,
            "reported": reported,
            "validity": {"from": str(dated[0][0] or dated[0][1]), "to": None} if evidence == "observed" else None,
            "independently_reviewed_by": None,
        }
        errors = validate.check(entry, record["id"], schema)[0]
        if not errors:
            break
    if errors:
        raise Reject(f"validate: {errors[0]}")
    fiscal = fiscalclock.FiscalCalendar(entry["definition"])
    for _, end, weeks, _ in dated:
        year = fiscal.locate(str(end)).year
        if weeks and (year.end_exclusive - year.start).days != 7 * weeks:
            raise Reject(f"weeks_mismatch: the source gives the year ended {end} {weeks} weeks")
    return entry


# Fetching. Everything below needs the network.

last_request = {}


def get(url):
    """The bytes at url, politely. A refusal is recorded, never worked around."""
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(4):
        time.sleep(max(0, last_request.get(host, 0) + DELAY * (1 + attempt) - time.monotonic()))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=90) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise Reject(f"http_{e.code}: {url}") from None
            problem = f"http_{e.code}"
        except (OSError, http.client.HTTPException) as e:
            problem = f"network: {e}"
        finally:
            last_request[host] = time.monotonic()
    raise Reject(f"{problem}: {url}")


def allowed(url):
    """Whether robots.txt lets this client fetch url. As RFC 9309 says, a 4xx means there are no rules."""
    robots = urllib.robotparser.RobotFileParser()
    try:
        robots.parse(get(urllib.parse.urljoin(url, "/robots.txt")).decode("utf-8", "replace").splitlines())
    except Reject as e:
        return str(e).startswith("http_4")
    return robots.can_fetch(AGENT, url)


def saved(url):
    """(bytes, sha256), also kept in .cache for whoever audits the batch."""
    data = get(url)
    digest = hashlib.sha256(data).hexdigest()
    CACHE.mkdir(exist_ok=True)
    (CACHE / digest).write_bytes(data)
    return data, digest


def squash(text):
    return re.sub(r"\s+", " ", text).strip()


def source(document, url, digest=None):
    found = {"document": document, "url": url, "retrieved": str(datetime.now(timezone.utc).date())}
    return {**found, "sha256": digest} if digest else found


EDINET = "https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist/Edinetcode.zip"


def edinet_rows():
    if "edinet" not in shared:
        shared["edinet"] = saved(EDINET)
    data, _ = shared["edinet"]
    text = zipfile.ZipFile(io.BytesIO(data)).read("EdinetcodeDlInfo.csv").decode("cp932")
    return csv.DictReader(io.StringIO(text.split("\n", 1)[1]))


def fetch_edinet(key, _):
    """The company's row. No hash is recorded, because the list is rebuilt on every download."""
    for row in edinet_rows():
        if row["ＥＤＩＮＥＴコード"] == key:
            return {
                "name": row["提出者名（英字）"] or row["提出者名"],
                "sources": [source("EDINET code list, Financial Services Agency of Japan (PDL 1.0)", EDINET)],
                "rule": {"text": row["決算日"], "where": f"EdinetcodeDlInfo.csv, row {key}, column 決算日", "source": 0},
                "years": [],
            }
    raise Reject(f"not_in_source: {key}")


def fetch_supersociedades(key, _):
    where = f"nit='{key}' and (concepto='Fecha de Corte' or starts_with(concepto,'Raz'))"
    query = {"$select": "fecha_corte,concepto,valor", "$where": where, "$order": "fecha_corte,concepto,valor", "$limit": 500}
    url = "https://www.datos.gov.co/resource/6hqw-m3dm.json?" + urllib.parse.urlencode(query)
    data, digest = saved(url)
    rows = json.loads(data)
    names = [r["valor"] for r in rows if r["concepto"] != "Fecha de Corte"]
    cuts = sorted({r["fecha_corte"] for r in rows if r["concepto"] == "Fecha de Corte"})
    if not names:
        raise Reject(f"not_in_source: {key}")
    return {
        "name": names[-1],
        "sources": [source("Estados Financieros NIIF - Carátula, Superintendencia de Sociedades (CC BY-SA 4.0)", url, digest)],
        "years": [{"text": c, "where": f"NIT {key}, field fecha_corte", "source": 0} for c in cuts],
    }


def annual_periods(facts, period_end):
    """The profit-or-loss periods of an annual report, or [] when the filing is an interim report.

    filings.xbrl.org also lists interim reports and does not say which is which. An annual report
    has a year that ends on period_end, or its periods follow one another (a short or long year).
    """
    texts = sorted({
        f["dimensions"]["period"] for f in facts.values()
        if f["dimensions"].get("concept") == "ifrs-full:ProfitLoss"
        and f["dimensions"].keys() <= {"concept", "entity", "period", "unit"}
    })
    periods = [parse_xbrl_period(t)[0] for t in texts]
    whole = any(str(end) == period_end and (end - start).days > 349 for start, end, _ in periods)
    tiled = len(periods) > 1 and all(b[0] == a[1] + DAY for a, b in zip(periods, periods[1:]))
    return texts if whole or tiled else []


def fetch_esef(key, _):
    site = "https://filings.xbrl.org"
    listing = json.loads(get(f"{site}/api/entities/{key}?include=filings"))
    filings = {}
    for item in sorted(listing.get("included", []), key=lambda f: f["attributes"]["fxo_id"]):
        if item["attributes"]["json_url"]:
            filings.setdefault(item["attributes"]["period_end"], item["attributes"])
    sources, years = [], []
    for end in sorted(filings, reverse=True)[:8]:
        url = urllib.parse.quote(urllib.parse.urljoin(site, filings[end]["json_url"]), safe=":/%")
        data, digest = saved(url)
        texts = annual_periods(json.loads(data)["facts"], end)
        if not texts:
            continue
        years += [{"text": t, "where": "period of the ifrs-full:ProfitLoss facts", "source": len(sources)} for t in texts]
        sources.append(source(f"Annual report in ESEF format, {filings[end]['fxo_id']}", url, digest))
        try:
            observed_definition(read_years(years, parse_xbrl_period))
            break
        except Reject as e:
            if str(e).startswith("needs_rule"):
                break
    return {"name": listing["data"]["attributes"]["name"], "sources": sources, "years": years}


def printed_pages(layout):
    """"pp. 166 and 167, " when one PDF page holds two printed pages, numbered at both edges."""
    lines = [line.strip() for line in layout.splitlines() if line.strip()]
    for line in lines[:1] + lines[-1:]:
        m = re.fullmatch(r"(\d+)\s.*\s(\d+)", line)
        if m and int(m[2]) == int(m[1]) + 1:
            return f"pp. {m[1]} and {m[2]}, "
    return ""


def pdf_pages(path):
    """(place, text) of each page: reading order and layout order, with whitespace collapsed."""
    pages, places = [], []
    for mode in (["-layout"], []):
        try:
            run = subprocess.run(["pdftotext", *mode, "-enc", "UTF-8", str(path), "-"], capture_output=True, check=True)
        except subprocess.CalledProcessError as e:
            raise Reject(f"unreadable_pdf: pdftotext exit {e.returncode}") from None
        for i, text in enumerate(run.stdout.decode("utf-8", "replace").split("\f")):
            pages += [""] * (i + 1 - len(pages))
            pages[i] += squash(text) + "\n"
            if mode:
                places.append(f"{printed_pages(text)}PDF p. {i + 1}")
    return list(zip(places, pages))


def find_quote(pages, quote):
    for place, text in pages:
        if quote.strip() and quote == squash(quote) and quote in text:
            return {"text": quote, "where": place}
    raise Reject(f"quote_not_found: {quote!r}")


@functools.lru_cache(maxsize=8)  # Phileas opens a report to find quotes and again to check them
def open_pdf(url):
    """(pages, sha256) of a report."""
    if not allowed(url):
        raise Reject(f"robots: {url}")
    data, digest = saved(url)
    if not data.startswith(b"%PDF"):
        raise Reject(f"not_a_pdf: {url}")
    return pdf_pages(CACHE / digest), digest


READABLE = {
    "rule": (parse_rule, rf"[^.;:\n]{{0,80}}(?:\blast {WEEKDAY} (?:in|of) {MONTH}|{WEEKDAY} (?:that is )?(?:nearest|closest)|\byear from \w+ \w+ to|\byear (?:ends|ending) (?:on )?(?:\d+ {MONTH}|{MONTH} \d+))[^.;:\n]{{0,60}}"),
    "years": (parse_quoted_year, rf"(?:5[23][- ]weeks? (?:period )?|\byears? )(?:ended|ending) (?:on )?(?:\d{{1,2}}(?:st|nd|rd|th)? {MONTH}|{MONTH} \d{{1,2}}),? \d{{4}}(?:,? (?:and )?\d{{4}}\b)*|\byear from [\w, ]{{5,20}} to [\w, ]{{5,20}}\d{{4}}"),
}


def readable(pages, kind):
    """(what it says, quote, place) of every text in a report that the build step can read."""
    read, pattern = READABLE[kind]
    for place, text in pages:
        for m in re.finditer(pattern, text, re.I):
            # whole words only: the pattern can start or stop inside one
            quote = text[m.start():m.end()]
            if m.start() and re.match(r"\w\w", text[m.start() - 1:m.start() + 1]):
                quote = quote.partition(" ")[2]
            if re.match(r"\w\w", text[m.end() - 1:m.end() + 1]):
                quote = quote.rpartition(" ")[0]
            quote = quote.strip()
            try:
                yield read(quote), quote, place
            except (Reject, ValueError):  # ValueError: a misprint such as 31 June
                continue


def print_quotes(url):
    """What an agent can copy into a proposal."""
    pages, _ = open_pdf(url)
    print(f"{len(pages)} pages; the first two start:")
    for _, text in pages[:2]:
        print(f"     {text[:200]!r}")
    for kind in READABLE:
        seen = {}
        for found, quote, place in readable(pages, kind):
            seen.setdefault(str(found), f"{kind}: {quote!r} ({place})")
        print("\n".join(list(seen.values())[:6]) or f"{kind}: none found")


def fetch_document(_, path):
    """Check an agent's proposal against the document it names."""
    if not path.exists():
        raise Reject("no_proposal")
    proposal = validate.load(path)
    record = {"name": proposal["name"], "sources": [], "years": []}
    for number, item in enumerate(proposal["documents"]):
        pages, digest = open_pdf(item["url"])
        find_quote(pages, proposal["name"])
        if "rule" in item:
            record["rule"] = {**find_quote(pages, item["rule"]), "source": number}
        record["years"] += [{**find_quote(pages, q), "source": number} for q in item["years"]]
        record["sources"].append(source(item["document"], item["url"], digest))
    return record


LATVIA = {"reports": "27fcc5ec-c63b-4bfd-bb08-01f073a52d04", "register": "25e80bf3-f107-4ab4-89ef-251b5b9374e9"}


def latvian_url(table, filters, **rest):
    query = {"resource_id": LATVIA[table], "filters": json.dumps(filters, separators=(",", ":")), **rest}
    return f"https://data.gov.lv/dati/api/3/action/datastore_search?{urllib.parse.urlencode(query)}"


def fetch_latvia(key, _):
    """The dates of a company's annual reports. No hash is recorded, because the answer has more than these rows."""
    register, reports = (
        (url, json.loads(get(url))["result"]["records"]) for url in
        (latvian_url("register", {"regcode": key}), latvian_url("reports", {"legal_entity_registration_number": key}, sort="year desc")))
    if not register[1]:
        raise Reject(f"not_in_source: {key}")
    dates = dict.fromkeys(f"{r['year_started_on']}/{r['year_ended_on']}" for r in reports[1] if r["year_started_on"] and r["year_ended_on"])
    return {
        "name": register[1][0]["name"],
        "sources": [source("Annual report data, Enterprise Register of Latvia (CC0 1.0); the name is from its register of enterprises", reports[0])],
        "years": [{"text": text, "where": "year_started_on and year_ended_on of one report", "source": 0} for text in list(dates)[:5]],
    }


FETCHERS = {
    "document": fetch_document, "edinet": fetch_edinet,
    "esef": fetch_esef, "latvia": fetch_latvia, "supersociedades": fetch_supersociedades,
}
shared = {}


def fetch(target):
    head = {k: target[k] for k in ("id", "country", "adapter", "key")}
    try:
        found = FETCHERS[target["adapter"]](target["key"], record_path(target, "proposals"))
    except Reject as e:
        return {**head, "error": str(e)}
    return {**head, **found}


# Files. Each target owns its files, so two agents never write the same one.

def record_path(target, folder="records"):
    return DATA / folder / target["country"].lower() / f"{target['id']}.json"


def entry_path(target):
    return ROOT / "entries" / FOLDERS[target["country"]] / f"{target['id']}.json"


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def load_targets():
    targets = []
    for path in sorted((DATA / "targets").rglob("*.csv")):
        with path.open(encoding="utf-8", newline="") as f:
            targets += [{**row, "country": path.stem.upper()} for row in csv.DictReader(f)]
    if repeated := [i for i, n in Counter(t["id"] for t in targets).items() if n > 1]:
        sys.exit(f"repeated target ids: {repeated}")
    return targets


def select(targets, done, count):
    """The next targets: always from the country with the fewest records, ties by country code."""
    covered = Counter({t["country"]: 0 for t in targets})
    covered.update(t["country"] for t in targets if t["id"] in done)
    waiting = [t for t in targets if t["id"] not in done]
    chosen = []
    while waiting and len(chosen) < count:
        country = min({t["country"] for t in waiting}, key=lambda c: (covered[c], c))
        target = next(t for t in waiting if t["country"] == country)
        waiting.remove(target)
        covered[country] += 1
        chosen.append(target)
    return chosen


def differences(old, new):
    """What a source says now that the record does not. A document that changed is reported too."""
    if "error" in new:
        return [f"cannot fetch: {new['error']}"]
    texts = lambda r: {i["text"] for i in [r.get("rule"), *r["years"]] if i}
    hashes = lambda r: {s["url"]: s.get("sha256") for s in r["sources"]}
    lines = [f"no longer there: {t}" for t in sorted(texts(old) - texts(new))]
    lines += [f"new: {t}" for t in sorted(texts(new) - texts(old))]
    if old["name"] != new["name"]:
        lines.append(f"name: {old['name']} -> {new['name']}")
    changed = [u for u, h in hashes(old).items() if hashes(new).get(u, h) != h]
    return lines + [f"file changed, recorded text unchanged: {u}" for u in changed if not lines]


def verdict(old, new):
    """What the new source text means for the entry."""
    try:
        entry = build_entry(new)
    except Reject as e:
        return f"NO ENTRY ANY MORE: {e}"
    same = entry["definition"] == build_entry(old)["definition"]
    return "the calendar stays the same" if same else "THE CALENDAR CHANGES"


def slice_of(target_id):
    return int(hashlib.sha256(target_id.encode()).hexdigest(), 16) % SLICES


def sample(entries):
    """The ids that a person reads, from {id: entry text}. Any change to an entry draws again,
    so the ids cannot be known before the entries are final."""
    seed = "".join(entries[i] for i in sorted(entries))
    return sorted(entries, key=lambda i: hashlib.sha256((seed + i).encode()).hexdigest())[:SAMPLE]


def print_sample():
    """A Markdown checklist of the sampled entries, with everything to compare."""
    paths = {t["id"]: entry_path(t) for t in load_targets()}
    generated = {i: path.read_text(encoding="utf-8") for i, path in paths.items() if path.exists()}
    chosen = sample(generated)
    print(f"## Read these {len(chosen)} of {len(generated)} generated entries\n")
    for entry in (json.loads(generated[i]) for i in chosen):
        print(f"### {entry['name']} (`{entry['id']}`, {entry['evidence']})\n")
        for number, found in enumerate(entry["sources"]):
            url = found["url"]
            if url.startswith("https://filings.xbrl.org/"):  # raw data; the company's page has the readable report
                url = f"https://filings.xbrl.org/entity/{url.split('/')[3]}"
            print(f"- [ ] {found['document']}: <{url}>")
            for quote in found["quotes"]:
                print(f"  - {quote['where']}: {quote['text']}")
            for r in entry["reported"]:
                if r["source"] == number:
                    print(f"  - year {r.get('start', '')} to {r['end']}")
        print(f"- [ ] The year is right: `{json.dumps(entry['definition']['year'])}`")
        for change in entry["definition"].get("exceptions", {}).get("history", []):
            print(f"- [ ] From {change['from']} it is: `{json.dumps(change['year'])}`")
        print()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("select")
    sub.add_argument("count", type=int)
    sub.add_argument("--country")
    sub = commands.add_parser("fetch")
    sub.add_argument("ids", nargs="+")
    sub.add_argument("--refresh", action="store_true")
    commands.add_parser("build").add_argument("--check", action="store_true")
    commands.add_parser("status")
    sub = commands.add_parser("recheck")
    sub.add_argument("ids", nargs="*")
    sub.add_argument("--slice", type=int, choices=range(SLICES))
    commands.add_parser("sample")
    commands.add_parser("quotes").add_argument("url")
    args = parser.parse_args()

    if args.command == "quotes":
        try:
            print_quotes(args.url)
        except Reject as e:
            sys.exit(str(e))
        return 0
    targets = load_targets()
    by_id = {t["id"]: t for t in targets}
    if unknown := set(getattr(args, "ids", [])) - by_id.keys():
        sys.exit(f"not in pipeline/targets: {sorted(unknown)}")
    chosen = [by_id[i] for i in getattr(args, "ids", [])]
    done = {t["id"] for t in targets if record_path(t).exists()}

    if args.command == "sample":
        print_sample()
        return 0
    if args.command == "select":
        pool = [t for t in targets if args.country in (None, t["country"])]
        print(" ".join(t["id"] for t in select(pool, done, args.count)))
        return 0
    if args.command == "fetch":
        for target in chosen:
            path = record_path(target)
            if path.exists() and not args.refresh:
                print(f"kept     {target['id']}")
                continue
            record = fetch(target)
            if "error" in record and path.exists() and "error" not in validate.load(path):
                print(f"kept     {target['id']}: the refresh failed: {record['error']}")
                continue
            write(path, dump(record))
            print(f"{'failed  ' if 'error' in record else 'recorded'} {target['id']} {record.get('error', '')}")
        return 0
    if args.command == "recheck":
        changed = 0
        if args.slice is not None:
            chosen = [t for t in targets if slice_of(t["id"]) == args.slice and entry_path(t).exists()]
        elif not chosen:
            parser.error("recheck needs ids or --slice")
        for target in chosen:
            old = validate.load(record_path(target))
            if "error" in old:
                lines = ["the record is a failure; use fetch --refresh"]
            else:
                new = fetch(target)
                lines = differences(old, new)
                if lines and "error" not in new:
                    lines.append(verdict(old, new))
            changed += bool(lines)
            print(f"{'CHANGED' if lines else 'same   '} {target['id']}")
            for line in lines:
                print(f"     {line}")
        return changed > 0

    stale = 0
    for target in targets:
        path = entry_path(target)
        text = None
        if target["id"] not in done:
            outcome = "queued"
        else:
            try:
                text = dump(build_entry(validate.load(record_path(target))))
                outcome = f"entry    {json.loads(text)['evidence']}"
            except Reject as e:
                outcome = f"rejected {e}"
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if args.command == "status":
            print(f"{target['country']} {target['id']:28} {outcome}")
        elif current != text:
            stale += 1
            print(f"{'differs' if args.check else 'removed' if text is None else 'written'} {path.relative_to(ROOT)}")
            if not args.check:
                write(path, text) if text is not None else path.unlink()
    if args.command == "build":
        print(f"{stale} entries {'differ from' if args.check else 'changed to match'} the records")
        return args.check and stale > 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

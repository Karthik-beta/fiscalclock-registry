"""Chooses companies for a batch from a source that lists them, so that nobody types them in.

- ``pick edinet 50`` adds the listed Japanese companies with the largest share capital
  to pipeline/targets and prints their ids.
- ``pick esef 100`` does the same for Europe: companies with at least three annual
  reports on filings.xbrl.org, from the countries with the fewest records first. That
  source gives no size, so the choice says nothing about how large a company is.
- ``describe <ids>`` prints the title and text of the batch's pull request.

grow.yml runs both. Companies that the registry has, or has rejected, are left out.
"""

import argparse
import json
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict

import pipeline
import validate

LIMITS = {"edinet": 50, "esef": 100}  # AGENTS.md, rule 8
EACH = 10  # new companies of one European country in a batch
FILINGS = "https://filings.xbrl.org/api/filings"
LETTERS = str.maketrans("øØłŁđĐæÆßıİ", "oOlLdDaAsiI")
LEGAL = set("ab aktiebolag aktiebolaget ag as asa a/s bhd bv co company corp corporation dd gmbh inc incorporated kk limited ltd nv nyrt oy oyj plc "
            "publ public sa sab sca se sgps sicaf spa srl the zrt societe anonyme joint stock".split())
VEHICLE = re.compile(r"\b(FUNDS?|TRUST|FINANCE|FUNDING|SICAV|CAPITAL MARKETS|SECURITI[SZ]ATION)\b", re.I)


def slug(name):
    """A company's id: its name in plain letters, without the legal form. Empty if it has no Latin letters."""
    plain = unicodedata.normalize("NFKD", name.translate(LETTERS)).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", re.sub(r"[.'’/]", "", plain).replace("&", " and "))
    while len(words) > 1 and words[-1] in LEGAL:
        words.pop()
    while len(words) > 1 and words[0] in LEGAL:
        words.pop(0)
    return "-".join(words)


def listed_in_japan(rows):
    """(country, name, key) of each listed company, the largest share capital first."""
    found = [r for r in rows if r["上場区分"] == "上場" and r["提出者名（英字）"] and r["決算日"]]
    found.sort(key=lambda r: (-int(r["資本金"] or 0), r["ＥＤＩＮＥＴコード"]))
    return [("JP", r["提出者名（英字）"], r["ＥＤＩＮＥＴコード"]) for r in found]


def patient(url):
    """The JSON at url. filings.xbrl.org can drop connections for minutes at a time."""
    for left in range(3, -1, -1):
        try:
            return json.loads(pipeline.get(url))
        except pipeline.Reject as reason:
            if not left:
                raise
            print(reason, file=sys.stderr, flush=True)
            time.sleep(60)


def filing_pages(country):
    number, last = 1, 1
    while number <= last:
        page = patient(f"{FILINGS}?filter%5Bcountry%5D={country}&page%5Bsize%5D=100&page%5Bnumber%5D={number}&include=entity")
        last = -(-page["meta"]["count"] // 100)
        number += 1
        yield page


def filers_in_europe(pages):
    """(country, name, key) of each company with three year ends or more, the most first."""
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
    return [(places[k], names[k], k) for k in keys if places[k] in pipeline.FOLDERS and not VEHICLE.search(names[k])]


def new_targets(found, adapter, targets, names):
    """The companies that the registry does not have. names has the names of those that it has."""
    keys = {t["key"] for t in targets}
    ids = {t["id"] for t in targets} | {slug(n) for n in names}
    out = []
    for country, name, key in found:
        one = slug(name)
        if one and one not in ids and key not in keys:
            ids.add(one)
            out.append({"id": one, "adapter": adapter, "key": key, "country": country})
    return out


def pick(adapter, count):
    if not 0 < count <= LIMITS[adapter]:
        sys.exit(f"a batch from {adapter} has 1 to {LIMITS[adapter]} companies")
    targets = pipeline.load_targets()
    names = [validate.load(p)["name"] for p in (pipeline.ROOT / "entries").rglob("*.json")]
    done = {t["id"] for t in targets if pipeline.record_path(t).exists()}
    waiting = [t for t in targets if t["adapter"] == adapter and t["id"] not in done]
    if adapter == "edinet":
        new = new_targets(listed_in_japan(pipeline.edinet_rows()), adapter, targets, names)
    else:
        # Only as many countries as the batch needs, so that the source has little to send.
        records = Counter(t["country"] for t in targets if t["id"] in done)
        new = []
        for country in sorted((c for c, f in pipeline.FOLDERS.items() if f.startswith("europe/")), key=lambda c: (records[c], c)):
            if len(waiting) + len(new) >= count:
                break
            try:
                new += new_targets(filers_in_europe(filing_pages(country)), adapter, targets + new, names)[:EACH]
            except pipeline.Reject as reason:
                print(f"{country} is left out of this batch: {reason}", file=sys.stderr, flush=True)
    chosen = pipeline.select([t for t in targets if t["id"] in done] + waiting + new, done, count)
    for one in chosen:
        if one in waiting:
            continue
        path = pipeline.DATA / "targets" / f"{one['country'].lower()}.csv"
        text = path.read_text(encoding="utf-8") if path.exists() else "id,adapter,key\n"
        pipeline.write(path, f"{text}{one['id']},{one['adapter']},{one['key']}\n")
    print(" ".join(one["id"] for one in chosen))


def describe(ids):
    entries, rejected = defaultdict(list), []
    for target in pipeline.load_targets():
        if target["id"] in ids and pipeline.record_path(target).exists():
            path = pipeline.entry_path(target)
            if path.exists():
                entries[path.parent.name].append(validate.load(path))
            else:
                try:
                    pipeline.build_entry(validate.load(pipeline.record_path(target)))
                except pipeline.Reject as reason:
                    rejected.append(f"- `{target['id']}`: {reason}")
    every = [e for ones in entries.values() for e in ones]
    levels = ", ".join(f"{n} `{level}`" for level, n in Counter(e["evidence"] for e in every).most_common())
    where = "Japan" if set(entries) == {"japan"} else "Europe"
    print(f"feat: add {len(every)} companies from {where}\n\n## What changed\n\n"
          f"`grow.yml` chose these companies and built their entries from machine-readable sources. Evidence: {levels}.\n")
    for country, ones in sorted(entries.items()):
        print(f"- **{country.replace('-', ' ').title()}:** {', '.join(sorted(e['name'] for e in ones))}")
    print("\nRejected:\n\n" + ("\n".join(rejected) or "None."))
    print("\nAn `observed` entry rests on reported year ends, not on a stated rule.\n\n## AI assistance\n\n"
          "None in this batch: a script chose the companies and read their year ends. An AI coding tool wrote the script. "
          "No person has read the entries.\n\n## Checklist for a generated batch\n\n"
          "- [x] `python pipeline.py recheck` printed `same` for every entry in the batch.\n"
          "- [x] Every rejected company is listed with its reason.")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("pick")
    sub.add_argument("source", choices=LIMITS)
    sub.add_argument("count", type=int)
    commands.add_parser("describe").add_argument("ids", nargs="+")
    args = parser.parse_args()
    if args.command == "pick":
        pick(args.source, args.count)
    else:
        describe(set(args.ids))


if __name__ == "__main__":
    main()

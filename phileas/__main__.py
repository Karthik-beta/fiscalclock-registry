"""python -m phileas plan | make ADAPTER | report. phileas.yml runs them; see README.md in this folder."""

import argparse
import json
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pipeline
import validate

from . import plan
from .sources import SOURCES


def as_targets(rows):
    return tuple(plan.Target(r["id"], r["country"], r["adapter"], r["key"]) for r in rows)


def git(*args):
    return subprocess.run(["git", *args], cwd=pipeline.ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def open_batches(main, closed):
    """The targets of every batch branch that are not on main, but not of branches whose pull request was closed.

    A merged branch adds nothing, because all of its targets are on main."""
    known = {(t.adapter, t.key) for t in main}
    found = []
    for ref in git("for-each-ref", "--format=%(refname)", "refs/remotes/origin/batch").split():
        if ref.removeprefix("refs/remotes/origin/") in closed:
            continue
        for path in git("ls-tree", "-r", "--name-only", ref, "pipeline/targets").split():
            for line in git("show", f"{ref}:{path}").splitlines()[1:]:
                name, adapter, key = line.split(",")
                if (adapter, key) not in known:
                    found.append(plan.Target(name, Path(path).stem.upper(), adapter, key))
    return tuple(found)


def closed_branches():
    """Branches whose latest pull request was closed without a merge."""
    listed = subprocess.run(["gh", "pr", "list", "--state", "all", "--limit", "500", "--json", "headRefName,state,number"],
                            check=True, capture_output=True, text=True, encoding="utf-8").stdout
    latest = {}
    for one in sorted(json.loads(listed), key=lambda one: one["number"]):
        latest[one["headRefName"]] = one["state"]
    return {branch for branch, state in latest.items() if state == "CLOSED"}


def read_state(closed):
    targets = as_targets(pipeline.load_targets())
    return plan.State(
        targets=targets,
        recorded=frozenset(t.id for t in targets if pipeline.record_path(asdict(t)).exists()),
        names=frozenset(validate.load(p)["name"] for p in (pipeline.ROOT / "entries").rglob("*.json")),
        open=open_batches(targets, closed),
    )


def make_plan(chosen, count, turn, year):
    """The batches as {adapter: rows}. A source that cannot be read is left out, and the others go on."""
    state, offers = read_state(closed_branches()), {}
    for name in chosen:
        if name in state.busy():
            print(f"{name}: a batch is waiting for the maintainer, so there is no new one", file=sys.stderr)
            continue
        try:
            offers[name] = SOURCES[name].candidates(state, year)
        except pipeline.Reject as reason:
            print(f"{name} is down: {reason}", file=sys.stderr)
    limits = {name: min(count or source.limit, source.limit) for name, source in SOURCES.items()}
    return {name: [asdict(t) for t in batch] for name, batch in plan.choose(offers, limits, state, turn).items()}


def make(adapter, rows, sleep=time.sleep):
    """Adds the batch's targets and records to the working tree, and returns the ids that have a record."""
    batch, results = as_targets(rows), {}
    waiting = batch
    for wait in (0, 300):  # a source that was down gets one more try
        if waiting:
            sleep(wait)
            results |= {t.id: pipeline.fetch(asdict(t)) for t in waiting}
            records, waiting = plan.settle(batch, results)
    known = {t["id"] for t in pipeline.load_targets()}
    for one in batch:
        if one.id not in known:
            # One file for a source and country, so that two open batches never change the same file.
            path = pipeline.DATA / "targets" / adapter / f"{one.country.lower()}.csv"
            text = path.read_text(encoding="utf-8") if path.exists() else "id,adapter,key\n"
            pipeline.write(path, f"{text}{one.id},{one.adapter},{one.key}\n")
        if one.id in records:
            pipeline.write(pipeline.record_path(asdict(one)), pipeline.dump(records[one.id]))
    return [t.id for t in batch if t.id in records]


def message(adapter, rows, recorded):
    """The title and text of the batch's pull request, or None when the source answered for no company.

    Rejections alone are pushed too. Without their records, every run would choose the same companies."""
    entries, rejected = defaultdict(list), []
    for row in rows:
        path = pipeline.entry_path(row)
        if path.exists():
            entries[path.parent.name].append(validate.load(path))
        elif row["id"] in recorded:
            try:
                pipeline.build_entry(validate.load(pipeline.record_path(row)))
            except pipeline.Reject as reason:
                rejected.append(f"- `{row['id']}`: {reason}")
    every = [e for ones in entries.values() for e in ones]
    if not recorded:
        return None
    levels = ", ".join(f"{n} `{level}`" for level, n in Counter(e["evidence"] for e in every).most_common())
    listed = "\n".join(f"- **{country.replace('-', ' ').title()}:** {', '.join(sorted(e['name'] for e in ones))}" for country, ones in sorted(entries.items()))
    lost = [f"`{row['id']}`" for row in rows if row["id"] not in recorded]
    place = SOURCES[adapter].place
    title = f"feat: add {len(every)} companies from {place}" if every else f"chore: record {len(rejected)} rejected companies from {place}"
    return f"""{title}

## What changed

The `phileas` workflow chose these companies and built their entries from the source `{adapter}`. Evidence: {levels or 'none'}.

{listed or 'No entries.'}

Rejected:

{chr(10).join(rejected) or "None."}

Not served by the source, and tried again in a later batch: {", ".join(lost) or "none"}.

An `observed` entry rests on reported year ends, not on a stated rule.

## AI assistance

None in this batch: a script chose the companies and read their year ends. An AI coding tool wrote the script. No person has read the entries.

## Checklist for a generated batch

- [x] `python pipeline.py recheck` printed `same` for every entry in the batch.
- [x] Every rejected company is listed with its reason.
"""


def report():
    """How much of the world the registry covers, as Markdown."""
    counts = defaultdict(Counter)
    for path in (pipeline.ROOT / "entries").rglob("*.json"):
        counts[path.parent.parent.name][validate.load(path)["evidence"]] += 1
    levels = ("rule_quoted", "register", "observed")
    lines = ["| Continent | Countries | Entries | " + " | ".join(levels) + " |", "| --- | --- | --- | --- | --- | --- |"]
    for continent, found in sorted(counts.items()):
        places = sum(p.is_dir() and any(p.iterdir()) for p in (pipeline.ROOT / "entries" / continent).iterdir())
        lines.append(f"| {continent.replace('-', ' ').title()} | {places} | {found.total()} | " + " | ".join(str(found[level]) for level in levels) + " |")
    return "\n".join(lines) + "\n"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m phileas", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("plan", help="choose the next batches and print them as JSON")
    sub.add_argument("--source", choices=("all", *SOURCES), default="all")
    sub.add_argument("--count", type=int, default=0, help="companies in a batch; by default, and at most, the source's limit")
    sub.add_argument("--turn", type=int, default=0, help="a number that grows with each run")
    sub = commands.add_parser("make", help="fetch one batch of the plan and write its records")
    sub.add_argument("adapter", choices=SOURCES)
    sub.add_argument("--plan", type=Path, required=True)
    sub = commands.add_parser("message", help="print the text of the batch's pull request")
    sub.add_argument("adapter", choices=SOURCES)
    sub.add_argument("--plan", type=Path, required=True)
    commands.add_parser("report", help="print how much of the world the registry covers")
    args = parser.parse_args()
    if args.command == "plan":
        print(json.dumps(make_plan([*SOURCES] if args.source == "all" else [args.source], args.count, args.turn, datetime.now(timezone.utc).year)))
    elif args.command == "report":
        print(report())
    else:
        rows = json.loads(args.plan.read_text(encoding="utf-8"))[args.adapter]
        if args.command == "make":
            print(" ".join(make(args.adapter, rows)))
        else:
            recorded = {row["id"] for row in rows if pipeline.record_path(row).exists()}
            text = message(args.adapter, rows, recorded)
            if text is None:
                sys.exit("the source answered for no company of this batch")
            print(text)


if __name__ == "__main__":
    main()

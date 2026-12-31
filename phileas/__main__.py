"""python -m phileas ask | plan | make ADAPTER | message ADAPTER | report. phileas.yml runs them; see README.md in this folder."""

import argparse
import json
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

import pipeline
import validate

from . import leads, plan
from .sources import SOURCES

DOWN = 5  # companies in a row that a source does not serve
BUDGET = 3 * 3600  # seconds to fetch a batch. phileas.yml stops the job after five hours, and then nothing is saved.


def as_targets(rows):
    return tuple(plan.Target(r["id"], r["country"], r["adapter"], r["key"]) for r in rows)


def git(*args):
    return subprocess.run(["git", *args], cwd=pipeline.ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def open_batches(main, closed):
    """The targets of every batch branch that are not on main, but not of branches whose pull request was closed.

    A merged branch adds nothing, because all of its targets are on main."""
    known = {t.source_key for t in main}
    found = []
    for ref in git("for-each-ref", "--format=%(refname)", "refs/remotes/origin/batch").split():
        if ref.removeprefix("refs/remotes/origin/") in closed:
            continue
        for path in git("ls-tree", "-r", "--name-only", ref, "pipeline/targets").split():
            for line in git("show", f"{ref}:{path}").splitlines()[1:]:
                name, adapter, key = line.split(",")
                one = plan.Target(name, Path(path).stem.upper(), adapter, key)
                if one.source_key not in known:
                    found.append(one)
    return tuple(found)


def closed_branches():
    """Branches whose latest pull request was closed without a merge."""
    # The REST API, because some agents' sessions refuse the GraphQL that "gh pr list" uses.
    listed = subprocess.run(["gh", "api", "--paginate", "repos/{owner}/{repo}/pulls?state=all&per_page=100",
                             "--jq", ".[] | [.number, .head.ref, .state, .merged_at != null]"],
                            check=True, capture_output=True, text=True, encoding="utf-8").stdout
    latest = {}
    for number, branch, state, merged in sorted(json.loads(line) for line in listed.splitlines()):
        latest[branch] = state == "closed" and not merged
    return {branch for branch, closed in latest.items() if closed}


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


def plan_leads(found):
    """The batch for the leads of found, as {"document": rows}, each row with its reports."""
    state = read_state(closed_branches())
    if "document" in state.busy():
        sys.exit("a batch of company reports is waiting for the maintainer; send the leads after it is merged or closed")
    # A company without a record waits for a proposal by hand (AGENTS.md), so it is not tried again here.
    state = replace(state, recorded=state.recorded | {t.id for t in state.targets})
    batch = plan.choose({"document": leads.candidates(found)}, {"document": SOURCES["document"].limit}, state).get("document", [])
    given = {plan.slug(lead["name"]): lead for lead in reversed(found)}
    for lead in found:
        if plan.slug(lead["name"]) not in {t.id for t in batch}:
            print(f"{lead['name']}: left out, the registry has it or it is waiting", file=sys.stderr)
    return {"document": [{**asdict(t), "lead": given[t.id]} for t in batch]} if batch else {}


def add_target(one):
    # One file for a source and country, so that two open batches never change the same file.
    path = pipeline.DATA / "targets" / one.adapter / f"{one.country.lower()}.csv"
    text = path.read_text(encoding="utf-8") if path.exists() else "id,adapter,key\n"
    pipeline.write(path, f"{text}{one.id},{one.adapter},{one.key}\n")


def make_from_leads(rows):
    """Like make, but a lead that gives no entry leaves nothing behind: the link was wrong, not the company."""
    done, known = [], {t["id"] for t in pipeline.load_targets()}
    for row in rows:
        one = as_targets([row])[0]
        proposal = pipeline.record_path(row, "proposals")
        try:
            pipeline.write(proposal, pipeline.dump(leads.propose(row["lead"])))
            record = pipeline.fetch(asdict(one))
            pipeline.build_entry(record)
        except pipeline.Reject as reason:
            proposal.unlink(missing_ok=True)
            print(f"{one.id}: left out, {reason}", file=sys.stderr, flush=True)
            continue
        if one.id not in known:
            add_target(one)
        pipeline.write(pipeline.record_path(asdict(one)), pipeline.dump(record))
        done.append(one.id)
    return done


def fetch_all(targets, deadline):
    """{id: record}. Stops when the source is down or time is short. A company that was not asked waits, like one in an outage."""
    results, failures = {t.id: {"error": "network: not asked"} for t in targets}, 0
    for one in targets:
        if failures == DOWN or time.monotonic() >= deadline:
            print(f"stopped before {one.id}: {'the source is down' if failures == DOWN else 'no time left'}", file=sys.stderr, flush=True)
            break
        results[one.id] = pipeline.fetch(asdict(one))
        failures = failures + 1 if plan.is_outage(results[one.id].get("error", "")) else 0
    return results


def make(adapter, rows, sleep=time.sleep):
    """Adds the batch's targets and records to the working tree, and returns the ids that have a record."""
    batch, results = as_targets(rows), {}
    waiting, deadline = batch, time.monotonic() + BUDGET
    for wait in (0, 300):  # a source that was down gets one more try
        if waiting:
            sleep(wait)
            results |= fetch_all(waiting, deadline)
            records, waiting = plan.settle(batch, results)
    known = {t["id"] for t in pipeline.load_targets()}
    for one in batch:
        if one.id not in known:
            add_target(one)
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
    missing = "Not served by the source, and tried again in a later batch"
    chosen = "a script chose the companies and read their year ends. An AI coding tool wrote the script."
    if adapter == "document":
        missing = "Left out, for the reason in the run's log"
        chosen = "a script read the year ends. An AI coding tool wrote the script, and an AI agent may have found the companies and their reports."
    return f"""{title}

## What changed

The `phileas` workflow built these entries from the source `{adapter}`. Evidence: {levels or 'none'}.

{listed or 'No entries.'}

Rejected:

{chr(10).join(rejected) or "None."}

{missing}: {", ".join(lost) or "none"}.

An `observed` entry rests on reported year ends, not on a stated rule.

## AI assistance

In this batch, {chosen} No person has read the entries.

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
    sub.add_argument("--source", choices=("all", *(name for name, source in SOURCES.items() if source.candidates)), default="all")
    sub.add_argument("--leads", type=Path, help="a file with leads, to plan them in place of the sources")
    sub.add_argument("--count", type=int, default=0, help="companies in a batch; by default, and at most, the source's limit")
    sub.add_argument("--turn", type=int, default=0, help="a number that grows with each run")
    sub = commands.add_parser("make", help="fetch one batch of the plan and write its records")
    sub.add_argument("adapter", choices=SOURCES)
    sub.add_argument("--plan", type=Path, required=True)
    sub = commands.add_parser("message", help="print the text of the batch's pull request")
    sub.add_argument("adapter", choices=SOURCES)
    sub.add_argument("--plan", type=Path, required=True)
    sub = commands.add_parser("ask", help="print what an AI agent should look for next")
    sub.add_argument("--count", type=int, default=20)
    sub.add_argument("--country", type=str.upper, choices=pipeline.FOLDERS, metavar="CODE")
    commands.add_parser("report", help="print how much of the world the registry covers")
    args = parser.parse_args()
    if args.command == "ask":
        print(leads.ask(read_state(closed_branches()), args.count, args.country))
    elif args.command == "plan" and args.leads:
        print(json.dumps(plan_leads(leads.read(args.leads.read_text(encoding="utf-8")))))
    elif args.command == "plan":
        print(json.dumps(make_plan([name for name in SOURCES if SOURCES[name].candidates] if args.source == "all" else [args.source], args.count, args.turn, datetime.now(timezone.utc).year)))
    elif args.command == "report":
        print(report())
    else:
        rows = json.loads(args.plan.read_text(encoding="utf-8"))[args.adapter]
        if args.command == "make":
            print(" ".join(make_from_leads(rows) if args.adapter == "document" else make(args.adapter, rows)))
        else:
            recorded = {row["id"] for row in rows if pipeline.record_path(row).exists()}
            text = message(args.adapter, rows, recorded)
            if text is None:
                sys.exit("the source answered for no company of this batch")
            print(text)


if __name__ == "__main__":
    main()

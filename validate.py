# SPDX-FileCopyrightText: The fiscalclock contributors
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Check every registry entry, or prove with --self-test that bad entries fail.

    python validate.py
    python validate.py --self-test

Needs the fiscalclock version in requirements.txt and no network.
"""

import copy
import json
import re
import sys
from datetime import date
from pathlib import Path

import fiscalclock

ROOT = Path(__file__).resolve().parent
TYPES = {"object": dict, "array": list, "string": str, "integer": int, "null": type(None)}
KEYWORDS = {
    "$schema", "title", "description", "type", "enum", "pattern", "minimum", "minItems",
    "items", "required", "properties", "additionalProperties",
}


def unique_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError(f"an object repeats a key: {keys}")
    return dict(pairs)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def shape(value, schema, at="entry"):
    """Errors of value against the subset of JSON Schema that the entry schema uses."""
    if unknown := schema.keys() - KEYWORDS:
        raise ValueError(f"{at}: validate.py does not support {sorted(unknown)}")
    types = schema.get("type", [])
    types = [types] if isinstance(types, str) else types
    if types and not any(isinstance(value, TYPES[t]) and not isinstance(value, bool) for t in types):
        return [f"{at}: must be {' or '.join(types)}"]
    errors = []
    if "enum" in schema and (isinstance(value, bool) or value not in schema["enum"]):
        errors.append(f"{at}: must be one of {schema['enum']}")
    if isinstance(value, str) and "pattern" in schema:
        if not re.search(schema["pattern"], value):
            errors.append(f"{at}: {value!r} does not match {schema['pattern']}")
        elif schema["pattern"].startswith(r"^\d{4}"):
            try:
                date.fromisoformat(value)
            except ValueError:
                errors.append(f"{at}: {value} is not a date")
    if isinstance(value, int) and value < schema.get("minimum", value):
        errors.append(f"{at}: must be at least {schema['minimum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{at}: needs at least {schema['minItems']} item")
        for i, item in enumerate(value):
            errors += shape(item, schema.get("items", {}), f"{at}[{i}]")
    if isinstance(value, dict):
        errors += [f"{at}: {k} is missing" for k in schema.get("required", []) if k not in value]
        others = schema.get("additionalProperties", {})
        for k, v in value.items():
            sub = schema.get("properties", {}).get(k, others)
            errors += [f"{at}: unknown field {k}"] if sub is False else shape(v, sub, f"{at}.{k}")
    return errors


def has_path(definition, path):
    if not re.fullmatch(r"\w+(\[\d+\])*(\.\w+(\[\d+\])*)*", path):
        return False
    node = definition
    try:
        for key in re.findall(r"\w+", path):
            node = node[int(key)] if isinstance(node, list) else node[key]
    except (KeyError, IndexError, TypeError, ValueError):
        return False
    return True


def outside_infer(d):
    """Why infer does not cover this definition (spec/api-v1.md, infer), or None."""
    year, sub = d["year"], d["subdivision"]
    if d.get("exceptions"):
        return "exceptions.history"
    if sub.get("special_periods"):
        return "special periods"
    if sub.get("stub"):
        return "a stub year"
    if year["type"] == "fixed_date" and sub["type"] == "calendar_months":
        if year["start"]["day"] > 28:
            return "a start day after the 28th"
        return None if sub["quarters"] == [3] * 4 else "quarters other than three months each"
    if year["type"] == "week_based" and sub["type"] == "week_pattern":
        anchor = year["anchor"]
        if (anchor["edge"], anchor["day"]) != ("end", "last") or anchor["rule"] == "first":
            return "an anchor other than the last day of a month at the year's end"
        shapes = [([a, b, c] * 4, [3] * 4) for a, b, c in ((4, 4, 5), (4, 5, 4), (5, 4, 4))]
        shapes += [([4] * 13, [4 if i == j else 3 for i in range(4)]) for j in range(4)]
        if (sub["periods"], sub["quarters"]) not in shapes:
            return "a week pattern outside the ones infer tries"
        # infer writes each quarter's last period, and only the quarter is compared.
        return None
    return f"a {sub['type']} subdivision of a {year['type']} year"


def comparable(definition, undetermined):
    """The definition in canonical form, without the parts that infer left undetermined.

    The same rule as matches() in fiscalclock's crates/core/tests/infer.rs.
    """
    d = json.loads(json.loads(fiscalclock.validate_json(json.dumps(definition)))["canonical"])
    if "subdivision.extra_week.period" in undetermined:
        left = d["subdivision"]["extra_week"]["period"]
        for quarter, size in enumerate(d["subdivision"]["quarters"], 1):
            if left <= size:
                break
            left -= size
        d["subdivision"]["extra_week"] = f"quarter {quarter}"
    for block in ("naming", "subdivision"):
        if block in undetermined:
            del d[block]
    if "week.starts_on" in undetermined:
        del d["week"]["starts_on"]
    return d


def check_infer(definition, reported):
    """(error or None, what happened) for Gate F item 2 of fiscalclock's roadmap."""
    if reason := outside_infer(definition):
        return None, f"infer: not covered ({reason})"
    ends = {level: [r["end"] for r in reported if r["level"] == level] for level in ("year", "quarter")}
    if not ends["year"]:
        return "infer: needs at least one reported year end", ""
    args = {"year_ends": ends["year"], "quarter_ends": ends["quarter"]}
    found = json.loads(fiscalclock.infer_json(json.dumps(args)))["candidates"]
    ranks = [
        i for i, c in enumerate(found, 1)
        if comparable(c["definition"], c["undetermined"]) == comparable(definition, c["undetermined"])
    ]
    if not ranks:
        return f"infer: none of the {len(found)} candidates for the reported dates is this definition", ""
    rules = {json.dumps(c["definition"]["year"], sort_keys=True) for c in found}
    first = comparable(found[0]["definition"], [])["year"] == comparable(definition, [])["year"]
    return None, (
        f"infer: tied for first with {len(found) - 1} others, listed at {ranks[0]}; "
        f"{len(rules)} year rule(s) fit, the first listed is {'this one' if first else 'ANOTHER'}"
    )


def check(entry, stem, schema):
    """(errors, notes) for one entry."""
    if errors := shape(entry, schema):
        return errors, []
    errors = [] if entry["id"] == stem else [f"id: must be the file name, {stem}"]
    definition, reported, validity = entry["definition"], entry["reported"], entry["validity"]

    result = json.loads(fiscalclock.validate_json(json.dumps(definition)))
    if "errors" in result:
        return errors + [f"definition: {e['code']} at {e['path']}: {e['message']}" for e in result["errors"]], []
    errors += [
        f"illustrative: the definition has no {path}"
        for path in entry["illustrative"] if not has_path(definition, path)
    ]
    if definition.get("exceptions") and validity is None:
        errors.append("validity: required, because the definition has a change of calendar")

    years = sum(r["level"] == "year" for r in reported)
    if entry["evidence"] == "observed" and (validity is None or years < 3):
        errors.append("evidence: observed needs validity and at least 3 reported years")
    if entry["evidence"] != "register" and not reported:
        errors.append("reported: needs at least 1 item")

    calendar = fiscalclock.FiscalCalendar(definition)
    for i, r in enumerate(reported):
        at = f"reported[{i}]"
        if r["source"] >= len(entry["sources"]):
            errors.append(f"{at}: there is no source {r['source']}")
        if validity and not validity["from"] <= r.get("start", r["end"]) <= r["end"] <= (validity["to"] or "9999"):
            errors.append(f"{at}: outside validity")
        try:
            period = getattr(calendar.locate(r["end"]), r["level"])
            if str(period.last_day) != r["end"]:
                errors.append(f"{at}: the source reports a {r['level']} end on {r['end']}, the definition gives {period.last_day}")
            if "start" in r and str(period.start) != r["start"]:
                errors.append(f"{at}: the source reports a {r['level']} start on {r['start']}, the definition gives {period.start}")
            if "label" in r:
                labels = [
                    calendar.format(period, name)
                    for name, scheme in definition["naming"]["schemes"].items() if r["level"] in scheme["templates"]
                ]
                if r["label"] not in labels:
                    errors.append(f"{at}: the source prints {r['label']!r}, the definition gives {labels}")
        except fiscalclock.FiscalclockError as e:
            errors.append(f"{at}: {e}")

    error, note = check_infer(definition, reported) if reported else (None, "infer: no reported dates to use")
    reviewer = entry["independently_reviewed_by"]
    notes = [
        f"evidence: {entry['evidence']}", f"{len(reported)} reported periods reproduced", note,
        f"reviewed by {reviewer}" if reviewer else "not independently reviewed",
    ]
    return errors + ([error] if error else []), notes


def self_test(schema):
    """Break a good entry in one way at a time. Each must fail with its own error."""
    good = load(ROOT / "entries/north-america/united-states/costco.json")
    last = copy.deepcopy(good["definition"])
    last["year"]["anchor"]["rule"] = "last"
    quarters = copy.deepcopy(good["definition"])
    quarters["subdivision"]["quarters"] = [4, 3, 3, 3]
    cases = [
        ("a wrong date", ["reported", 0, "end"], "2017-09-02", "reported[0]: the source reports a year end"),
        ("a date that does not exist", ["reported", 0, "end"], "2017-09-31", "is not a date"),
        ("no quotes", ["sources", 0, "quotes"], [], "quotes: needs at least 1 item"),
        ("a blank quote", ["sources", 0, "quotes", 0, "text"], " ", "quotes[0].text: ' ' does not match"),
        ("no sources", ["sources"], [], "sources: needs at least 1 item"),
        ("a definition with another year rule: dates", ["definition"], last, "the definition gives 2018-08-26"),
        ("a definition with another year rule: infer", ["definition"], last, "infer: none of the"),
        ("an invalid definition", ["definition", "week"], {}, "definition: MISSING_FIELD"),
        ("an illustrative path that does not exist", ["illustrative", "week.colour"], "x", "has no week.colour"),
        ("a wrong label", ["reported", 0, "label"], "FY2018", "the source prints 'FY2018'"),
        ("no reported dates", ["reported"], [], "reported: needs at least 1 item"),
        ("observed without validity", ["evidence"], "observed", "observed needs validity"),
        ("an unknown field", ["reviewed"], True, "unknown field reviewed"),
    ]
    failed = 0
    if errors := check(good, "costco", schema)[0]:
        failed += 1
        print("FAIL the unchanged entry must pass:", errors)
    for name, path, value, expected in cases:
        bad = copy.deepcopy(good)
        node = bad
        for key in path[:-1]:
            node = node[key]
        node[path[-1]] = value
        errors = check(bad, "costco", schema)[0]
        ok = any(expected in e for e in errors)
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name} -> {next((e for e in errors if expected in e), errors)}")
    # infer alone: the quarter ends contradict the quarters of the definition.
    first_quarter = [{"level": "quarter", "end": "2017-11-26"}]
    for name, definition, wanted in (("right", good["definition"], False), ("wrong", quarters, True)):
        error = check_infer(definition, good["reported"] + first_quarter)[0]
        ok = bool(error) == wanted
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} infer, {name} quarters for a 12-week first quarter -> {error}")
    return failed


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    schema = load(ROOT / "schema/entry.schema.json")
    print(f"fiscalclock {fiscalclock.__version__}")
    if sys.argv[1:] == ["--self-test"]:
        return self_test(schema) > 0
    if sys.argv[1:]:
        sys.exit(__doc__)
    paths = sorted(p for p in (ROOT / "entries").rglob("*") if p.is_file())
    if len({p.stem for p in paths}) != len(paths):
        sys.exit("two entries have the same id")
    failed = 0
    for path in paths:
        try:
            if path.suffix != ".json":
                raise ValueError("only .json files belong in entries/")
            errors, notes = check(load(path), path.stem, schema)
        except ValueError as e:
            errors, notes = [str(e)], []
        failed += bool(errors)
        print(f"{'FAIL' if errors else 'PASS'} {path.stem}")
        for line in errors or notes:
            print(f"     {line}")
    print(f"{len(paths) - failed} of {len(paths)} entries pass")
    return failed > 0 or not paths


if __name__ == "__main__":
    sys.exit(main())

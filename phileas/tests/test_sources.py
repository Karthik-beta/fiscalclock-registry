"""Tests how each source's answer becomes candidates. No network."""

import contextlib
import io
import json
import unittest
from unittest import mock

import pipeline
from phileas import sources
from phileas.plan import Candidate, State, Target

ENDS = ("2021-12-31", "2022-12-31", "2023-12-31")


def filing(entity, end, country="SE", url="/x.json"):
    return {"attributes": {"period_end": end, "country": country, "json_url": url}, "relationships": {"entity": {"data": {"id": entity}}}}


def entity(number, name):
    return {"id": number, "attributes": {"identifier": f"L{number}", "name": name}}


class Sources(unittest.TestCase):
    def test_every_source_has_an_adapter_that_can_read_and_fetch(self):
        self.assertLessEqual(sources.SOURCES.keys(), pipeline.FETCHERS.keys() & pipeline.PARSERS.keys())

    def test_japan_is_listed_companies_by_capital(self):
        def row(key, capital, listed="上場"):
            return {"ＥＤＩＮＥＴコード": key, "資本金": capital, "上場区分": listed, "提出者名（英字）": key, "決算日": "3月31日"}

        found = sources.listed_in_japan([row("E1", "5"), row("E2", ""), row("E3", "900", "非上場"), row("E4", "70")])
        self.assertEqual([one.key for one in found], ["E4", "E1", "E2"])

    def test_europe_needs_three_year_ends_and_no_vehicle(self):
        page = {"included": [entity("1", "Good AB"), entity("2", "Some Trust PLC"), entity("3", "Short AB"), entity("4", "Unread AB")],
                "data": [filing(i, e) for i in "12" for e in ENDS] + [filing("3", ENDS[0]), filing("3", ENDS[1]), filing("3", ENDS[1])]
                        + [filing("4", e, url=None) for e in ENDS]}
        self.assertEqual(sources.filers([page]), [Candidate("SE", "Good AB", "L1")])

    def test_europe_asks_the_countries_with_the_fewest_records_and_skips_one_that_is_down(self):
        asked = []

        def pages(country):
            asked.append(country)
            if country == "LV":
                raise pipeline.Reject("network: down")
            return [{"included": [{"id": "1", "attributes": {"identifier": country, "name": f"Firm{country} AB"}}],
                     "data": [filing("1", e, country) for e in ENDS]}]

        folders = {"EE": "europe/estonia", "JP": "asia/japan", "LV": "europe/latvia", "SE": "europe/sweden", "UA": "europe/ukraine"}
        state = State(targets=(Target("x", "UA", "document", ""),), recorded=frozenset({"x"}))
        with (mock.patch.object(sources, "filing_pages", pages), mock.patch.object(pipeline, "FOLDERS", folders),
              mock.patch.dict(sources.SOURCES, esef=sources.Source(sources.europe, 2, "Europe")), contextlib.redirect_stderr(io.StringIO())):
            found = sources.europe(state, 2026)
        self.assertEqual((asked, [one.key for one in found]), (["EE", "LV", "SE"], ["EE", "SE"]))

    def test_europe_stops_asking_a_source_that_is_down(self):
        asked = []

        def pages(country):
            asked.append(country)
            raise pipeline.Reject("network: down")

        with mock.patch.object(sources, "filing_pages", pages), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sources.europe(State(), 2026), [])
        self.assertEqual(len(asked), 2)

    def test_europe_keeps_what_it_has_when_the_source_is_too_slow(self):
        now, asked = [0], []

        def pages(country):
            for number in (1, 2):
                asked.append((country, number))
                now[0] += sources.SLOW * 0.4
                yield {"included": [{"id": "1", "attributes": {"identifier": country, "name": f"Firm{country} AB"}}],
                       "data": [filing("1", e, country) for e in ENDS]}

        folders = {c: f"europe/{c}" for c in ("EE", "LV", "SE")}
        with (mock.patch.object(sources, "filing_pages", pages), mock.patch.object(pipeline, "FOLDERS", folders), mock.patch.object(sources, "EACH_SLOW", sources.SLOW),
              contextlib.redirect_stderr(io.StringIO())):
            found = sources.europe(State(), 2026, lambda: now[0])
        self.assertEqual((asked, [one.key for one in found]), ([("EE", 1), ("EE", 2), ("LV", 1)], ["EE"]))

    def test_europe_leaves_one_slow_country_and_asks_the_next(self):
        now = [0]

        def pages(country):
            for _ in (1, 2):
                now[0] += sources.EACH_SLOW * (2 if country == "EE" else 0.1)
                yield {"included": [{"id": "1", "attributes": {"identifier": country, "name": f"Firm{country} AB"}}],
                       "data": [filing("1", e, country) for e in ENDS]}

        folders = {c: f"europe/{c}" for c in ("EE", "LV")}
        with (mock.patch.object(sources, "filing_pages", pages), mock.patch.object(pipeline, "FOLDERS", folders),
              contextlib.redirect_stderr(io.StringIO())):
            found = sources.europe(State(), 2026, lambda: now[0])
        self.assertEqual([one.key for one in found], ["LV"])

    def test_latvia_is_companies_by_employees(self):
        reports = [{"legal_entity_registration_number": n, "employees": e} for n, e in ((3, 90), (1, 50), (1, 50), (2, 40), (4, 30), (5, None))]
        register = [{"regcode": n, "name": f'SIA "N{n}"', "name_in_quotes": f"N{n}", "type": kind, "terminated": gone}
                    for n, kind, gone in ((1, "SIA", None), (2, "AS", None), (3, "PIL", None), (4, "SIA", "2026-01-01"))]
        answers = iter([reports, register])
        with mock.patch.object(sources, "patient", lambda url: {"result": {"records": next(answers)}}):
            self.assertEqual(sources.latvia(State(), 2026), [Candidate("LV", "N1", "1"), Candidate("LV", "N2", "2")])

    def test_a_latvian_record_becomes_an_observed_entry(self):
        rows = [{"year_started_on": f"{y}-07-01T00:00:00", "year_ended_on": f"{y + 1}-06-30T00:00:00"} for y in (2024, 2023, 2023, 2022)]
        answers = {"25e80bf3": [{"name": 'SIA "N1"'}], "27fcc5ec": rows}

        def get(url):
            return json.dumps({"result": {"records": next(a for start, a in answers.items() if f"resource_id={start}" in url)}}).encode()

        with mock.patch.object(pipeline, "get", get):
            entry = pipeline.build_entry(pipeline.fetch({"id": "n1", "country": "LV", "adapter": "latvia", "key": "1"}))
        self.assertEqual((entry["evidence"], entry["definition"]["year"]["start"]), ("observed", {"month": 7, "day": 1}))
        self.assertEqual([y["end"] for y in entry["reported"]], ["2025-06-30", "2024-06-30", "2023-06-30"])

    def test_a_source_that_drops_connections_gets_four_tries(self):
        waits, tries = [], []

        def get(url):
            tries.append(url)
            if len(tries) < 4:
                raise pipeline.Reject("network: dropped")
            return b'{"a": 1}'

        with mock.patch.object(pipeline, "get", get), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sources.patient("u", waits.append), {"a": 1})
            with mock.patch.object(pipeline, "get", side_effect=pipeline.Reject("network: down")), self.assertRaises(pipeline.Reject):
                sources.patient("u", waits.append)
        self.assertEqual(waits, [60] * 6)


if __name__ == "__main__":
    unittest.main()

"""Tests what becomes of a lead. No network."""

import contextlib
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import pipeline
from phileas import __main__ as run
from phileas import leads
from phileas.plan import State, Target

TODAY = date(2026, 12, 30)


def pages(*sentences):
    return [(f"PDF p. {i}", text) for i, text in enumerate(sentences, 1)]


def years(*ends, times=1):
    return pages(*[f"for the year ended {end}" for end in ends for _ in range(times)])


def lead(name="Kakuzi Plc", country="KE", *urls):
    return {"country": country, "name": name, "reports": [{"title": f"Report {u}", "url": f"https://example.com/{u}.pdf"} for u in urls or ("a", "b")]}


class Read(unittest.TestCase):
    def test_a_good_list_is_returned_as_it_is(self):
        good = [lead(), lead("Naspers", "ZA", "c")]
        self.assertEqual(leads.read(json.dumps(good)), good)

    def test_the_limits_themselves_are_allowed(self):
        self.assertEqual(len(leads.read(json.dumps([lead(f"Firm {i}") for i in range(50)]))), 50)
        self.assertEqual(len(leads.read(json.dumps([lead("Firm", "KE", *"abcde")]))[0]["reports"]), 5)

    def test_everything_else_is_refused_with_its_number(self):
        def changed(**fields):
            return {**lead(), **fields}

        for bad in (changed(country="XX"), changed(country=["KE"]), changed(name="ΟΠΑΠ"), changed(name=None), changed(reports=[]), changed(reports="a"),
                    {"country": "KE", "name": "Firm"}, lead("Firm", "KE", *"abcdef"), changed(reports=[{"title": "A", "url": "https://example.com/a", "year": 2023}]),
                    changed(extra=1), changed(year_end="31 December"), [], "x", None, changed(reports=[{"title": "", "url": "https://example.com/a"}]),
                    *(changed(reports=[{"title": "A", "url": url}]) for url in
                      ("http://example.com/a", "file:///etc/passwd", "https://localhost/a", "https://me@example.com/a", "https://[::1", 5))):
            with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, "lead 2"):
                leads.read(json.dumps([lead(), bad]))
        for text in ("", "{}", "[]", "3", "not json"):
            with self.subTest(text=text), self.assertRaises(SystemExit):
                leads.read(text)
        with self.assertRaisesRegex(SystemExit, "KE: 51"):
            leads.read(json.dumps([lead(f"Firm {i}") for i in range(51)]))


class YearQuotes(unittest.TestCase):
    def test_two_reports_together_date_the_newest_years_in_a_row(self):
        found = leads.year_quotes([years("31 March 2026", "31 March 2025"), years("31 March 2025", "31 March 2024", "31 March 2019")], TODAY)
        self.assertEqual(found, [["year ended 31 March 2026", "year ended 31 March 2025"], ["year ended 31 March 2024"]])

    def test_one_sentence_with_three_years_is_enough(self):
        text = "for the years ended December 31, 2025, 2024 and 2023"
        self.assertEqual(leads.year_quotes([pages("for the year ended December 31, 2025", text)], TODAY), [[text[8:]]])

    def test_a_year_that_has_not_ended_is_not_reported(self):
        found = leads.year_quotes([years("31 December 2026", "31 December 2025", "31 December 2024")], TODAY)
        self.assertEqual(found, [["year ended 31 December 2025", "year ended 31 December 2024"]])

    def test_a_forecast_is_not_a_reported_year(self):
        past = [f"year ended 31 December {y}" for y in (2024, 2023, 2022)]
        self.assertEqual(leads.year_quotes([pages("the budget for the year ending 31 December 2025", *past)], TODAY), [past])
        ending = [text.replace("ended", "ending") for text in past]
        self.assertEqual(leads.year_quotes([pages(past[0], *ending[1:])], TODAY), [[past[0], *ending[1:]]], "some reports say ending for a year that is over")
        old, new = pages("year ending 31 December 2023", past[2]), pages(past[0], past[1])
        self.assertEqual(leads.year_quotes([old, new], TODAY), [past[2:], past[:2]], "the plan of an older report is not used either")

    def test_a_subsidiary_with_another_year_is_ignored_but_a_mixture_is_refused(self):
        main = years("31 March 2026", "31 March 2025", "31 March 2024", times=6)
        self.assertEqual(sum(map(len, leads.year_quotes([main + years("31 December 2025", times=2)], TODAY))), 3)
        with self.assertRaisesRegex(pipeline.Reject, "mixed_years"):
            leads.year_quotes([main + years("31 December 2025", times=3)], TODAY)

    def test_a_calendar_of_whole_weeks_is_refused(self):
        with self.assertRaisesRegex(pipeline.Reject, "mixed_years"):
            leads.year_quotes([years("July 26, 2025", "July 27, 2024", "July 29, 2023")], TODAY)

    def test_no_other_day_gets_into_the_years(self):
        for main, other in (("31 March", "31 December"), ("31 December", "31 March"), ("31 January", "28 February")):
            with self.subTest(main=main, other=other):
                own = [f"year ended {main} {y}" for y in (2024, 2023, 2022)]
                found = leads.year_quotes([pages(*own * 10, *[f"year ended {other} {y}" for y in (2025, 2024, 2023)], f"year ending {main} 2025")], TODAY)
                self.assertEqual(found, [own])

    def test_five_years_are_enough_and_a_year_that_ends_today_counts(self):
        found = leads.year_quotes([years(*(f"30 December {y}" for y in range(2026, 2018, -1)))], TODAY)
        self.assertEqual(found, [[f"year ended 30 December {y}" for y in range(2026, 2021, -1)]])

    def test_the_end_of_february_is_one_day(self):
        found = leads.year_quotes([years("28 February 2025", "29 February 2024", "28 February 2023")], TODAY)
        self.assertEqual(len(found[0]), 3)

    def test_no_years(self):
        with self.assertRaisesRegex(pipeline.Reject, "no_years"):
            leads.year_quotes([pages("Our strategy")], TODAY)


class Make(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "pipeline/targets").mkdir(parents=True)
        self.enterContext(mock.patch.object(pipeline, "DATA", self.root / "pipeline"))
        self.enterContext(mock.patch.object(pipeline, "open_pdf", self.open_pdf))
        self.reports = {}

    def open_pdf(self, url):
        found = self.reports.get(url)
        if found is None:
            raise pipeline.Reject(f"http_404: {url}")
        return found, "0" * 64

    def make(self, *found):
        with mock.patch.object(run, "closed_branches", lambda: set()), mock.patch.object(run, "read_state", lambda _: self.state):
            rows = run.plan_leads(list(found)).get("document", [])
        with contextlib.redirect_stderr(io.StringIO()) as said:
            return run.make_from_leads(rows), said.getvalue()

    def files(self):
        return sorted(p.relative_to(self.root / "pipeline").as_posix() for p in (self.root / "pipeline").rglob("*.*"))

    state = State()

    def test_a_good_lead_becomes_an_entry_and_a_wrong_one_leaves_nothing(self):
        text = "Kakuzi Plc for the years ended December 31, 2025, 2024 and 2023"
        self.reports = {"https://example.com/a.pdf": pages(text), "https://example.com/other.pdf": pages(text.replace("Kakuzi", "Sasini"))}
        done, said = self.make(lead("Kakuzi Plc", "KE", "a"), lead("Naspers", "ZA", "other"), lead("Dangote Cement", "NG", "gone"))
        self.assertEqual(done, ["kakuzi"])
        self.assertIn("naspers: left out, quote_not_found", said)
        self.assertIn("dangote-cement: left out, http_404", said)
        self.assertEqual(self.files(), ["proposals/ke/kakuzi.json", "records/ke/kakuzi.json", "targets/document/ke.csv"])
        entry = pipeline.build_entry(json.loads((self.root / "pipeline/records/ke/kakuzi.json").read_text(encoding="utf-8")))
        self.assertEqual((entry["evidence"], entry["definition"]["year"]["start"], len(entry["reported"])), ("observed", {"month": 1, "day": 1}, 3))

    def test_the_name_is_spelled_as_every_report_prints_it(self):
        text = "{} for the years ended December 31, 2025, 2024 and 2023"
        self.reports = {"https://example.com/a.pdf": pages(text.format("KAKUZI PLC"), "Kakuzi PLC"), "https://example.com/b.pdf": pages(text.format("KAKUZI PLC"), "Kakuzi PLC")}
        self.assertEqual(leads.propose(lead("Kakuzi Plc", "KE", "a", "b"))["name"], "Kakuzi PLC")
        self.reports["https://example.com/b.pdf"] = pages(text.format("KAKUZI PLC"))
        self.assertEqual(leads.propose(lead("Kakuzi Plc", "KE", "a", "b"))["name"], "KAKUZI PLC")
        self.assertEqual(leads.propose(lead("Sasini (K.)", "KE", "a"))["name"], "Sasini (K.)", "a name that is not there is left for pipeline.py to reject")

    def test_companies_without_a_key_are_told_apart_by_their_ids(self):
        self.state = State(targets=(Target("kakuzi", "KE", "document", ""),), recorded=frozenset({"kakuzi"}))
        with mock.patch.object(run, "closed_branches", lambda: set()), mock.patch.object(run, "read_state", lambda _: self.state), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            rows = run.plan_leads([lead(), lead("Sasini PLC"), lead("Sasini Plc")])["document"]
        self.assertEqual([r["id"] for r in rows], ["sasini"])
        self.assertIn("Kakuzi Plc: left out", said.getvalue())

    def test_leads_wait_while_a_batch_of_reports_is_open(self):
        self.state = State(open=(Target("sasini", "KE", "document", ""),))
        with self.assertRaisesRegex(SystemExit, "waiting for the maintainer"):
            self.make(lead())

    def test_the_brief_names_what_the_registry_has(self):
        state = State(targets=(Target("kakuzi", "KE", "document", ""),), recorded=frozenset({"kakuzi"}))
        brief = leads.ask(state, 7)
        self.assertIn("Find 7 companies", brief)
        self.assertIn("- KE kenya (has kakuzi)", brief)
        self.assertIn("at most 5 from one country", brief)
        self.assertNotIn("- JP ", brief)
        self.assertNotIn("- FR ", brief)
        self.assertIn("- TZ tanzania\n", brief)
        self.assertEqual(brief.count("kakuzi"), 1)
        full = State(targets=tuple(Target(f"t{i}", "KE", "document", "") for i in range(5)), recorded=frozenset(f"t{i}" for i in range(5)))
        self.assertNotIn("- KE ", leads.ask(full, 7))
        one = leads.ask(full, 7, "KE")
        self.assertIn("at most 50 from one country", one)
        self.assertEqual([line for line in one.splitlines() if line.startswith("- ")], ["- KE kenya (has t0, t1, t2, t3, t4)"])
        self.assertEqual(leads.read(leads.FORM.replace("https://...", "https://example.com/a.pdf"))[0]["country"], "KE")


if __name__ == "__main__":
    unittest.main()

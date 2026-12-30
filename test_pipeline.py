# SPDX-FileCopyrightText: The fiscalclock contributors
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Tests of pipeline.py's logic. No network: python -m unittest test_pipeline"""

import json
import http.client
import subprocess
import unittest
from unittest import mock
from datetime import date

import pipeline as p


def record(adapter, texts, rule=None):
    item = lambda text: {"text": text, "where": "p. 1", "source": 0}
    return {
        "id": "example", "country": "XX", "adapter": adapter, "key": "", "name": "Example",
        "sources": [{"document": "Report", "url": "https://example.com/r.pdf", "retrieved": "2026-12-29", "sha256": "0" * 64}],
        "years": [item(t) for t in texts], **({"rule": item(rule)} if rule else {}),
    }


def spans(*days):
    """xBRL periods between consecutive first days."""
    return [f"{a}T00:00:00/{b}T00:00:00" for a, b in zip(days, days[1:])]


class Reading(unittest.TestCase):
    def test_rules(self):
        for text, rule in {
            "ends on the last Saturday of September.": ("week", "saturday", 9, "last"),
            "a year-end which falls on the last Sunday in June": ("week", "sunday", 6, "last"),
            "ends on the Saturday nearest January 31.": ("week", "saturday", 1, "nearest"),
            "ending on the Sunday nearest the end of August": ("week", "sunday", 8, "nearest"),
            "on the Saturday closest to 28 February": ("week", "saturday", 2, "nearest"),
            "The financial year ends on 31 December.": ("fixed", 12, 31),
            "April 1 to March 31": ("fixed", 3, 31),
        }.items():
            self.assertEqual(p.parse_rule(text), rule, text)

    def test_unclear_rules_are_rejected(self):
        for text in (
            "a 52-week period that ended on 27 April 2025",
            "the last Saturday of September or the last Sunday of June",
            "the Sunday nearest to 15 March",
            "our year ends on 31 December 2024",
            "the half year from April 1 to September 30",
            "April 1 to March 31, 2025",
        ):
            with self.assertRaises(p.Reject, msg=text):
                p.parse_rule(text)

    def test_quoted_years(self):
        text = "the 52 weeks ended 29 June 2025 and the fiscal year ended September 30, 2023, and 53 weeks and ended on June 30, 2024"
        self.assertEqual(p.parse_quoted_year(text), [
            (None, date(2025, 6, 29), 52), (None, date(2023, 9, 30), None), (None, date(2024, 6, 30), 53),
        ])

    def test_several_years_in_one_quote(self):
        ends = lambda text: [str(end) for _, end, _ in p.parse_quoted_year(text)]
        three = ["2024-12-31", "2023-12-31", "2022-12-31"]
        self.assertEqual(ends("for the years ended December 31, 2024, 2023 and 2022"), three)
        self.assertEqual(ends("Years ended 31 December 2024 and 2023"), three[:2])
        self.assertEqual(ends("the year ended 31 December 2024 and 2025 outlook"), three[:1])
        self.assertEqual(ends("years ended December 31, 2024 and 2020 emissions"), three[:1])

    def test_a_year_with_both_days(self):
        whole = [(date(2023, 10, 1), date(2024, 9, 30), None)]
        self.assertEqual(p.parse_quoted_year("fiscal year from October 1, 2023 to September 30, 2024"), whole)
        self.assertEqual(p.parse_quoted_year("the financial year from 1 October 2023 to 30 September 2024"), whole)
        self.assertEqual(p.parse_quoted_year("fiscal year from January 1 to December 31, 2024"), [(date(2024, 1, 1), date(2024, 12, 31), None)])
        for text in ("fiscal year from January 1 to June 30, 2024", "the year from October 1 to September 30, 2024"):
            with self.assertRaises(p.Reject, msg=text):
                p.parse_quoted_year(text)

    def test_numeric_dates(self):
        text = "Financial Year for which reporting is done 01-04-2025 31-03-2026"
        self.assertEqual(p.parse_quoted_year(text), [(date(2025, 4, 1), date(2026, 3, 31), None)])
        self.assertEqual(p.parse_quoted_year("for the year ended 31-03-2026"), [(None, date(2026, 3, 31), None)])
        for text in ("the year ended 05-04-2025", "the year 01-04-2025 to 30-09-2025"):
            with self.assertRaises(p.Reject, msg=text):
                p.parse_quoted_year(text)

    def test_two_printed_pages_on_one_pdf_page(self):
        self.assertEqual(p.printed_pages("Report\n\n 166   Annual Report 2025-26   167\n"), "pp. 166 and 167, ")
        self.assertEqual(p.printed_pages("Report\n 24 / 74\n"), "")

    def test_interim_reports_are_not_annual(self):
        def facts(*periods):
            return {str(i): {"dimensions": {"concept": "ifrs-full:ProfitLoss", "period": t}} for i, t in enumerate(periods)}
        year, half, old_half = "2021-01-01/2022-01-01", "2022-01-01/2022-07-01", "2021-01-01/2021-07-01"
        self.assertEqual(p.annual_periods(facts(year), "2021-12-31"), [year])
        self.assertEqual(p.annual_periods(facts(half, old_half), "2022-06-30"), [])
        self.assertEqual(p.annual_periods(facts(half, old_half, year), "2022-06-30"), [])
        self.assertEqual(p.annual_periods(facts(year, half), "2022-06-30"), [year, half])  # a six-month year


class Fetching(unittest.TestCase):
    def test_a_file_name_with_spaces_or_accents_becomes_a_valid_url(self):
        filing = {"fxo_id": "x", "json_url": "/L/FS Kon\u010dar.json", "period_end": "2022-12-31"}
        listing = json.dumps({"included": [{"attributes": filing}]})
        with mock.patch.object(p, "get", return_value=listing), mock.patch.object(p, "saved", side_effect=p.Reject) as saved:
            self.assertRaises(p.Reject, p.fetch_esef, "L", None)
        saved.assert_called_once_with("https://filings.xbrl.org/L/FS%20Kon%C4%8Dar.json")


class Building(unittest.TestCase):
    def rejected(self, record, reason):
        with self.assertRaises(p.Reject) as caught:
            p.build_entry(record)
        self.assertIn(reason, str(caught.exception))

    def test_observed_month_end(self):
        entry = p.build_entry(record("esef", spans("2022-03-01", "2023-03-01", "2024-03-01", "2025-03-01")))
        self.assertEqual(entry["evidence"], "observed")
        self.assertEqual(entry["definition"]["year"]["start"], {"month": 3, "day": 1})
        self.assertEqual([r["end"] for r in entry["reported"]], ["2025-02-28", "2024-02-29", "2023-02-28"])
        self.assertEqual(entry["validity"], {"from": "2022-03-01", "to": None})

    def test_observed_needs_three_consecutive_years(self):
        self.rejected(record("esef", spans("2023-01-01", "2024-01-01", "2025-01-01")), "too_few_years")
        self.rejected(record("supersociedades", ["2020-12-31", "2021-12-31", "2023-12-31"]), "gap")

    def test_a_year_that_has_not_ended_is_not_evidence(self):
        self.rejected(record("esef", spans("2024-01-01", "2025-01-01", "2026-01-01", "2027-01-01")), "not_ended: 2026-12-31")

    def test_moving_ends_never_become_a_rule(self):
        self.rejected(record("esef", spans("2022-02-27", "2023-02-26", "2024-02-25", "2025-02-23")), "needs_rule")

    def test_change_of_year_end(self):
        entry = p.build_entry(record("esef", spans("2020-09-01", "2021-09-01", "2022-01-01", "2023-01-01")))
        change = entry["definition"]["exceptions"]["history"][0]
        self.assertEqual(entry["definition"]["year"]["start"], {"month": 9, "day": 1})
        self.assertEqual((change["from"], change["transition"]["start"]), ("2022-01-01", "2021-09-01"))
        self.assertEqual(change["transition"]["subdivision"]["quarters"], [3, 1])

    def test_change_without_a_later_year_is_rejected(self):
        self.rejected(record("esef", spans("2019-09-01", "2020-09-01", "2021-09-01", "2022-01-01")), "change_not_covered")

    def test_quoted_week_rule(self):
        rule = "ends on the last Saturday of September"
        entry = p.build_entry(record("document", ["53 weeks ended 30 September 2023", "52 weeks ended 28 September 2024"], rule))
        self.assertEqual(entry["evidence"], "rule_quoted")
        self.assertEqual(entry["definition"]["week"]["starts_on"], "sunday")
        self.rejected(record("document", ["52 weeks ended 30 September 2023"], rule), "weeks_mismatch")
        self.rejected(record("document", ["52 weeks ended 21 September 2024"], rule), "validate: reported[0]")

    def test_register(self):
        entry = p.build_entry(record("edinet", [], "2月末日"))
        self.assertEqual((entry["evidence"], entry["reported"]), ("register", []))
        self.assertEqual(p.build_entry(record("edinet", [], "3月20日"))["definition"]["year"]["start"], {"month": 3, "day": 21})
        self.rejected(record("edinet", [], "2月28日"), "end_day_not_supported")


class Batches(unittest.TestCase):
    def test_least_covered_country_first(self):
        targets = [{"id": i, "country": i[0].upper()} for i in ("a1", "a2", "a3", "b1", "b2", "c1")]
        self.assertEqual([t["id"] for t in p.select(targets, {"a1"}, 4)], ["b1", "c1", "a2", "b2"])

    def test_differences(self):
        old = record("supersociedades", ["2023-12-31"])
        new = record("supersociedades", ["2023-12-31", "2024-12-31"])
        self.assertEqual(p.differences(old, old), [])
        self.assertEqual(p.differences(old, new), ["new: 2024-12-31"])
        self.assertEqual(p.differences(new, old), ["no longer there: 2024-12-31"])
        replaced = {**old, "sources": [{**old["sources"][0], "sha256": "1" * 64}]}
        self.assertEqual(p.differences(old, replaced), ["file changed, recorded text unchanged: https://example.com/r.pdf"])
        self.assertEqual(p.differences(old, {"error": "http_404"}), ["cannot fetch: http_404"])

    def test_sample_depends_on_every_entry(self):
        entries = {f"company-{i}": f"entry {i}" for i in range(200)}
        chosen = p.sample(entries)
        self.assertEqual(len(chosen), 59)
        self.assertEqual(chosen, p.sample(dict(reversed(entries.items()))))
        self.assertNotEqual(chosen, p.sample({**entries, "company-0": "entry 0, changed"}))
        self.assertEqual(sorted(p.sample({"b": "1", "a": "2"})), ["a", "b"])

    def test_every_target_is_in_one_weekly_slice(self):
        ids = [f"company-{i}" for i in range(200)]
        slices = [{i for i in ids if p.slice_of(i) == n} for n in range(p.SLICES)]
        self.assertEqual(set().union(*slices), set(ids))
        self.assertTrue(all(slices))

    def test_verdict_on_a_changed_source(self):
        old = record("supersociedades", ["2021-12-31", "2022-12-31", "2023-12-31"])
        later = record("supersociedades", ["2021-12-31", "2022-12-31", "2023-12-31", "2024-12-31"])
        self.assertEqual(p.verdict(old, later), "the calendar stays the same")
        moved = record("supersociedades", ["2021-06-30", "2022-06-30", "2023-06-30"])
        self.assertEqual(p.verdict(old, moved), "THE CALENDAR CHANGES")
        broken = record("supersociedades", ["2021-12-31", "2022-12-31", "2023-12-31", "2024-06-30"])
        self.assertIn("NO ENTRY ANY MORE: needs_rule", p.verdict(old, broken))


class Broken(unittest.TestCase):
    """A source can break in ways that are not an OSError. Each must be a rejection, or it ends the whole batch."""

    def test_a_download_that_stops_halfway_is_tried_again_and_then_rejected(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.side_effect = [http.client.IncompleteRead(b"a", 9), b"all of it"] + [http.client.IncompleteRead(b"a", 9)] * 4
        with mock.patch("urllib.request.urlopen", return_value=answer), mock.patch("time.sleep"):
            self.assertEqual(p.get("https://example.com/a"), b"all of it")
            with self.assertRaisesRegex(p.Reject, "^network: "):
                p.get("https://example.com/a")

    def test_a_pdf_that_pdftotext_cannot_read_is_rejected(self):
        with mock.patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "pdftotext")), self.assertRaisesRegex(p.Reject, "^unreadable_pdf"):
            p.pdf_pages("x.pdf")


if __name__ == "__main__":
    unittest.main()

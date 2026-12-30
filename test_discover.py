"""Tests the choice of companies in discover.py."""

import contextlib
import io
import unittest
from unittest import mock

import discover
import pipeline


def filing(entity, end, country="SE", url="/x.json"):
    return {"attributes": {"period_end": end, "country": country, "json_url": url}, "relationships": {"entity": {"data": {"id": entity}}}}


class Discover(unittest.TestCase):
    def test_slug(self):
        for name, want in {
            "INPEX CORPORATION": "inpex", "Mitsui & Co., Ltd.": "mitsui-and", "A.P. Møller - Mærsk A/S": "ap-moller-marsk",
            "Aktiebolaget SKF": "skf", "Żabka Group S.A.": "zabka-group", "ΟΠΑΠ": "", "SE": "se",
        }.items():
            self.assertEqual(discover.slug(name), want)

    def test_japan_is_listed_companies_by_capital(self):
        row = lambda key, capital, listed="上場": {"ＥＤＩＮＥＴコード": key, "資本金": capital, "上場区分": listed, "提出者名（英字）": key, "決算日": "3月31日"}
        found = discover.listed_in_japan([row("E1", "5"), row("E2", ""), row("E3", "900", "非上場"), row("E4", "70")])
        self.assertEqual([key for *_, key in found], ["E4", "E1", "E2"])

    def test_europe_needs_three_year_ends_and_no_vehicle(self):
        ends = ["2021-12-31", "2022-12-31", "2023-12-31"]
        entity = lambda i, name: {"id": i, "attributes": {"identifier": f"L{i}", "name": name}}
        page = {"included": [entity("1", "Good AB"), entity("2", "Some Trust PLC"), entity("3", "Short AB"), entity("4", "Unread AB")],
                "data": [filing(i, e) for i in "12" for e in ends] + [filing("3", ends[0]), filing("3", ends[1]), filing("3", ends[1])]
                        + [filing("4", e, url=None) for e in ends]}
        self.assertEqual(discover.filers_in_europe([page]), [("SE", "Good AB", "L1")])

    def test_a_company_that_the_registry_has_is_left_out(self):
        targets = [{"id": "a", "key": "K1"}, {"id": "rejected", "key": "K2"}]
        found = [("SE", "Other name", "K1"), ("SE", "Rejected AB", "K3"), ("SE", "By Name AB", "K4"), ("SE", "New AB", "K5"), ("SE", "New", "K6")]
        self.assertEqual([t["key"] for t in discover.new_targets(found, "esef", targets, ["By Name"])], ["K5"])

    def test_europe_asks_the_countries_with_the_fewest_records_and_skips_one_that_is_down(self):
        asked, written = [], {}

        def pages(country):
            asked.append(country)
            if country == "LV":
                raise pipeline.Reject("network: down")
            return [{"included": [{"id": "1", "attributes": {"identifier": country, "name": f"Firm{country} AB"}}],
                     "data": [filing("1", e, country) for e in ("2021-12-31", "2022-12-31", "2023-12-31")]}]

        with (mock.patch.object(discover, "filing_pages", pages), mock.patch.object(pipeline, "load_targets", lambda: []),
              mock.patch.object(pipeline, "FOLDERS", {"EE": "europe/estonia", "JP": "asia/japan", "LV": "europe/latvia", "SE": "europe/sweden", "UA": "europe/ukraine"}),
              mock.patch.object(pipeline, "write", lambda path, text: written.update({path.name: text})),
              contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO())):
            discover.pick("esef", 2)
        self.assertEqual((asked, out.getvalue()), (["EE", "LV", "SE"], "firmee firmse\n"))
        self.assertTrue(written["se.csv"].endswith("firmse,esef,SE\n"))


if __name__ == "__main__":
    unittest.main()

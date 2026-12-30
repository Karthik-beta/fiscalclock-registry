"""Properties of plan.py, checked on random registries."""

import unittest

from hypothesis import given, settings
from hypothesis import strategies as st

from phileas import plan
from phileas.plan import Candidate, State, Target

ADAPTERS = ("one", "two", "three")
COUNTRIES = ("AA", "BB", "CC")
NAMES = st.sampled_from([f"Firm {i}" for i in range(12)] + ["Firm 1 AB", "FIRM 2 plc", "ΟΠΑΠ", "", "AB"])
candidates = st.lists(st.builds(Candidate, st.sampled_from(COUNTRIES), NAMES, st.integers(0, 15).map(str)), max_size=15)
offers = st.dictionaries(st.sampled_from(ADAPTERS), candidates, max_size=3)


@st.composite
def states(draw):
    """A registry that plan.py could have made: no id or key twice on main and in the open batches together."""
    rows = draw(st.lists(st.builds(Target, st.integers(0, 14).map("firm-{}".format), st.sampled_from(COUNTRIES), st.sampled_from(ADAPTERS),
                                   st.integers(0, 15).map(str)), max_size=12, unique_by=(lambda t: t.id, lambda t: t.source_key)))
    where = draw(st.lists(st.sampled_from(["recorded", "lost", "open"]), min_size=len(rows), max_size=len(rows)))
    return State(targets=tuple(t for t, w in zip(rows, where) if w != "open"), recorded=frozenset(t.id for t, w in zip(rows, where) if w == "recorded"),
                 open=tuple(t for t, w in zip(rows, where) if w == "open"), names=frozenset(draw(st.lists(NAMES, max_size=2))))


class Plan(unittest.TestCase):
    def test_slug(self):
        for name, want in {
            "INPEX CORPORATION": "inpex", "Mitsui & Co., Ltd.": "mitsui-and", "A.P. Møller - Mærsk A/S": "ap-moller-marsk", "Aktiebolaget SKF": "skf",
            "Żabka Group S.A.": "zabka-group", 'SIA "DEPO DIY"': "depo-diy", "ΟΠΑΠ": "", "SE": "se",
        }.items():
            self.assertEqual(plan.slug(name), want)

    def test_a_source_key_falls_back_to_the_id(self):
        self.assertEqual([Target("a", "KE", "document", key).source_key for key in ("", "LEI")], [("document", "a"), ("document", "LEI")])

    @given(st.text())
    def test_a_slug_is_a_valid_id_or_empty_and_does_not_change_again(self, name):
        found = plan.slug(name)
        self.assertRegex(found, r"\A([a-z0-9]+(-[a-z0-9]+)*)?\Z")
        self.assertEqual(plan.slug(found.replace("-", " ")), found)

    @settings(max_examples=500)
    @given(offers, states(), st.integers(1, 6), st.integers(0, 9))
    def test_a_plan_keeps_every_promise(self, offered, state, limit, turn):
        limits = dict.fromkeys(ADAPTERS, limit)
        batches = plan.choose(offered, limits, state, turn)
        chosen = [t for batch in batches.values() for t in batch]
        lost = {t for t in state.targets if t.id not in state.recorded}
        new = [t for t in chosen if t not in lost]
        everything = [*state.targets, *state.open, *new]
        self.assertEqual(len({t.id for t in everything}), len(everything), "an id twice")
        self.assertEqual(len({t.source_key for t in everything}), len(everything), "a key twice")
        self.assertEqual(len(set(chosen)), len(chosen), "a company twice in one plan")
        self.assertFalse({plan.slug(n) for n in state.names} & {t.id for t in new}, "a company that has an entry")
        self.assertFalse(batches.keys() & state.busy(), "a second batch of one source")
        for adapter, batch in batches.items():
            self.assertTrue(0 < len(batch) <= limit)
            self.assertEqual({t.adapter for t in batch}, {adapter})
            self.assertLessEqual({(t.key, t.country) for t in batch if t not in lost}, {(c.key, c.country) for c in offered[adapter]})
        self.assertEqual(plan.choose(offered, limits, state, turn), batches, "the same input gave another plan")

    @given(candidates, states(), st.integers(1, 6))
    def test_a_batch_is_full_if_there_are_enough_companies_and_retries_leave_room(self, offered, state, limit):
        if "one" in state.busy():
            return
        batch = plan.choose({"one": offered}, {"one": limit}, state).get("one", [])
        lost = [t for t in state.targets if t.adapter == "one" and t.id not in state.recorded]
        fresh = state.fresh("one", offered)
        self.assertEqual(len(batch), min(limit, max(min(len(lost), limit // 2), min(len(lost), limit - len(fresh))) + len(fresh)))
        if len(fresh) >= limit:
            self.assertLessEqual(len(set(batch) & set(lost)), limit // 2)

    @given(st.integers(1, 20), st.integers(2, 6), st.integers(1, 12), st.integers(0, 1000))
    def test_every_lost_company_gets_its_try(self, count, limit, gap, start):
        """gap: the runs between two turns of one source, because other sources have runs too."""
        lost = tuple(Target(f"lost-{i}", "AA", "one", f"L{i}") for i in range(count))
        offered = [Candidate("AA", f"New {i}", f"N{i}") for i in range(limit)]
        tried = {t for turn in range(start, start + 300 * gap, gap) for t in plan.choose({"one": offered}, {"one": limit}, State(targets=lost), turn)["one"]}
        self.assertLessEqual(set(lost), tried)

    @given(st.lists(st.sampled_from(COUNTRIES), max_size=20), st.integers(0, 20), st.dictionaries(st.sampled_from(COUNTRIES), st.integers(0, 5)))
    def test_spread_serves_the_country_with_the_fewest_records(self, places, count, records):
        rows = [Target(str(i), place, "one", str(i)) for i, place in enumerate(places)]
        covered = {c: records.get(c, 0) for c in COUNTRIES}
        chosen = plan.spread(rows, count, plan.Counter(records))
        self.assertEqual(len(chosen), min(count, len(rows)))
        for number, one in enumerate(chosen):
            left = {t.country for t in rows if t not in chosen[:number]}
            self.assertEqual((covered[one.country], one.country), min((covered[c], c) for c in left))
            self.assertEqual(one, next(t for t in rows if t.country == one.country and t not in chosen[:number]))
            covered[one.country] += 1

    def test_only_the_network_and_the_server_are_an_outage(self):
        for error, want in {"network: x": True, "http_503: u": True, "http_429: u": True, "http_404: u": False, "http_403: u": False,
                            "robots: u": False, "not_in_source: k": False, "": False, "too_few_years: http_503": False}.items():
            self.assertEqual(plan.is_outage(error), want, error)


if __name__ == "__main__":
    unittest.main()

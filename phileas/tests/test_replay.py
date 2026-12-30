"""Runs traces of model/queue.qnt against plan.py and compares every state.

traces/ has a few. PHILEAS_TRACES names a folder with more, which CI makes anew for each run."""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from phileas import plan
from phileas.plan import Candidate, State, Target

HERE = Path(__file__).parent
OFFERS = {"a": range(1, 6), "b": range(3, 8)}


def value(raw):
    """A value of the ITF format: https://apalache-mc.org/docs/adr/015adr-trace.html"""
    if isinstance(raw, dict):
        if "#bigint" in raw:
            return int(raw["#bigint"])
        if "#set" in raw:
            return [value(one) for one in raw["#set"]]
        if "#map" in raw:
            return {value(k): value(v) for k, v in raw["#map"]}
        return {k.rsplit("::", 1)[-1]: value(v) for k, v in raw.items() if k != "#meta"}
    return raw


def target(number, adapter):
    return Target(f"firm-{number}", "AA", adapter, str(number))


def as_set(raw):
    return {target(one["company"], one["source"]) for one in raw}


class Registry:
    """The effects around plan.py, in memory: what phileas.yml and the maintainer do."""

    def __init__(self):
        self.main, self.recorded = set(), set()
        self.open = {s: (set(), set()) for s in OFFERS}
        self.running = {s: [] for s in OFFERS}

    def plan(self, first):
        """first: the companies that the model tries again. Any order is right, so the code gets the model's."""
        state = State(targets=tuple(sorted(self.main, key=lambda t: t.id)), recorded=frozenset(t.id for t in self.recorded),
                      open=tuple(t for targets, _ in self.open.values() for t in targets))
        offers = {s: [Candidate("AA", f"Firm {n}", str(n)) for n in numbers] for s, numbers in OFFERS.items()}
        with mock.patch.object(plan, "shuffled", lambda lost, _: sorted(lost, key=lambda t: t not in first)):
            self.running = {s: [] for s in OFFERS} | plan.choose(offers, dict.fromkeys(OFFERS, 3), state)

    def finish(self, source, served):
        batch, self.running[source] = self.running[source], []
        records, _ = plan.settle(batch, {t.id: {} if int(t.key) in served else {"error": "network: down"} for t in batch})
        self.open[source] = (set(batch), {t for t in batch if t.id in records}) if records else (set(), set())

    def merge(self, source):
        targets, records = self.open[source]
        self.main |= targets
        self.recorded |= records
        self.close(source)

    def close(self, source):
        self.open[source] = (set(), set())


class Replay(unittest.TestCase):
    def test_the_code_takes_every_step_of_the_model(self):
        folders = [HERE / "traces", *map(Path, filter(None, [os.environ.get("PHILEAS_TRACES")]))]
        for folder in folders:
            paths = sorted(folder.glob("*.itf.json"))
            self.assertTrue(paths, f"no traces in {folder}")
            for path in paths:
                registry, done = Registry(), set()
                for number, raw in enumerate(json.loads(path.read_text(encoding="utf-8"))["states"]):
                    want = value(raw)
                    did, source, served = (want["last"][k] for k in ("did", "source", "served"))
                    if did == "plan":
                        registry.plan(set().union(*map(as_set, want["running"].values())))
                    elif did != "init":
                        getattr(registry, did)(source, *[served][:did == "finish"])
                    done.add(did)
                    with self.subTest(trace=path.name, step=number, did=did):
                        self.assertEqual(registry.main, as_set(want["main"]))
                        self.assertEqual(registry.recorded, as_set(want["recorded"]))
                        self.assertEqual({s: set(b) for s, b in registry.running.items()}, {s: as_set(b) for s, b in want["running"].items()})
                        self.assertEqual(registry.open, {s: (as_set(b["targets"]), as_set(b["records"])) for s, b in want["open"].items()})
                self.assertGreater(len(done), 2, f"{path.name} does almost nothing")


if __name__ == "__main__":
    unittest.main()

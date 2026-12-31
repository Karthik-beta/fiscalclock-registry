"""Tests the command line on a small registry in a temporary folder, with sources that fail in every way."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pipeline
from phileas import __main__ as run
from phileas.plan import Target

GOOD = {"name": "Firm", "sources": [], "years": []}


def row(name, adapter="latvia", country="LV"):
    return {"id": name, "country": country, "adapter": adapter, "key": name.upper()}


class Run(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "pipeline/targets").mkdir(parents=True)
        self.enterContext(mock.patch.object(pipeline, "ROOT", self.root))
        self.enterContext(mock.patch.object(pipeline, "DATA", self.root / "pipeline"))
        self.answers = {}
        self.enterContext(mock.patch.object(pipeline, "fetch", lambda target: self.answers[target["id"]].pop(0)))

    def files(self, pattern):
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob(pattern))

    def make(self, *rows):
        waits = []
        return run.make("latvia", rows, waits.append), waits

    def test_an_outage_gets_a_second_try_and_then_waits_without_a_record(self):
        down = {"error": "network: reset"}
        self.answers = {"good": [GOOD], "slow": [down, GOOD], "dead": [down, {"error": "http_503: u"}], "bad": [{"error": "http_404: u"}]}
        ids, waits = self.make(*map(row, self.answers))
        self.assertEqual((ids, waits), (["good", "slow", "bad"], [0, 300]))
        self.assertEqual(self.files("*.json"), [f"pipeline/records/lv/{i}.json" for i in ("bad", "good", "slow")])
        self.assertEqual({t["id"] for t in pipeline.load_targets()}, set(self.answers))
        self.answers = {"dead": [GOOD]}
        self.assertEqual(self.make(row("dead"))[0], ["dead"])
        self.assertEqual(len(pipeline.load_targets()), 4, "a retried company is listed once")

    def test_a_source_that_goes_down_is_left_alone_and_what_it_served_is_kept(self):
        asked = []

        def fetch(target):
            asked.append(target["id"])
            return GOOD if target["id"] in ("c0", "c1") else {"error": "network: reset"}

        with mock.patch.object(pipeline, "fetch", fetch):
            ids, _ = self.make(*[row(f"c{i}") for i in range(30)])
        self.assertEqual(ids, ["c0", "c1"])
        self.assertEqual(asked, [f"c{i}" for i in (0, 1, 2, 3, 4, 5, 6, 2, 3, 4, 5, 6)], "five failures in a row end each try")
        self.assertEqual(len(pipeline.load_targets()), 30)

    def test_a_slow_source_is_stopped_in_time_to_save_the_batch(self):
        now = [0]

        def fetch(target):
            now[0] += 3600
            return GOOD

        with mock.patch.object(pipeline, "fetch", fetch), mock.patch.object(run.time, "monotonic", lambda: now[0]):
            self.assertEqual(self.make(*[row(f"c{i}") for i in range(9)])[0], ["c0", "c1", "c2"])

    def test_a_run_that_was_killed_can_run_again(self):
        rows = [row("one"), row("two")]
        real, written = pipeline.write, []
        for stop in range(1, 5):  # before the first write, and after each of the first three
            for path in self.root.rglob("*.*"):
                path.unlink()
            written.clear()

            def write(path, text):
                written.append(path)
                if len(written) == stop:
                    raise KeyboardInterrupt
                real(path, text)

            self.answers = {"one": [GOOD, GOOD], "two": [GOOD, GOOD]}
            with mock.patch.object(pipeline, "write", write), self.assertRaises(KeyboardInterrupt):
                self.make(*rows)
            self.assertEqual(self.make(*rows)[0], ["one", "two"])
            self.assertEqual([t["id"] for t in pipeline.load_targets()], ["one", "two"])
            self.assertEqual(len(self.files("*.json")), 2)

    def test_a_batch_of_rejections_is_pushed_and_one_without_answers_is_not(self):
        rows = [row("bad")]
        self.assertIsNone(run.message("latvia", rows, set()))
        self.answers = {"bad": [{"error": "http_404: u"}]}
        self.make(*rows)
        text = run.message("latvia", rows, {"bad"})
        self.assertIsNotNone(text, "the same companies would be chosen again in every run")
        self.assertIn("- `bad`: http_404: u", text)

    def test_two_sources_never_write_the_same_file(self):
        self.answers = {"one": [GOOD], "two": [GOOD]}
        run.make("latvia", [row("one")], lambda _: None)
        before = set(self.files("*.*"))
        run.make("esef", [row("two", "esef")], lambda _: None)
        self.assertEqual(set(self.files("*.*")) - before, {"pipeline/targets/esef/lv.csv", "pipeline/records/lv/two.json"})

    def test_open_batches_are_the_branches_with_targets_that_main_lacks(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", *args], cwd=self.root, check=True, capture_output=True)

        def commit(branch, *names):
            git("switch", "-q", "-C", branch, *(["main"] if branch != "main" else []))
            pipeline.write(self.root / "pipeline/targets/latvia/lv.csv", "id,adapter,key\n" + "".join(f"{n},latvia,{n.upper()}\n" for n in names))
            git("add", ".")
            git("commit", "-qm", branch)
            git("update-ref", f"refs/remotes/origin/{branch}", branch)

        git("init", "-q", "-b", "main")
        commit("main", "merged")
        commit("batch/merged", "merged", "merged2")
        commit("batch/closed", "merged", "closed")
        commit("batch/waits", "merged", "waits")
        main = [Target("merged", "LV", "latvia", "MERGED"), Target("merged2", "LV", "latvia", "MERGED2")]
        self.assertEqual(run.open_batches(main, {"batch/closed"}), (Target("waits", "LV", "latvia", "WAITS"),))

    def test_the_latest_pull_request_of_a_branch_says_whether_it_was_closed(self):
        rows = [[3, "batch/again", "open", False], [1, "batch/again", "closed", False],
                [2, "batch/closed", "closed", False], [4, "batch/merged", "closed", True]]
        said = subprocess.CompletedProcess([], 0, stdout="".join(f"{json.dumps(r)}\n" for r in rows))
        with mock.patch.object(run.subprocess, "run", lambda *a, **k: said):
            self.assertEqual(run.closed_branches(), {"batch/closed"})

    def test_one_source_that_is_down_does_not_stop_the_others(self):
        def down(state, year):
            raise pipeline.Reject("network: down")

        sources = {"edinet": run.SOURCES["edinet"].__class__(down, 5, "Japan"),
                   "latvia": run.SOURCES["latvia"].__class__(lambda state, year: [run.plan.Candidate("LV", "Firm 1", "1")], 5, "Latvia")}
        with (mock.patch.object(run, "SOURCES", sources), mock.patch.object(run, "closed_branches", lambda: set()),
              mock.patch.object(run, "open_batches", lambda *_: ()), contextlib.redirect_stderr(io.StringIO()) as said):
            found = run.make_plan(["edinet", "latvia"], 0, 0, 2026)
        self.assertEqual([r["id"] for r in found["latvia"]], ["firm-1"])
        self.assertNotIn("edinet", found)
        self.assertIn("edinet is down", said.getvalue())


if __name__ == "__main__":
    unittest.main()

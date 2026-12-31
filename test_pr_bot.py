"""Tests pr_bot.py with a made-up GitHub."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_bot


def merged(number, login, kind="User"):
    return {"number": number, "merge_commit_sha": f"m{number}", "merged_at": "x", "user": {"login": login, "type": kind}}


SIGNED = "## What I checked myself\r\n\r\nI read the page twice.\r\n\r\n## AI assistance\r\n\r\nNone"


class Bot(unittest.TestCase):
    def setUp(self):
        mine = merged(9, "ada")
        self.posted = []
        self.state = {"commits/m9/pulls": [mine], "pulls": [mine, merged(8, "bob")], "stargazers": [{"login": "bob"}],
                      "issues/9/comments": []}

        def gh(*args):
            if any(arg.startswith("body=") for arg in args):
                return self.posted.append(args)
            path = next(arg for arg in args if arg.startswith("repos/")).removeprefix(f"repos/{pr_bot.REPO}/").split("?")[0]
            answer = self.state[path]
            return answer if isinstance(answer, str) else json.dumps([answer] if "--slurp" in args else answer)

        self.enterContext(mock.patch.object(pr_bot, "gh", gh))
        self.enterContext(mock.patch("builtins.print"))

    def thanked(self):
        self.posted.clear()
        pr_bot.thanks("m9", False)
        return self.posted[0][-1] if self.posted else None

    def test_every_star_line_is_different_and_has_the_link(self):
        self.assertEqual(len(set(pr_bot.STAR_LINES)), len(pr_bot.STAR_LINES))
        self.assertTrue(all(line.count("{star}") == 1 for line in pr_bot.STAR_LINES))

    def test_star_is_mentioned_only_to_somebody_who_has_not_starred(self):
        self.assertIn("star](", self.thanked())
        self.state["stargazers"].append({"login": "ada"})
        self.assertNotIn("star", self.thanked())

    def test_only_a_contributors_first_merge_is_thanked_and_once(self):
        self.state["pulls"].append(merged(7, "ada"))
        self.assertIsNone(self.thanked())
        self.state["pulls"].append(merged(6, "ada"))
        self.assertIn("**Auditor**", self.thanked())
        self.assertNotIn("star", self.thanked())
        del self.state["pulls"][-2:]
        comment = {"user": {"login": "ada"}, "body": pr_bot.MARKER.format("thanks")}
        self.state["issues/9/comments"] = [comment]
        self.assertTrue(self.thanked())  # anybody can write the marker
        comment["user"]["login"] = pr_bot.AUTHOR
        self.assertIsNone(self.thanked())
        self.state["issues/9/comments"] = []
        for login, kind in ((pr_bot.REPO.split("/")[0], "User"), ("dependabot[bot]", "Bot")):
            self.state["commits/m9/pulls"] = [merged(9, login, kind)]
            self.assertIsNone(self.thanked(), login)

    def test_checks_writes_one_comment_and_then_updates_it(self):
        self.state |= {
            "pulls/9": {"state": "open", "draft": False, "body": SIGNED, "head": {"sha": "new"}},
            "actions/runs": {"workflow_runs": [{"id": 1, "name": "validate", "conclusion": "failure"}]},
            "actions/runs/1/jobs": {"jobs": [{"id": 2, "name": "validate", "conclusion": "failure",
                                              "steps": [{"name": "Every entry @passes`", "conclusion": "failure"}]}]},
            "actions/jobs/2/logs": "2026-01-01T00:00:01.0Z PASS a\n2026-01-01T00:00:01.0Z FAIL b\n"
                                   "2026-01-01T00:00:01.0Z      no ``` source\n2026-01-01T00:00:01.0Z PASS c\n",
        }
        pr_bot.checks(9, False)
        body = self.posted[0][-1]
        self.assertIn("````text\nFAIL b\n     no ``` source\n````\n", body)
        self.assertNotIn("@", body)
        self.state["issues/9/comments"] = [{"id": 5, "user": {"login": pr_bot.AUTHOR}, "body": body.removeprefix("body=")}]
        self.state["actions/runs"]["workflow_runs"].append({"id": 3, "name": "validate", "conclusion": "success"})
        self.state["actions/runs/3/jobs"] = {"jobs": []}
        pr_bot.checks(9, False)
        self.assertIn("PATCH", self.posted[1])
        self.assertIn("Every check passed", self.posted[1][-1])

    def test_the_author_has_to_sign_and_little_is_enough(self):
        template = (Path(pr_bot.__file__).parent / ".github/PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
        for body, left in ((template, 3), (f"{pr_bot.SEAL}\n## What I checked myself\nN/A\n## AI assistance\n<!-- None -->", 3),
                           ("", 2), (SIGNED, 0), (f"> {pr_bot.SEAL} Delete\n{SIGNED}", 1)):
            with self.subTest(body=body):
                self.assertEqual(len(pr_bot.unchecked(body)), left)

    def test_a_missing_signature_is_explained_before_validate_has_run_and_not_on_a_draft(self):
        self.state |= {"pulls/9": {"state": "open", "draft": False, "body": None, "head": {"sha": "new"}}, "actions/runs": {"workflow_runs": []}}
        pr_bot.checks(9, False)
        self.assertIn("signature is missing", self.posted[0][-1])
        self.assertIn("no result yet", self.posted[0][-1])
        self.posted.clear()
        self.state["pulls/9"]["draft"] = True
        pr_bot.checks(9, False)
        self.assertEqual(self.posted, [])

    def test_the_self_check_fails_until_the_author_signs(self):
        with tempfile.TemporaryDirectory() as folder:
            event = Path(folder, "event.json")
            for body, failed in ((None, True), (SIGNED, False)):
                event.write_text(json.dumps({"pull_request": {"body": body}}), encoding="utf-8")
                with mock.patch.dict("os.environ", GITHUB_EVENT_PATH=str(event), GITHUB_STEP_SUMMARY=str(Path(folder, "summary"))):
                    self.assertEqual(pr_bot.self_check(), failed)

    def test_a_pull_request_that_never_failed_gets_no_comment(self):
        self.assertIsNone(pr_bot.checks_text("a" * 40, [], [], False))

    def test_a_run_that_a_newer_push_replaced_has_no_pull_request(self):
        self.state["pulls"] = [{"number": 9, "head": {"sha": "new"}}]
        run = {"head_repository": {"owner": {"login": "ada"}}, "head_branch": "a&b", "head_sha": "new"}
        self.assertEqual(pr_bot.pull_of(run), 9)
        self.assertIsNone(pr_bot.pull_of({**run, "head_sha": "old"}))


if __name__ == "__main__":
    unittest.main()

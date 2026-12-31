"""Tests pr_bot.py with a made-up GitHub."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_bot
import star


def merged(number, login, kind="User"):
    return {"number": number, "merge_commit_sha": f"m{number}", "merged_at": "x", "user": {"login": login, "type": kind}}


SIGNED = "## What I checked myself\r\n\r\nI read the page twice.\r\n\r\n## AI assistance\r\n\r\nNone"


SIZE = {"changed_files": 2, "additions": 30, "commits": 1}


class Bot(unittest.TestCase):
    def setUp(self):
        mine = merged(9, "ada")
        self.posted = []
        self.state = {"commits/m9/pulls": [mine], "pulls": [mine, merged(8, "bob")], "stargazers": [{"login": "bob"}],
                      "issues/9/comments": [],
                      "pulls/9": {**mine, "state": "open", "draft": False, "body": SIGNED, "head": {"sha": "new"}, **SIZE}}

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

    def test_every_star_line_is_different_has_the_link_and_fits_any_number_of_stars(self):
        everything = [line for lines in star.LINES.values() for line in lines]
        self.assertEqual(len(set(everything)), len(everything))
        self.assertTrue(all(line.count("{star}") == 1 for line in (*everything, *star.GROWTH)))
        for moment in star.LINES:
            facts = {"number": 9, "files": 2, "added": 30, "commits": 1} | ({"count": 3} if moment == "promoted" else {})
            asks = {star.ask(moment, pr_bot.REPO, stars, seed, **facts) for stars in (0, 2, 112) for seed in range(300)}
            self.assertGreater(len(asks), 60)
            self.assertFalse([one for one in asks if "{" in one or "None" in one])
        self.assertEqual([star.ordinal(n) for n in (1, 2, 3, 4, 11, 21, 112)], ["1st", "2nd", "3rd", "4th", "11th", "21st", "112th"])

    def test_star_is_mentioned_only_to_somebody_who_has_not_starred(self):
        self.assertIn("star](", self.thanked())
        self.state["stargazers"].append({"login": "ada"})
        self.assertNotIn(star.OPEN, self.thanked())

    def checked(self, conclusion):
        """The comment after another run of validate, which stays on the pull request."""
        self.state |= {"actions/runs": {"workflow_runs": [{"id": 1, "name": "validate", "conclusion": conclusion}]},
                       "actions/runs/1/jobs": {"jobs": [{"id": 2, "name": "validate", "conclusion": conclusion, "steps": []}]},
                       "actions/jobs/2/logs": "FAIL b"}
        self.posted.clear()
        pr_bot.checks(9, False)
        if not self.posted:
            return None
        body = self.posted[0][-1].removeprefix("body=")
        self.state["issues/9/comments"] = [{"id": 5, "user": {"login": pr_bot.AUTHOR}, "body": body}]
        return body

    def test_the_ask_comes_when_the_checks_pass_and_becomes_a_receipt(self):
        with mock.patch.object(star, "ask", side_effect=lambda moment, *_, **__: f"{star.OPEN}{moment}{star.CLOSE}\n"):
            self.assertIn(">clean<", self.checked("success"))
            self.assertIn(">passed<", self.checked("success"))
            self.assertNotIn(star.OPEN, self.checked("failure"))
            self.assertIn(">fixed<", self.checked("success"))
            self.state["stargazers"].append({"login": "ada"})
            self.assertIn(star.receipt(star.OPEN + star.CLOSE, 9), self.checked("success"))
            self.state["issues/9/comments"] = []
            self.assertIsNone(self.checked("success"))

    def test_no_ask_after_three_pull_requests_or_for_a_bot(self):
        self.state["pulls"] += [merged(number, "ada") for number in (5, 6, 7)]
        self.assertIsNone(self.checked("success"))
        self.state["pulls"] = []
        self.state["pulls/9"]["user"] = {"login": "x[bot]", "type": "Bot"}
        self.assertIsNone(self.checked("success"))

    def test_a_star_turns_only_the_bots_asks_into_receipts(self):
        asked = f"before {star.ask('solved', pr_bot.REPO, 2, 9, number=9)} after"
        self.state["issues"] = [{"number": 9}]
        self.state["issues/9/comments"] = [{"id": number, "user": {"login": login}, "body": body} for number, login, body in
                                           ((1, "ada", asked), (2, pr_bot.AUTHOR, asked), (3, pr_bot.AUTHOR, "no ask"))]
        pr_bot.starred("ada", False)
        [(*_, path, _, body)] = self.posted
        self.assertTrue(path.endswith("/2"))
        self.assertNotIn("star](", body)
        self.assertTrue(body.startswith("body=before ") and body.endswith(" after"))

    def test_only_the_first_completed_issue_is_thanked(self):
        def closed(author="ada", reason="completed", others=()):
            issue = {"number": 4, "state_reason": reason, "user": {"login": author, "type": "User"}}
            self.state |= {"issues/4": issue, "issues": [issue, *others], "issues/4/comments": []}
            self.posted.clear()
            pr_bot.solved(4, False)
            return self.posted[0][-1] if self.posted else None

        self.assertIsNone(closed())  # their merged pull request was thanked
        self.state["pulls"] = []
        self.assertIn(star.OPEN, closed())
        self.assertNotIn(star.OPEN, closed("bob"))
        self.assertIsNone(closed(reason="not_planned"))
        self.assertIsNone(closed(pr_bot.REPO.split("/")[0]))
        self.assertIsNone(closed(others=[{"number": 3, "state_reason": "completed"}]))

    def test_only_a_contributors_first_merge_is_thanked_and_once(self):
        self.state["pulls"].append(merged(7, "ada"))
        self.assertIsNone(self.thanked())
        self.state["pulls"].append(merged(6, "ada"))
        self.assertIn("**Auditor**", self.thanked())
        self.assertIn(star.OPEN, self.thanked())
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
        self.state |= {"pulls/9": self.state["pulls/9"] | {"body": None}, "actions/runs": {"workflow_runs": []}}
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

"""The bot that comments on contributors' pull requests, for pr-bot.yml.

- ``checks`` keeps one comment on an open pull request up to date: what the
  validate run rejected, and how to see it locally. It writes nothing on a pull
  request that never failed.
- ``thanks`` thanks a contributor on their first merged pull request, mentions the
  star button there if they have not starred the repository, and promotes them on
  their 3rd, 10th and 25th.
- ``self-check`` fails while the author has not said that they read their own change
  (the self-check workflow). Everything it asks for is in the description.

``--preview`` with a pull request or commit prints the comment and posts nothing.
Log lines and step names come from the pull request, so every one of them is
quoted. Nothing from the pull request is checked out or run.

Needs the GitHub CLI. Standard library only. test_pr_bot.py tests it.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

REPO = os.environ.get("GITHUB_REPOSITORY", "Karthik-beta/fiscalclock-registry")
AUTHOR = "github-actions[bot]"
MARKER = "<!-- pr-bot {} -->"

# The pull request's number picks the line, so neighbours differ. A fact in a joke must be true.
STAR_LINES = (
    "Evidence for your {star}: none found. Kind: `observed`, as soon as you press it.",
    "Every entry here needs a source, a quote and a page number. A {star} needs one click.",
    "Annual reports run to hundreds of pages. This request is one line: {star}.",
    "We checked the register. Entries filed by you: accepted. {star} filings by you: zero.",
    "The weekly recheck looks for anything that has changed. It would love to find a {star}.",
    "Companies disagree about when a year ends. Everyone agrees on where the {star} button is.",
    "Your fiscal year can end in any month. Your {star} can start today.",
    "`undetermined`: whether you meant to leave a {star}. No source states it, so we will not guess.",
    "This bot can read a failed check, but it cannot press the {star} button. It has no hands. You see the problem.",
    "Restatement: the contributor's {star} was omitted in error and may be corrected in the current period.",
    "Notes to the accounts, note 1: thank you. Note 2: one {star} is outstanding.",
    "Some companies add a 53rd week to catch up. You can catch up with one {star}.",
    "The bot asked for a raise. It was told to ask for a {star} instead.",
    "Subsequent events: after the reporting date, the contributor may or may not press {star}.",
    "Price of one {star}: 0.00. Payment terms: net whenever.",
    "Internal audit found one irregularity: excellent work, no {star}.",
)


# The template's line that only a person deletes.
SEAL = "**Unaudited.**"
ALMOST = ("**The books are open, and one signature is missing: yours.** Only a person can do this part, and it takes a few minutes. "
          "Edit the description of the pull request; no new commit is needed.")
RANKS = {3: "Auditor", 10: "Senior Auditor", 25: "Partner"}


def section(body, heading):
    """What somebody wrote under a heading of the template, without the template's own comments."""
    text = re.sub(r"<!--.*?(-->|\Z)", "", body, flags=re.S)
    found = re.search(rf"^## *{heading}\s*$(.*?)(?=^## |\Z)", text, re.M | re.S | re.I)
    return found[1].strip() if found else ""


def unchecked(body):
    """What the author still has to do themselves. It asks for little on purpose: CI checks the rest."""
    todo = []
    if SEAL in body:
        todo.append("**Read your own diff** from top to bottom, then delete the line that says *Unaudited*.")
    if len(section(body, "What I checked myself")) < 15:
        todo.append("**Say what you checked**, under a heading `## What I checked myself`: what you opened or ran, and what you saw. "
                    "One honest sentence in your own words is enough, in any language.")
    if not section(body, "AI assistance"):
        todo.append("**Say what an AI tool did**, under a heading `## AI assistance`, or write \"None\". AI help is welcome.")
    return todo


def self_check():
    """The self-check workflow: fails while the author has something left to do."""
    todo = unchecked(json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["pull_request"]["body"] or "")
    text = "Nothing is left to sign. Thank you.\n"
    if todo:
        text = f"{ALMOST}\n\n" + "".join(f"- {one}\n" for one in todo)
    print(text)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(text)
    return bool(todo)


def gh(*args):
    ran = subprocess.run(["gh", *args], capture_output=True, stdin=subprocess.DEVNULL)
    if ran.returncode:
        raise SystemExit(f"gh {' '.join(args[:3])} failed: {ran.stderr.decode('utf-8', 'replace').strip()[:500]}")
    return ran.stdout.decode("utf-8", "replace")


def api(path):
    return json.loads(gh("api", f"repos/{REPO}/{path}"))


def pages(path, key=None):
    """Every item of a paged list."""
    found = json.loads(gh("api", "--paginate", "--slurp", f"repos/{REPO}/{path}{'&' if '?' in path else '?'}per_page=100"))
    return [item for page in found for item in (page[key] if key else page)]


def bot_comment(number, kind):
    """The bot's own comment of a kind, or None. Anybody can write the marker, so the author counts too."""
    return next((one for one in pages(f"issues/{number}/comments")
                 if one["user"]["login"] == AUTHOR and one["body"].startswith(MARKER.format(kind))), None)


def rejected(log):
    """The log's FAIL lines with the reasons under them, or its last lines if it has none."""
    lines = [re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z |\x1b\[[\d;]*m", "", line) for line in log.splitlines()]
    found, inside = [], False
    for line in lines:
        inside = line.startswith("FAIL") or inside and line.startswith("     ")
        if inside:
            found.append(line)
    return found or lines[-30:]


def fence(lines):
    """A code block that its content cannot close."""
    text = "\n".join(line[:200] for line in lines[:60])
    ticks = "`" * max(3, 1 + max(map(len, re.findall("`+", text)), default=0))
    return f"{ticks}text\n{text}\n{ticks}\n"


def checks_text(head, failures, todo, had_comment):
    """The comment, or None when there is nothing to say. failures has each failed step's name and lines, or is None before a result."""
    if not failures and not todo and not had_comment:
        return None
    if failures is None:
        out = f"**The checks have no result yet** on `{head[:9]}`.\n"
    elif not failures:
        out = f"**Every check passed** on `{head[:9]}`. The next step is a person's review.\n"
    else:
        out = (f"**The checks found something to correct** on `{head[:9]}`. "
               "Push a fix to the same branch: they run again, and this comment updates itself.\n")
        for name, lines in failures:
            name = re.sub(r"[`@\s]", " ", name)[:100]
            out += f"\n### `{name}`\n\n{fence(lines)}"
        out += ("\nTo run the same check on your computer: `python -m pip install --require-hashes -r requirements.txt`, "
                "then `python validate.py`.\n")
    if todo:
        out = f"{ALMOST}\n\n" + "".join(f"- {one}\n" for one in todo) + f"\n---\n\n{out}"
    return out + (f"\n<sub>Stuck, or is this comment wrong? Ask here and a person will answer. "
                  f"[How to contribute](https://github.com/{REPO}/blob/main/CONTRIBUTING.md)</sub>\n")


def post(number, kind, text, old, preview):
    text = f"{MARKER.format(kind)}\n{text}"
    if preview:
        print(text)
    elif old:
        gh("api", "-X", "PATCH", f"repos/{REPO}/issues/comments/{old['id']}", "-f", f"body={text}")
    else:
        gh("api", f"repos/{REPO}/issues/{number}/comments", "-f", f"body={text}")


def checks(number, preview):
    pull = api(f"pulls/{number}")
    head = pull["head"]["sha"]
    runs = [run for run in pages(f"actions/runs?head_sha={head}", "workflow_runs") if run["name"] == "validate"]
    run = max(runs, key=lambda run: run["id"], default=None)
    if pull["state"] != "open":
        return print("closed")
    todo = [] if pull["draft"] else unchecked(pull["body"] or "")
    done = run and run["conclusion"] in ("success", "failure", "timed_out")
    if not done and not todo:
        return print("validate has no result yet")
    failures = None
    if done:
        failures = [(next((step["name"] for step in job["steps"] if step["conclusion"] == "failure"), job["name"]),
                     rejected(gh("api", f"repos/{REPO}/actions/jobs/{job['id']}/logs")))
                    for job in pages(f"actions/runs/{run['id']}/jobs", "jobs") if job["conclusion"] not in ("success", "skipped")]
    old = bot_comment(number, "checks")
    text = checks_text(head, failures, todo, bool(old))
    if text is None:
        return print("nothing to say")
    post(number, "checks", text, old, preview)


def thanks_text(number, count, starred):
    """The comment for somebody's first merged pull request, or for one that earns a rank."""
    if count > 1:
        return (f"Merged. That makes {count} merged pull requests, so you are hereby promoted to **{RANKS[count]}**. "
                "The post is unpaid, but the books are better for it. Thank you!\n")
    out = "Merged. Thank you for your first contribution!\n"
    if not starred:
        line = STAR_LINES[number % len(STAR_LINES)].format(star=f"[⭐ star](https://github.com/{REPO})")
        out += f"\n<sub>{line} (Entirely optional, and the bot asks only once.)</sub>\n"
    return out


def thanks(sha, preview):
    pull = next((one for one in api(f"commits/{sha}/pulls") if one["merge_commit_sha"] == sha), None)
    author = pull and pull["user"]["login"]
    if not pull or pull["user"]["type"] != "User" or author == REPO.split("/")[0]:
        return print("not a contributor's pull request")
    number = pull["number"]
    merged = {one["number"] for one in pages("pulls?state=closed") if one["merged_at"] and one["user"]["login"] == author}
    count = len(merged | {number})
    if count != 1 and count not in RANKS:
        return print("neither their first merged pull request nor one that earns a rank")
    if bot_comment(number, "thanks"):
        return print("already thanked")
    post(number, "thanks", thanks_text(number, count, any(one["login"] == author for one in pages("stargazers"))), None, preview)


def pull_of(run):
    """The open pull request whose head a workflow run tested, or None if a newer push replaced it.

    The event lists no pull requests for a run from a fork."""
    branch = quote(f"{run['head_repository']['owner']['login']}:{run['head_branch']}", safe="")
    return next((one["number"] for one in api(f"pulls?state=open&head={branch}") if one["head"]["sha"] == run["head_sha"]), None)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--preview", action="store_true", help="print the comment and post nothing")
    parser.add_argument("command", choices=("checks", "thanks", "self-check"))
    parser.add_argument("target", nargs="?", help="a pull request's number for checks, a commit for thanks; by default, the event's")
    args = parser.parse_args()
    if args.command == "self-check":
        return self_check()
    target = args.target
    if args.command == "thanks":
        return thanks(target or os.environ["GITHUB_SHA"], args.preview)
    if not target:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        target = event["inputs"]["pr"] if event.get("inputs") else pull_of(event["workflow_run"])
    if not target:
        return print("no open pull request has this commit as its head")
    checks(int(target), args.preview)


if __name__ == "__main__":
    sys.exit(main())

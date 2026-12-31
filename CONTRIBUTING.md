# Contributing

You can add a calendar without writing code. Open an [Add a calendar](https://github.com/Karthik-beta/fiscalclock-registry/issues/new?template=add_calendar.yml) issue, or send a pull request with the entry file.

The rules below are for an entry written by hand, one at a time. [Generated entries](#generated-entries) come in batches and have their own rules.

## What can be an entry

- The source is the organisation's own filing, a law or an official publication, and anyone can open it.
- The source states the rule in words and prints at least one period's last day.
- fiscalclock can express the calendar. If it cannot, [report the shape](https://github.com/Karthik-beta/fiscalclock/issues/new?template=new_calendar_shape.yml) there.

## Add an entry

1. **Read the source.** Note its title, its link, the day you read it and, for a file, its SHA-256.
2. **Copy the text that states the calendar**, character for character, with its page. Take only the sentences needed.
3. **Copy the dates of periods that it prints**, with their pages. Leave `start` out if only the last day is printed. Do not compute dates, and do not use SEC EDGAR frames, which align facts to calendar periods. Give every year end that the source prints: with only one or two, several rules can fit.
4. **Write the definition** in the [definition format](https://github.com/Karthik-beta/fiscalclock/blob/main/spec/definition-v1.md).
5. **Go through the definition field by field.** If no source states a value, add its path to `illustrative` with the reason. A value that follows from the source is stated: a year that ends on a Saturday has weeks that start on Sunday. A value that only fits the source, when others would fit too, is illustrative.
6. **Save it as `entries/<continent>/<country>/<id>.json`**, with `evidence` set to `rule_quoted`. [The Kroger entry](entries/north-america/united-states/kroger.json) is an example, and the [schema](schema/entry.schema.json) describes every field. Leave `independently_reviewed_by` as null.
7. **Run `python validate.py`** ([README](README.md#check-the-entries)). The dates in the entry are its test, so there is no separate test file.

If a check fails, look for the mistake in the definition or in your reading of the source. Never change a quote or a date to make it pass. A bot comments on your pull request with what the check rejected.

If an organisation changes its calendar, extend its entry with `exceptions.history` and set `validity`; do not add a second entry unless the format cannot express the change.

## Check your own work

Your pull request needs one thing that no tool can do for you: your own look at it. It takes a few minutes, and the `self-check` check stays red until it is done.

1. **Read your own diff** from top to bottom, as if somebody else wrote it. Then delete the line in the description that says *Unaudited*.
2. **Say what you checked** under "What I checked myself": what you opened or ran, and what you saw. One honest sentence is enough: "I opened the 2024 report at page 41 and compared all three dates".
3. **Say what an AI tool did**, or "None".

You can fix all three by editing the description, without a new commit. A draft pull request is not checked, so open one if you want to think out loud. The bot never closes a pull request.

Merged pull requests earn a rank: Auditor at 3, Senior Auditor at 10 and Partner at 25. The posts are unpaid.

## What a reviewer checks

CI checks the arithmetic. The reviewer opens the source and checks that:

- the link leads to the organisation's own document or an official one;
- each quote is there, character for character, on the page given;
- each date and label in `reported` is there, on the page given;
- the quotes support the definition, and everything they do not support is in `illustrative`.

## Generated entries

The entries that have a record in `pipeline/records/` are written by `pipeline.py` from recorded source text. [AGENTS.md](AGENTS.md) describes how. They differ from the rules above in these ways:

- **Evidence.** A quoted rule is not required. An official register's day and month, or at least three consecutive reported years on the same day of the year, is enough. `evidence` says which one an entry has, and the [README](README.md#use-an-entry) says what can still be wrong.
- **Quotes.** The script finds each quote in the source. No person compares all of them.
- **Sample.** A batch is merged without a person reading its entries. Once a quarter, a person reads 59 entries drawn from all the generated ones: `python pipeline.py sample` lists them with everything to compare. The draw depends on the text of every generated entry, so nobody can choose them. The person opens the sources and compares every quote and date. If all 59 are right, fewer than 5% of the generated entries are wrong, with 95% confidence. One wrong entry stops new batches until its cause is fixed for every entry that it can affect. The [README](README.md#use-an-entry) gives the commit and result of the last sample. The first is due by 31 March 2027.
- **Approval.** The maintainer approves the batch, not each entry, after `validate` passes. `independently_reviewed_by` stays null.
- **Updates.** The `recheck` workflow compares each entry with its sources once a quarter, and fails when one has changed. It never edits an entry.

## The review marker

`independently_reviewed_by` is null until a person other than the author has made the checks above. That person then sets it to their GitHub user name, in the same pull request or a later one. A change to an entry's definition, sources or reported dates sets it back to null until someone reviews it again.

One maintainer's approval is needed to merge an entry written by hand. While there is one maintainer, their own entries are merged after CI passes and stay marked as not independently reviewed. Once there are two maintainers, each of these entries needs an independent review before it is merged.

## AI tools

You may use them. Say in the pull request which parts a tool wrote or changed. Except in a [generated batch](#generated-entries), compare every quote and date with the source yourself.

## Licence

By contributing, you dedicate your work in `entries/` to the public domain under [CC0 1.0](LICENSES/CC0-1.0.txt), and license everything else under [MIT](LICENSES/MIT.txt) or [Apache-2.0](LICENSES/Apache-2.0.txt).

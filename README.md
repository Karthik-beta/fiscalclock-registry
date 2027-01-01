# fiscalclock registry

[![Entries](https://img.shields.io/endpoint?cacheSeconds=300&url=https%3A%2F%2Fraw.githubusercontent.com%2FKarthik-beta%2Ffiscalclock-registry%2Fbadges%2Fentries.json)](entries/) [![Countries](https://img.shields.io/endpoint?cacheSeconds=300&url=https%3A%2F%2Fraw.githubusercontent.com%2FKarthik-beta%2Ffiscalclock-registry%2Fbadges%2Fcountries.json)](entries/)

Fiscal calendars of companies and governments as data. Each entry holds a calendar definition for [fiscalclock](https://github.com/Karthik-beta/fiscalclock), the source text that states the calendar, and period dates that the source prints. A check confirms that the definition gives those dates.

**No entry has had a second reviewer.** Eleven entries were each written by one author. The rest, which have a record in [`pipeline/records/`](pipeline/records/), were made by [`pipeline.py`](AGENTS.md), and no person has read them one by one. Check the quotes and dates yourself before you rely on an entry.

## What it is not

- It is not part of any fiscalclock package. fiscalclock has no built-in calendars and does not read this repository.
- It is not affiliated with, or endorsed by, any organisation named in it. Names only identify whose published calendar an entry describes.
- It is not a statement of an organisation's future dates. An entry says what its sources said on the day they were read.

## Use an entry

Copy `definition` from a file in [`entries/<continent>/<country>/`](entries/) into your project and pass it to fiscalclock (`pip install fiscalclock`). From the root of this repository:

```python
import json
import fiscalclock

entry = json.load(open("entries/north-america/united-states/costco.json", encoding="utf-8"))
calendar = fiscalclock.FiscalCalendar(entry["definition"])
print(calendar.locate("2017-09-03").year.last_day)  # 2017-09-03
```

Before you rely on it, read four fields.

- `evidence` says how the year rule is known:

  | Value | What the sources say | What can still be wrong |
  | --- | --- | --- |
  | `rule_quoted` | The organisation's own document, or a law, states the rule in words. | The parts in `illustrative`. |
  | `register` | An official register states the day and month on which the year ends. | No dated year end was compared, so a year of 52 or 53 weeks would not be noticed. |
  | `observed` | At least three consecutive reported years fit the rule. No recorded source states it. | The rule itself. It is an inference from the dates in `reported`. |

- `illustrative` lists the parts of the definition that no source states, by path, with the reason. The format requires a value there, so one was chosen. Set those parts to what you need.
- `independently_reviewed_by` is null when nobody but the author has compared the entry with its source.
- `validity` is set when the organisation changed its calendar, and for every `observed` entry. It gives the days for which the sources support the definition.

An organisation is in the country of its headquarters. Continents follow the United Nations' [M49 regions](https://unstats.un.org/unsd/methodology/m49/), with the Americas split in two and Mexico, Central America and the Caribbean in the north.

Most entries are [generated](CONTRIBUTING.md#generated-entries) from their sources by a script, and no person has read them. A person reads a random sample once a quarter. As of 30 December 2026 the first sample has not been read, so the share of wrong entries is not known.

Record the commit you copied from. A correction changes the file, and `calendar_id` shows whether two definitions are the same calendar.

## Entries that changed calendar

An organisation has one entry, and a change of year is written inside its definition as `exceptions.history`. One definition then covers the years on both sides and the transition period between them, which two separate definitions would leave out. If the format cannot express a change, use one entry for each calendar, with `validity` set in both.

## Check the entries

With Python 3.11 or later:

```sh
python -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.txt
.venv/bin/python validate.py
.venv/bin/python validate.py --self-test
```

On Windows the interpreter is `.venv\Scripts\python`. The check needs no network. For each entry it confirms that:

1. The file has the shape in [`schema/entry.schema.json`](schema/entry.schema.json), with at least one source and one quote in each source.
2. fiscalclock accepts the definition, and every path in `illustrative` exists in it.
3. Every date and label in `reported` is what the definition gives. An `observed` entry has at least three reported years.
4. fiscalclock's `infer`, given the reported year and quarter ends, returns the definition. `infer` returns every definition it covers that fits the dates, and they are tied: dates alone cannot rank them. An entry passes when one of them equals its definition in every field that `infer` does not mark as undetermined. For a calendar that `infer` does not cover, the check prints the reason instead.

It cannot confirm that a quote or date is in the source. For an entry with a record in `pipeline/records/`, `python pipeline.py recheck <id>` fetches the source again and compares, and a workflow does so for every entry once a quarter. For the others, a person does that.

`--self-test` breaks a good entry in several ways and confirms that each one fails.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md). To report a mistake in an entry, open an issue with the source and page.

## Contributors

Thank you to the people outside the project who have improved the registry:

- [Gourav Parida](https://github.com/paridagourav-sys) made the first independent review, of [Kroger](https://github.com/Karthik-beta/fiscalclock-registry/pull/11): they compared its quotes and dates with the 2018 Annual Report. They also found that no quote showed the 16-week first quarter, which [was then added](https://github.com/Karthik-beta/fiscalclock-registry/pull/14).
- [Maitri Upadhyay](https://www.linkedin.com/in/upadhyay-maitri/) checked [Siemens India](entries/asia/india/siemens-india.json) against the 2026 Annual Report, in an outside review made with AI assistance. They found two places where the entry's account of its evidence could be more exact: the transition-quarter dates that the report does mention, and the page that prints the label `FY 2026-27`.

## Licence

The entries are dedicated to the public domain under [CC0 1.0](LICENSES/CC0-1.0.txt), so a definition can be copied without a notice. This covers what the contributors wrote. The short quotations remain their publishers' text and are included only as evidence. The rest of the repository is under [MIT](LICENSES/MIT.txt) or [Apache-2.0](LICENSES/Apache-2.0.txt), at your choice.

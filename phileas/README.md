# Phileas

Phileas adds companies to the registry without an AI agent. Every Tuesday, and when you start it by hand, the [workflow](../.github/workflows/phileas.yml):

1. asks each source for its companies, the most prominent first where the source gives a size;
2. chooses a batch for every source that has no open batch;
3. fetches each company's year, builds the entries, and reads every source a second time;
4. pushes one branch for each source, starts `validate` for it, and opens a pull request.

The maintainer merges or closes each batch. Nothing else puts an entry on `main`.

A workflow can open a pull request only if the setting "Allow GitHub Actions to create and approve pull requests" is on. While it is off, the run shows a link that opens the pull request with the text of the commit.

It is named after Phileas Fogg, who went around the world in 80 days in Jules Verne's novel, and won his bet because he had crossed the date line.

## Sources

| Source | Companies | Order | Evidence |
| --- | --- | --- | --- |
| `edinet` | Listed companies in Japan | Share capital | `register` |
| `esef` | Filers of annual reports in Europe, on filings.xbrl.org | Number of annual reports; the source gives no size | `observed` |
| `latvia` | Companies in the Latvian register of enterprises | Employees | `observed` |

A source is one function in [`sources.py`](sources.py) and one adapter in [`pipeline.py`](../pipeline.py). It must be official or built from official filings, need no account, and allow automated use and reuse of its facts.

## Leads: work with an AI agent

Most countries have no official list that gives companies' years. There, someone has to find each company's own report, and a script is bad at that: a crawler of company sites found a usable report for 2 of 37 companies in eight countries. An AI agent is good at it: 187 of the 191 companies whose reports agents had proposed to this registry by December 2026 became entries. The two figures are not a strict comparison, because agents did not record the companies that they gave up on.

So the agent finds, and the script reads. A lead has a name and links to reports, and no dates:

```sh
python -m phileas ask --count 20                # what to look for next, as a brief for any agent
gh workflow run phileas.yml -f leads="$(cat leads.json)"
```

Any agent that can search the web can answer the brief. The workflow calls no AI service and needs no key.

The script opens each report, looks for the name, and takes the year ends from the report's sentences. At least 90% of the dates must fall on one day of the year. A year that a report only plans for is not used. For a sample of 61 reports with known entries, that gave the right day for all 59 companies with a fixed date, and refused the 2 with a 52/53-week year. Those need a proposal with a quoted rule, as [AGENTS.md](../AGENTS.md#run-one-batch-from-company-reports) describes.

A lead that gives no entry leaves nothing in the registry, and the run's log says why, so that the agent can send a better link.

## What is checked, and how

| Property | Check |
| --- | --- |
| No company is on `main`, in an open batch and in a running batch twice | [Quint model](model/queue.qnt); [Lean proof](model/Queue.lean); property tests |
| An outage never becomes a rejection: the company is tried again | Quint model; Lean proof; fault tests |
| A source has at most one open batch | Quint model; Lean proof; property tests |
| Companies that a source never serves take at most half of a batch while there are new ones | Quint model; property tests |
| Each of them gets its try, also when other sources use some of the runs | Property tests of 300 turns: the order looks random, so there is no guarantee for a fixed number of runs |
| A source that goes down or is slow ends the fetching early, and what it served is kept | Fault tests |
| A run that is killed can run again | Fault tests |
| Two open batches never change the same file | Fault tests |
| A wrong lead leaves nothing behind, and a report with mixed year ends gives no entry | Unit tests |
| `plan.py` does what the model says | [Replay](tests/test_replay.py) of 2,000 new model traces in CI, state by state |

The model has seven companies, two sources and batches of three. In CI, Quint samples a million random runs of it, and Apalache checks every run of up to five steps. Two broken versions of the model must fail, so that the properties are known to say something.

The Lean proof covers any number of companies, sources and steps. It takes these as given: that a plan keeps the promises in `Allowed`, that one run happens at a time, and that merging and closing do what the model says. The property tests check the promises on `plan.py`.

Mutation testing makes one small mistake at a time in `plan.py` and `leads.py` and reports those that no test notices. CI fails above 10%.

None of this shows that a company's own report is right, that the Python is right where no test looks, or that retries leave room in longer runs than the model had.

## Work on it

```sh
python -m pip install --require-hashes -r requirements.txt -r requirements-test.txt
python -m unittest discover -s phileas/tests -t .
npx @informalsystems/quint@0.35.1 run phileas/model/queue.qnt --main=phileas --invariant=safe
python -m phileas plan --source latvia --count 5   # prints the choice and changes nothing
```

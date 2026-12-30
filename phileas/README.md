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

## What is checked, and how

| Property | Check |
| --- | --- |
| No company is on `main`, in an open batch and in a running batch twice | [Quint model](model/queue.qnt); property tests |
| An outage never becomes a rejection: the company is tried again | Quint model; fault tests |
| A source has at most one open batch | Quint model; property tests |
| Companies that a source never serves take at most half of a batch while there are new ones, and each gets its try | Quint model; property tests |
| A run that is killed can run again | Fault tests |
| Two open batches never change the same file | Fault tests |
| `plan.py` does what the model says | [Replay](tests/test_replay.py) of 2,000 new model traces in CI, state by state |

The model has seven companies, two sources and batches of three. In CI, Quint samples a million random runs of it, and Apalache checks every run of up to eight steps. Two broken versions of the model must fail, so that the properties are known to say something. None of this shows that a company's own report is right, that the Python is right where no test looks, or that longer runs or more companies behave the same.

## Work on it

```sh
python -m pip install --require-hashes -r requirements.txt -r requirements-test.txt
python -m unittest discover -s phileas/tests -t .
npx @informalsystems/quint@0.35.1 run phileas/model/queue.qnt --main=phileas --invariant=safe
python -m phileas plan --source latvia --count 5   # prints the choice and changes nothing
```

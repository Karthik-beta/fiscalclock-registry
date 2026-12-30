"""Which companies the next batches hold. Pure functions: no network, files, clock or randomness.

model/queue.qnt describes the same rules, and tests/test_replay.py runs its traces against this file.
"""

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from heapq import heapify, heappop, heappush

LETTERS = str.maketrans("øØłŁđĐæÆßıİ", "oOlLdDaAsiI")
LEGAL = set("ab aktiebolag aktiebolaget ag as asa bhd bv co company corp corporation dd gmbh inc incorporated kk limited ltd nv nyrt oy oyj plc "
            "publ public sa sab sca se sgps sia sicaf spa srl the zrt societe anonyme joint stock".split())
OUTAGE = re.compile(r"(network|http_429|http_5\d\d)\b")


@dataclass(frozen=True)
class Candidate:
    """A company that a source offers, before the registry has given it an id."""
    country: str
    name: str
    key: str


@dataclass(frozen=True)
class Target:
    """A company that the registry has chosen. A line of pipeline/targets."""
    id: str
    country: str
    adapter: str
    key: str

    @property
    def source_key(self):
        """What the source calls it. A company of the adapter "document" may have no key."""
        return self.adapter, self.key or self.id


def slug(name):
    """A company's id: its name in plain letters, without the legal form. Empty if it has no Latin letters."""
    plain = unicodedata.normalize("NFKD", name.translate(LETTERS)).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", re.sub(r"[.'/]", "", plain).replace("&", " and "))
    while len(words) > 1 and words[-1] in LEGAL:
        words.pop()
    while len(words) > 1 and words[0] in LEGAL:
        words.pop(0)
    return "-".join(words)


def is_outage(error):
    """Whether a fetch failed because of the network or the server, which says nothing about the company."""
    return bool(OUTAGE.match(error))


@dataclass(frozen=True)
class State:
    """What the registry holds and what waits for the maintainer."""
    targets: tuple = ()      # every Target on main
    recorded: frozenset = frozenset()  # the ids that have a record, which is an entry or a rejection
    names: frozenset = frozenset()     # the names of the entries
    open: tuple = ()         # the Targets of the batches that are not merged or closed yet

    def busy(self):
        """The adapters that have an open batch. They get no new one, so batches cannot pile up."""
        return {t.adapter for t in self.open}

    def records(self):
        return Counter(t.country for t in self.targets if t.id in self.recorded)

    def fresh(self, adapter, candidates, taken=()):
        """The candidates that are new, as Targets, in their order. taken has Targets chosen in this run."""
        known = [*self.targets, *self.open, *taken]
        ids = {t.id for t in known} | {slug(n) for n in self.names}
        keys = {t.source_key for t in known}
        found = []
        for one in candidates:
            name = slug(one.name)
            if name and name not in ids and (adapter, one.key) not in keys:
                ids.add(name)
                keys.add((adapter, one.key))
                found.append(Target(name, one.country, adapter, one.key))
        return found


def spread(targets, count, records):
    """count targets, each from the country that has the fewest records so far. Ties go by country code."""
    waiting = defaultdict(deque)
    for one in targets:
        waiting[one.country].append(one)
    heap = [(records[country], country) for country in waiting]
    heapify(heap)
    chosen = []
    while heap and len(chosen) < count:
        covered, country = heappop(heap)
        chosen.append(waiting[country].popleft())
        if waiting[country]:
            heappush(heap, (covered + 1, country))
    return chosen


def shuffled(lost, turn):
    """lost in an order that looks random and is the same for the same turn.

    Taking turns by position is not fair here: a source has only some of the turns, and with
    every second turn, say, some positions never come first.
    """
    return sorted(lost, key=lambda t: hashlib.sha256(f"{turn} {t.id}".encode()).digest())


def choose(offers, limits, state, turn=0):
    """{adapter: Targets} for the next batches, one for each adapter that has no open batch.

    offers has each source's candidates, the most prominent first. A target on main without a
    record was lost to an outage and is tried again. Such retries fill at most half of a batch
    while there are new companies, so a source that is down for good for some of them cannot
    stop the rest. turn is another number in each run, and decides which of them come first.
    """
    batches, taken = {}, []
    for adapter in sorted(offers):
        if adapter in state.busy():
            continue
        count = limits[adapter]
        fresh = state.fresh(adapter, offers[adapter], taken)
        lost = [t for t in state.targets if t.adapter == adapter and t.id not in state.recorded]
        again = min(len(lost), max(count // 2, count - len(fresh)))
        batch = shuffled(lost, turn)[:again]
        batch += spread(fresh, count - len(batch), state.records())
        if batch:
            batches[adapter] = batch
            taken += batch
    return batches


def settle(batch, results):
    """(what to record, what waits) of a batch. results has the record of each id. An outage is never recorded."""
    records = {t.id: results[t.id] for t in batch if not is_outage(results[t.id].get("error", ""))}
    return records, [t for t in batch if t.id not in records]

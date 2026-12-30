// The rules of phileas/plan.py: what a run chooses, and what happens to it until the
// maintainer merges or closes the batch. tests/test_replay.py runs traces of this
// model against the Python code and compares every state.
//
// Companies are numbers, in the order in which a source offers them. Two sources offer
// some of the same companies. All of them are in one country: spread() has its own tests.
module queue {
  // Both are true in the real system. The controls below set one to false, and must fail.
  const PLAN_TOGETHER: bool     // a run chooses for every source before it fetches for any
  const OUTAGE_IS_NO_ANSWER: bool  // a company that the source did not serve gets no record

  type Target = { company: int, source: str }
  type Batch = { targets: Set[Target], records: Set[Target] }

  pure val SOURCES = Set("a", "b")
  pure val OFFERS = Map("a" -> 1.to(5), "b" -> 3.to(7))
  pure val LIMIT = 3
  pure val NONE: Batch = { targets: Set(), records: Set() }

  var main: Set[Target]             // pipeline/targets on main
  var recorded: Set[Target]         // those with a record on main
  var open: str -> Batch            // a pushed batch of each source, or NONE
  var running: str -> Set[Target]   // what the current run fetches
  var turn: int
  var answered: Set[Target]         // ghost: what a source has ever served
  var last: { did: str, source: str, served: Set[int] }  // for the replay

  pure def max(a: int, b: int): int = if (a > b) a else b
  pure def min(a: int, b: int): int = if (a < b) a else b
  pure def rank(xs: Set[int], x: int): int = xs.filter(y => y < x).size()
  pure def first(xs: Set[int], count: int): Set[int] = xs.filter(x => rank(xs, x) < count)

  val opened: Set[Target] = SOURCES.map(s => open.get(s).targets).flatten()
  val fetching: Set[Target] = SOURCES.map(s => running.get(s)).flatten()

  // One source's batch. taken has what the same run chose for the sources before it.
  def batch(s: str, taken: Set[Target]): Set[Target] =
    if (open.get(s) != NONE) Set() else {
      val known = main.union(opened).union(taken).map(t => t.company)
      val fresh = OFFERS.get(s).exclude(known)
      val lost = main.exclude(recorded).filter(t => t.source == s).map(t => t.company)
      val n = lost.size()
      val again = min(n, max(LIMIT / 2, LIMIT - fresh.size()))
      val start = if (n == 0) 0 else (turn * max(1, LIMIT / 2)) % n
      val retried = lost.filter(x => (rank(lost, x) - start + n) % n < again)
      retried.union(first(fresh, LIMIT - again)).map(x => { company: x, source: s })
    }

  action init = all {
    main' = Set(), recorded' = Set(), turn' = 0, answered' = Set(),
    open' = SOURCES.mapBy(s => NONE),
    running' = SOURCES.mapBy(s => Set()),
    last' = { did: "init", source: "", served: Set() },
  }

  // The workflow's concurrency group allows one run at a time.
  action plan = {
    val a = batch("a", Set())
    val b = batch("b", if (PLAN_TOGETHER) a else Set())
    all {
      fetching == Set(),
      a.union(b) != Set(),
      running' = Map("a" -> a, "b" -> b),
      turn' = turn + 1,
      last' = { did: "plan", source: "", served: Set() },
      main' = main, recorded' = recorded, open' = open, answered' = answered,
    }
  }

  // A job ends. The source served some of the batch. A batch without any answer is not pushed.
  action finish(s: str, served: Set[int]): bool = {
    val targets = running.get(s)
    val got = targets.filter(t => t.company.in(served))
    all {
      targets != Set(),
      open' = open.set(s, if (got == Set()) NONE else {
        targets: targets, records: if (OUTAGE_IS_NO_ANSWER) got else targets
      }),
      running' = running.set(s, Set()),
      answered' = answered.union(got),
      last' = { did: "finish", source: s, served: served },
      main' = main, recorded' = recorded, turn' = turn,
    }
  }

  // The maintainer can do either at any time, also while a run fetches.
  action merge(s: str): bool = all {
    open.get(s) != NONE,
    main' = main.union(open.get(s).targets),
    recorded' = recorded.union(open.get(s).records),
    open' = open.set(s, NONE),
    last' = { did: "merge", source: s, served: Set() },
    running' = running, turn' = turn, answered' = answered,
  }

  action close(s: str): bool = all {
    open.get(s) != NONE,
    open' = open.set(s, NONE),
    last' = { did: "close", source: s, served: Set() },
    main' = main, recorded' = recorded, running' = running, turn' = turn, answered' = answered,
  }

  action step = {
    nondet s = SOURCES.oneOf()
    nondet served = 1.to(7).powerset().oneOf()
    any { plan, finish(s, served), merge(s), close(s) }
  }

  // No company is in two places, so any set of open batches can be merged in any order.
  val noDuplicate = {
    val all_ = main.union(opened).union(fetching)
    all_.forall(t => all_.forall(u => t.company == u.company implies t == u))
  }
  // An outage never becomes a rejection or an entry.
  val outageIsNotRecorded = recorded.union(SOURCES.map(s => open.get(s).records).flatten()).subseteq(answered)
  // A source has one batch at a time.
  val oneBatch = SOURCES.forall(s => running.get(s) == Set() or open.get(s) == NONE)
  // A batch keeps to its limit.
  val limited = SOURCES.forall(s => running.get(s).size() <= LIMIT)
  // Companies that a source never serves cannot fill a batch while there are new ones. This is
  // about the moment of choosing: a batch that is closed later sets other companies free.
  val retriesLeaveRoom = last.did == "plan" implies SOURCES.forall(s => {
    val batchOf = running.get(s)
    val again = batchOf.intersect(main).size()
    val known = main.union(opened).union(fetching).map(t => t.company)
    again <= max(LIMIT / 2, 1) or OFFERS.get(s).exclude(known) == Set()
  })
  val safe = and { noDuplicate, outageIsNotRecorded, oneBatch, limited, retriesLeaveRoom }

  // Reachable, so the model is not safe only because nothing happens. Each must be "violated".
  val neverAllRecorded = recorded.map(t => t.company) != 1.to(7)
  val neverRetried = not(SOURCES.exists(s => running.get(s).intersect(main) != Set()))
}

module phileas { import queue(PLAN_TOGETHER = true, OUTAGE_IS_NO_ANSWER = true).* }
module planned_apart { import queue(PLAN_TOGETHER = false, OUTAGE_IS_NO_ANSWER = true).* }
module outage_recorded { import queue(PLAN_TOGETHER = true, OUTAGE_IS_NO_ANSWER = false).* }

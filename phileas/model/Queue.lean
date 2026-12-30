/-
The safety rules of queue.qnt for any number of companies and sources, any batch size and
any number of steps. Quint and Apalache check seven companies, two sources and short runs.

A plan is not computed here. `Allowed` lists what a plan promises, and
tests/test_plan.py checks the same promises on plan.py. The proof says that every plan
that keeps them is safe, whatever the sources serve and whatever the maintainer merges.
-/

namespace Phileas

variable {Company Source : Type}

/-- Which source holds which company, in each place. -/
abbrev Held (Company Source : Type) := Company → Source → Prop

structure State (Company Source : Type) where
  main : Held Company Source
  recorded : Held Company Source
  opened : Held Company Source
  openRecords : Held Company Source
  running : Held Company Source
  answered : Held Company Source

def State.empty : State Company Source :=
  ⟨fun _ _ => False, fun _ _ => False, fun _ _ => False, fun _ _ => False, fun _ _ => False, fun _ _ => False⟩

/-- What plan.py promises about its batches. -/
structure Allowed (st : State Company Source) (batch : Held Company Source) : Prop where
  /-- A company is a retry of the same source, or new: not on main and not in an open batch. -/
  known : ∀ c s, batch c s → st.main c s ∨ ∀ t, ¬ st.main c t ∧ ¬ st.opened c t
  /-- No company is in the batches of two sources. -/
  apart : ∀ c s t, batch c s → batch c t → s = t
  /-- A source with an open batch gets no new one. -/
  free : ∀ c s, batch c s → ∀ d, ¬ st.opened d s

/-- What `s` pushes when its job ends: the whole batch, if the source served any company of it. -/
def pushed (st : State Company Source) (s : Source) (served : Company → Prop) : Held Company Source :=
  fun c t => t = s ∧ st.running c s ∧ ∃ d, st.running d s ∧ served d

inductive Step : State Company Source → State Company Source → Prop
  /-- The concurrency group of phileas.yml allows one run at a time. -/
  | plan (st batch) : (∀ c s, ¬ st.running c s) → Allowed st batch →
      Step st { st with running := batch }
  /-- The job of source `s` ends, and the source served some companies. Without any, nothing is pushed. -/
  | finish (st s) (served : Company → Prop) :
      Step st { st with
        opened := fun c t => pushed st s served c t ∨ (t ≠ s ∧ st.opened c t)
        openRecords := fun c t => (t = s ∧ st.running c s ∧ served c) ∨ (t ≠ s ∧ st.openRecords c t)
        running := fun c t => t ≠ s ∧ st.running c t
        answered := fun c t => st.answered c t ∨ (t = s ∧ st.running c s ∧ served c) }
  /-- The maintainer merges the batch of source `s`. -/
  | merge (st s) :
      Step st { st with
        main := fun c t => st.main c t ∨ (t = s ∧ st.opened c s)
        recorded := fun c t => st.recorded c t ∨ (t = s ∧ st.openRecords c s)
        opened := fun c t => t ≠ s ∧ st.opened c t
        openRecords := fun c t => t ≠ s ∧ st.openRecords c t }
  /-- The maintainer closes the batch of source `s`. -/
  | close (st s) :
      Step st { st with
        opened := fun c t => t ≠ s ∧ st.opened c t
        openRecords := fun c t => t ≠ s ∧ st.openRecords c t }

inductive Reachable : State Company Source → Prop
  | empty : Reachable State.empty
  | step (st st') : Reachable st → Step st st' → Reachable st'

/-- A company is on main, in an open batch or in the current run. -/
def State.holds (st : State Company Source) : Held Company Source :=
  fun c s => st.main c s ∨ st.opened c s ∨ st.running c s

structure Safe (st : State Company Source) : Prop where
  /-- No company belongs to two sources, so any open batches can be merged in any order. -/
  noDuplicate : ∀ c s t, st.holds c s → st.holds c t → s = t
  /-- An outage never becomes a record: only an answer does. -/
  recordedAnswered : ∀ c s, st.recorded c s → st.answered c s
  openAnswered : ∀ c s, st.openRecords c s → st.answered c s
  /-- A source has one batch at a time. -/
  oneBatch : ∀ c d s, st.running c s → ¬ st.opened d s

theorem safe_empty : Safe (State.empty : State Company Source) := by
  constructor <;> simp [State.empty, State.holds]

theorem safe_step {st st' : State Company Source} (safe : Safe st) (step : Step st st') : Safe st' := by
  obtain ⟨dup, rec, opn, one⟩ := safe
  simp only [State.holds] at dup
  cases step with
  | plan batch idle allowed =>
    obtain ⟨known, apart, free⟩ := allowed
    constructor <;> simp only [State.holds] <;> grind
  | finish s served => constructor <;> simp only [State.holds, pushed] <;> grind
  | merge s => constructor <;> simp only [State.holds] <;> grind
  | close s => constructor <;> simp only [State.holds] <;> grind

/-- Every state that the workflow and the maintainer can reach is safe. -/
theorem safe_reachable {st : State Company Source} (reachable : Reachable st) : Safe st := by
  induction reachable with
  | empty => exact safe_empty
  | step _ _ _ step safe => exact safe_step safe step

/-- The first promise is needed: a batch that ignores open batches puts a company in two of them. -/
theorem known_is_needed : ∃ (st : State Unit Bool) (batch : Held Unit Bool),
    Safe st ∧ (∀ c s, ¬ st.running c s) ∧ (∀ c s t, batch c s → batch c t → s = t) ∧
    (∀ c s, batch c s → ∀ d, ¬ st.opened d s) ∧ ¬ Safe { st with running := batch } := by
  refine ⟨{ State.empty with opened := fun _ s => s = true }, fun _ s => s = false, ?_, ?_, ?_, ?_, ?_⟩
  · constructor <;> simp [State.empty, State.holds]
  · simp [State.empty]
  · intro _ s t hs ht; rw [hs, ht]
  · intro _ s hs _; simp [hs]
  · intro safe
    have := safe.noDuplicate () true false (by simp [State.holds]) (by simp [State.holds])
    simp at this

end Phileas

#print axioms Phileas.safe_reachable
#print axioms Phileas.known_is_needed

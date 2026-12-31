> 🔍 **Unaudited.** Delete this line once you have read your own diff from top to bottom.

## What changed

<!-- The entry added or corrected, and why. -->

Closes #

## What I checked myself

<!-- What did you open or run, and what did you see? One or two honest sentences in your own words. For example: "I opened the 2024 report at page 41. The sentence and all three dates match the entry." -->

## AI assistance

<!-- Which parts an AI tool wrote or changed, or "None". -->

## Checklist for entries written by hand

- [ ] I opened each source myself and compared every quote with it, character for character.
- [ ] Every date in `reported` is printed in the source at the place in `where`. None is computed, and none comes from SEC EDGAR frames.
- [ ] Every part of the definition that no source states is listed in `illustrative`.
- [ ] `python validate.py` passes.
- [ ] `independently_reviewed_by` is null, or names a person other than the author who did the review.

## Checklist for a generated batch

- [ ] `python pipeline.py recheck` printed `same` for every entry in the batch.
- [ ] Every rejected company is listed with its reason.

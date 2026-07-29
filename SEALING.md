# Prediction Register: sealing statement and register split

**Date of sealing: _______________**
**SHA-256 of this file at sealing: _______________**

---

## Statement of provenance

The prediction register in `predictions.md` was authored before data collection began. Collection started 2026-07-28 at 23:06 and completed all 67 runs. The register has not been modified since it was written.

**It was never externally witnessed.** The documented procedure was to hash the file and email it to Prof. Xu, whose receipt timestamp would serve as the external witness that the predictions predated the results. That step was not performed.

This document records that fact rather than obscuring it, and divides the register accordingly.

## Why the register is not being re-sealed and re-run

Pre-registration protects against constructing predictions to fit results already seen. Once results are known, that protection is gone from the researcher's mind, and no amount of re-collection restores it. Sealing the same predictions now and re-running the study would produce an artifact that looks rigorous around knowledge that is already contaminated. That is worse than an honest limitation, because it presents a guarantee that does not exist.

What is true and defensible: the predictions were written before collection, are unchanged, and the researcher attests to this. What is missing is independent verification. That is stated as a limitation.

## A second gap the missing seal exposed

**The analysis plan was never registered at all.** Only the predictions were.

This is visible in the output. Prediction D2 was written about full-message recovery. It is reported REFUTED on the basis of activity-level content recall, which is a different metric measuring a different object (see `METRICS.md`). The analysis drifted from what was predicted, and sealing the predictions alone would never have caught that, because the drift was in the measurement rather than the hypothesis.

D2 is refuted either way, since `user_text` survival is 56.0% against a predicted ceiling of 30%, but the stated basis was wrong.

**Correction going forward:** every prediction in the unobserved set below is registered together with its metric, its threshold, and the file that will compute it. A prediction without a pre-committed measurement is not registered.

---

## Register split

The division is by **what has already been observed**, not by what the analysis script happened to check. Several predictions that no script formally evaluated already have visible answers in the outputs, and sealing those as pre-registered would repeat the original error in miniature.

### Group A: post-hoc. Results were visible before this sealing.

These are reported with the caveat that the register was not externally witnessed at the time they were tested. They remain useful as documented expectations, but carry no pre-registration weight.

| ID | Prediction | Where it was already visible |
|---|---|---|
| E1 | Journal mode stays rollback, no WAL | `prediction_outcomes.md`, HELD |
| E2 | `kanban.db` absent without delegation | capture file lists |
| E3 | Excluded application trees do not change | `static_trees_changed` in ground truth |
| W1 | Minimal write path is 4 changes | write-path analysis; **refuted and refined**: steady state is 3, composing to 5 with session start and 7 with a memory write |
| W2 | Writes are per turn, not batched | every diff shows `state.db` modified |
| D1 | Content remains in file bytes after deletion | `SURVIVAL.md` |
| D2 | Full content recovery below 30% | `SURVIVAL.md`, `user_text` 56.0%, REFUTED |
| D3 | Loss is contiguous, not scattered | pilot carve output (messages 7, 9, 10 lost together) |
| D4 | Freelist contributes under 30% of recovery | pilot: freelist carving recovered no conversation content |
| D5 | Reasoning survives better than user content | `SURVIVAL.md`, 64.9% against 56.0% |
| D6 | Recoverability decays with subsequent writes | `SURVIVAL.md` recovery window, 30.7% to 5.6% |
| M1 | Memory written as files, not rows | `memories\USER.md` in diffs |
| M3 | Memory survives deletion of its source session | partially visible via `file_event` detections |
| T1 | Ordering accuracy above 0.9 undeleted | `RESULTS.md`, tau 1.0 |
| T2 | Ordering degrades across deletion | zero rows recoverable after deletion |
| T3 | Timestamp accuracy within one second | `RESULTS.md` (note: p95 figures were wrong until the percentile fix) |
| N1 | Artifact set Jaccard above 0.8 | 1.000 across all 45 pairs |
| N2 | Content similarity lower than artifact similarity | every changed file differs in every run |
| X1 | Some activity class leaves no recoverable trace | timestamps, 0 of 418 |
| X3 | Tool return values not reconstructable | `SURVIVAL.md`, `tool_output` 50% and fragmentary |
| C1 | Compaction tombstones rather than deletes | NEEDS REVIEW, flagged rows `[0,0,0]` |

### Group B: genuinely unobserved. Sealed now with real pre-registration weight.

No result for these has been generated or seen. Each is registered with the metric that will decide it and the tool that will compute it.

| ID | Prediction | Metric | Refuted if | Computed by |
|---|---|---|---|---|
| W3 | A mid-turn process kill leaves the turn absent entirely rather than partially written | presence of any fragment of the killed turn in the post-kill database | any partial content recoverable | new probe, not yet built |
| M2 | Memory writes lag the turn that prompted them by at least one turn | difference between `memories/*.md` mtime and the `timestamp` of the row containing the remembered fact | median lag under one turn | new probe, not yet built |
| M4 | Memory files are bounded and mutate rather than append | byte size of `MEMORY.md` and `USER.md` over a session long enough to approach 2200 and 1375 characters | files grow past the limits, or only ever append | new probe, not yet built |
| C2 | Undo tombstones distinctly from compaction: `active=0` with `compacted=0` | flag pair on rows of an undone turn | rows removed entirely, or flags indistinguishable from compaction | manual undo scenario, never run |
| C3 | `sessions.rewind_count` increments on undo | value before and after an undo | remains zero | manual undo scenario, never run |
| T4 | Memory-derived events are the largest single source of timeline error | per-artifact-class timestamp deviation, memory events against all others | another class shows larger median deviation | `score.py` after M2 probe exists |
| N3 | Model choice does not change which files are written, only their contents | structural Jaccard between runs of the same scenario on two different models | Jaccard below 1.0 | `nondeterminism.py`, needs a second model |
| X2 | Streaming responses have no recoverable start time, only completion time | presence of any artifact carrying a response start timestamp | any start time recoverable | `extract_internal.py` review, not yet done |

**Eight of twenty-seven.** Smaller than the two-thirds claimed in an earlier draft of this split, which divided by what the analysis script checked rather than by what had been seen. The smaller figure is the honest one.

### Gated behind the scripted-versus-interactive check

Nothing in Group B can be claimed to generalise to real interactive use until the scripted corpus is validated against hand-driven sessions. That check has never been run. If the artifact footprints differ, every finding in this study is a finding about `hermes chat -Q -q` rather than about Hermes.

---

## Sealing procedure

1. Do not edit `predictions.md`. Its content is what was written before collection and it stays that way.
2. Hash both files:
   ```
   Get-FileHash predictions.md -Algorithm SHA256
   Get-FileHash SEALING.md -Algorithm SHA256
   ```
3. Record both hashes in the header of this file, with today's date.
4. Email both files and both hashes to Prof. Xu with a subject line stating plainly: prediction register sealed after collection, split by observation status.
5. The email body should say, in one sentence, that Group A predictions were visible before sealing and carry no pre-registration weight, and that Group B has not been evaluated.
6. Do not edit either file again.

## What to state in the paper

> A prediction register of twenty-seven falsifiable expectations was authored before data collection. The register was not externally witnessed prior to analysis; twenty-one predictions had already been evaluated when the register was formally sealed and are reported as post-hoc expectations rather than pre-registered hypotheses. The remaining eight, covering undo semantics, memory write timing, memory bounding, cross-model invariance and response start times, had not been evaluated at sealing and are reported as pre-registered. The analysis plan itself was not pre-registered, which permitted one instance of metric drift, documented in Section [X].

That paragraph costs a reviewer's confidence in nothing, because it tells them exactly what the register is worth. Concealing it would cost a great deal more if noticed.

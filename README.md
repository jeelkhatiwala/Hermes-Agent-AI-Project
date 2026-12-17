# Forensic Timeline Reconstruction of an AI Agent

Measuring what an investigator can recover from disk after a user deletes a conversation with a self-hosted AI agent.

**Target system:** Hermes Agent (Nous Research), v0.19.0, source verified at commit `fb8d824bcb7523808b6599425e0545eecc3d0190`
**Environment:** native Windows 11, Python 3.11.9, SQLite 3.45.1
**Model:** `claude-opus-4-8` via the Anthropic API, single model across all runs
**Corpus:** 67 runs, 15 scenarios, 3.4 GB, zero failed runs

---

## The question

When someone deletes a conversation with an AI agent, what survives on disk, and can the sequence of events be reconstructed from it?

## The method

Two phases, kept strictly apart.

**Phase one** drives the agent through scripted scenarios, capturing the complete state directory after every single turn. This produces an exact activity log plus observed filesystem deltas, generated independently of one another.

**Phase two** works from the seized disk state alone, with no access to the activity log, and reconstructs a timeline. That reconstruction is then scored against the sealed log. The gap between the two is the result.

The differential approach follows Garfinkel's method and the design endorsed by the advisor from Gruber & Hilgert's OpenClaw study: snapshot, perform one activity, snapshot again, attribute the delta.

---

## Headline findings

Each links to the evidence that produced it.

**Deletion destroys structure while partially preserving content.** After `hermes sessions delete`, zero conversation rows remain queryable through SQL. Everything recovered comes from raw bytes in freed pages, as unordered fragments with no row identity. → `survival/SURVIVAL.md`

**Timestamps never survive. 0 of 418, at every measurable threshold.** They are stored as binary floats, so no string exists to carve. An examiner can sometimes recover *what* an agent did and never *when*. For a study named timeline reconstruction, this is the answer. → `survival/SENSITIVITY.md`

**The recovery window closes with continued use.** Roughly 31% of the execution record survives immediate seizure, falling to about 5.6% after the agent keeps working. Seize the machine promptly or lose the evidence. → `survival/SURVIVAL.md`, recovery window section

**Recoverability is a property of the build, not the software.** `secure_delete` is 0 on this Windows SQLite 3.45.1 build, so freed pages retain content. The identical version compiled for Debian reports 1 and wipes them. Same version string, opposite forensic outcome. → `provenance/`, `probe_deletion.py` output

**Hermes never uses WAL on this configuration.** It refuses to enable write-ahead logging when the linked SQLite carries the known WAL-reset bug, which 3.45.1 does. No `-wal` or `-shm` files exist, so WAL frame history is unavailable as evidence. → source at `hermes_state.py`, `is_sqlite_wal_reset_vulnerable()`

**Standard carving looks in the wrong place.** Freelist walking, which most SQLite carvers implement, recovered zero conversation content. All recovered conversation came from unallocated space inside pages still in use. → `carve_freelist.py` output

**The agent does ~4.5× more model work than the conversation shows.** 456 API calls against 102 tool calls across the corpus. The excess is auxiliary: session titling, compression, memory review. None appears as a conversation turn. → `internal/_corpus_summary.json`

**Structural and allocation layers are deterministic; content is not.** Identical scenarios write identical file sets at identical sizes, with completely different bytes inside. This extends the prior finding by identifying allocation as a separate deterministic layer. → `nondeterminism/NONDETERMINISM.md`

**The write path is compositional.** Steady state is 3 files per turn (`state.db`, `agent.log`, `errors.log`), plus 2 lock files on session creation, plus 2 more when a memory is written. Memory formation is detectable from filesystem deltas alone. → write-path analysis in `groundtruth/`

---

## Repository map

### Data produced by the study

| Directory | Contents |
|---|---|
| `captures/` | Raw capture data. One directory per run, one subdirectory per capture point (`cap_000_pre`, `cap_001_turn`, …). Each holds a byte-for-byte copy of the entire agent state directory at that moment. 3.4 GB. `captures/baseline/clean_state/` is the snapshot every run resets to. |
| `groundtruth/` | One JSON per run: the exact activity log, every capture manifest with per-file hashes, computed diffs, environment record, pacing record, and verification results. **This is the sealed truth. Phase two must never read it.** |
| `evidence/` | Phase two input. The final seized state only, with the activity log and capture sequence deliberately withheld, plus the reconstruction outputs. |
| `internal/` | Per-run internal execution traces extracted from captured artifacts: tool calls with literal arguments, results, exit codes, reasoning traces, token counts. Plus `_corpus_summary.json`. |
| `scoring/` | Reconstruction scoring: `RESULTS.md`, `results_by_run.csv`, `results_by_scenario.csv`, `recovery_distribution.csv`, `prediction_outcomes.md`. |
| `survival/` | **The main results.** `SURVIVAL.md` (per artifact class), `SENSITIVITY.md` (two-sweep parameter analysis), plus per-run JSON and CSVs. |
| `nondeterminism/` | Three-layer variation analysis across repeated identical scenarios. |
| `provenance/` | Environment records per run, the collection ledger, acquisition test results, and the AI-assistance disclosure log. |
| `logs/` | Timestamped logs from every `go.ps1` invocation. |
| `workdir/` | The directory Hermes is launched from. Deliberately empty of personal files. |

### Collection tooling

| File | Role |
|---|---|
| `go.ps1` | **Single entry point.** Clears stale locks, resumes from the ledger, retries on failure, logs everything. `.\go.ps1` is the only command needed to collect. |
| `collect.py` | Runs plans unattended, resets to the clean snapshot between runs, resumable. Marks a run failed if its canaries did not verify. |
| `harness.py` | Runs one scenario. Captures atomically after every turn using hardlinks for unchanged files. Writes the ground truth log. Every activity carries a unique canary so a capture can be verified rather than assumed. |
| `profiles.py` | Target profile abstraction. Hermes is verified; Claude Code, Codex, OpenCode and OpenClaw are unverified templates that the harness refuses to collect against without an override. |
| `discover.py` | Adds a new target by observation: plants a marker, runs a turn, diffs the filesystem, locates the marker, reads the schema. Never by assumption. |
| `prompt_corpus.py` | 149 prompts across 12 personas plus pattern-of-interest, encoding-stress and boundary tiers. **Not yet wired into any scenario.** |
| `scaffold.ps1` | Creates the directory structure. |

### Analysis tooling

| File | Role |
|---|---|
| `survival.py` | **The main result tool.** Compares pre- and post-deletion databases per artifact class. `--sensitivity` runs the two-sweep parameter analysis. |
| `extract_internal.py` | Parses the agent's internal execution trace from captured artifacts. |
| `reconstruct.py` | Phase two. Infers schema from the database with no prior knowledge. Five output formats including log2timeline l2tcsv. Refuses any path inside `groundtruth/`. |
| `score.py` | Scores a reconstruction against ground truth. The only tool permitted to read both sides. |
| `analyse.py` | Batch: packages evidence, reconstructs, scores, aggregates, checks predictions. |
| `nondeterminism.py` | Structural, allocation and content variation across repeated runs. |
| `carve_freelist.py` | Recovers deleted content from a captured database: freelist walk plus differential extraction. |
| `probe_deletion.py` | Library-level `secure_delete` behaviour. |
| `probe_real_deletion.py` | Two-stage before/after measurement of a real deletion. |
| `acquisition_test.py` | Confirms the acquisition method. Already answered: plain byte copy works on live locked files. |

### Documents

| File | Purpose |
|---|---|
| `README.md` | This file. |
| `METRICS.md` | **Read before interpreting any number.** Defines the two measurements, explains why they diverge, states which to prefer. |
| `SEALING.md` | Prediction register sealing statement and the split by observation status. |
| `predictions.md` | The 27-prediction register as written before collection. Not to be edited. |
| `HANDOFF_BRIEF.md` | Complete project state including every known defect. |
| `RUNBOOK.md` | Day-to-day operating instructions. |
| `setup_guide.md` | Installing and configuring the target from scratch. |
| `hermes_timeline_reconstruction_plan.md` | The research plan. |

---

## Which numbers to trust

This section exists because several figures were reported before the code producing them was checked. It is deliberately explicit.

**Trust these.** Everything in `survival/`, the environment findings, the internal execution trace, the write-path decomposition, and the nondeterminism results. All were verified after the defects listed below were fixed.

**Do not trust content recall in `scoring/RESULTS.md`.** It searches for an activity's distinctive words anywhere across all recovered text, including fragments of the agent's own 17,000-character system prompt. It reports 1.0 for full deletions where zero rows survive. It is an upper bound on detection, not a measure of recovery. `METRICS.md` explains this. **Prefer the survival figures wherever they disagree.**

**Quote survival percentages with both parameters.** Eligibility threshold and probe length. `survival/SENSITIVITY.md` gives the reportable ranges. Absolute figures move; the orderings do not.

**One ordering claim is threshold-dependent.** "Nothing remains queryable" holds at probe lengths of 16 characters or more. At 8 and 12 there are 1 to 2 coincidental matches.

**The class-survival table conflates class with length.** `agent_text` reads 19.8% across all lengths but 54.2% when restricted to artifacts of 32 characters or more. Artifact length appears to be the dominant predictor and class a partial proxy for it. **A length-controlled analysis has not been run and this caveat stands until it is.**

### Defects found and fixed

Six, all in analysis code, all producing output that was reported before being checked: a canary regex that truncated four-segment tokens; a content-recall metric matching common words against the system prompt; aware mode silently producing no scores; session contamination counting non-deleted sessions as recovered; a backwards before/after pairing that inverted the `delayed_seizure` result; and a percentile calculation using `int()` instead of `ceil()`, which returned the minimum as the 95th percentile for small samples.

A seventh was found in the sensitivity analysis itself: the parameter it swept controlled artifact eligibility, not match strictness, so the sweep measured population composition while being presented as a robustness check. Rebuilt as two separate sweeps.

---

## Requirements

Python 3.11 with the standard library only. No script in this repository needs a third-party package.

Collection also needs native Windows 11 with PowerShell, a local Hermes Agent install (v0.19.0 was used) and an Anthropic API key. Use a key you are willing to discard, for the reason given in `setup_guide.md`.

---

## Reproducing

```powershell
$py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

# Collect
.\go.ps1

# Analyse
& $py extract_internal.py --all
& $py analyse.py
& $py survival.py
& $py survival.py --sensitivity
& $py nondeterminism.py
```

Full setup from scratch is in `setup_guide.md`.

---

## Limitations

Single model, single operating system, single agent. No cross-model or cross-platform data exists, so the assumption that persistence is model-independent is stated but untested.

The corpus is not longitudinal. Sessions were separated by seconds standing in for hours. Page reuse depends on write history, so deletion findings carry that caveat. Recorded in the pacing block of every ground truth file.

The evidence boundary is the agent's home directory. The agent's tool calls reach outside it: `search_files` returned paths from the study's own capture tree and `rm` deleted a file in the project folder.

The reset snapshot contained a 200 KB `state.db` from a test session, so every run resets to a database holding one seed session rather than an empty one. Consistent and reproducible, but it is the starting condition.

Method is weaker than the prior work in one respect: Gruber & Hilgert captured full disk images and used DFXML, Sleuthkit and `idifference2.py`, detecting filesystem-level metadata this study does not capture.

Only one deletion level was tested: deleting a single conversation while the agent remains installed. Deleting the agent entirely, or wiping its directory, is untested.

---

## Open items

**Needs the researcher:**
1. Seal the prediction register with the advisor. Procedure in `SEALING.md`. Eight of 27 predictions remain genuinely unobserved and carry real pre-registration weight; the rest are post-hoc.
2. Resolve the scope question with the advisor: focused single-agent study, or a broader model across several self-hosted agents.
3. Decide the framing. The strongest available claims are the durability measurement, which fills a gap Gruber & Hilgert explicitly name, and the soft-delete versus hard-delete architectural contrast between OpenClaw and Hermes.
4. Show the `pattern_of_interest` prompt tier to the advisor before it appears in results.

**Analysis, on data already held:**
5. Length-controlled survival analysis, to establish whether length or class is the mechanism.
6. Fix or remove content recall from `RESULTS.md`.
7. Investigate `deletion_route_prune`: three runs deleted nothing. Check `hermes sessions prune --help`.

**Needs new collection:**
8. Undo and retry scenario, run manually. Blocks predictions C2 and C3.
9. Scripted-versus-interactive validity check. **Until this runs, every finding is a finding about `hermes chat -Q -q` rather than about Hermes.**
10. More `delayed_seizure` runs. The 25-point decay figure rests on three.
11. Phase 1b instrumented capture, to compare against the artifact-derived trace.

**Literature:**
12. LangurTrace (FSI:DI vol 54, art 301987), Studiawan (arXiv:2505.03100) and Murtuza (arXiv:2603.23996) remain unread in full.

---

## Prior work

Gruber, J. & Hilgert, J-N., "Foundations for Agentic AI Investigations from the Forensic Analysis of OpenClaw," arXiv:2604.05589. Read in full. Establishes the differential method for agent forensics and proposes a five-plane artifact taxonomy. OpenClaw **soft-deletes**, renaming transcripts with a `.deleted.<timestamp>` suffix; Hermes **hard-deletes** SQLite rows. That contrast is the strongest positioning available. Their stated limitations name this study's contribution directly: they did not assess evidence durability over time, and called for hands-on analysis of additional agentic systems.

---

## Related publication

Earlier work from the same research line, on the reliability of AI-assisted forensic analysis:

J. P. Khatiwala, D. K. N. Addai and W. Xu, "Evaluating the Reliability of Digital Forensic Evidence Discovered by Large Language Model: A Case Study," 2025 IEEE 49th Annual Computers, Software, and Applications Conference (COMPSAC), 2025. DOI: [10.1109/COMPSAC65507.2025.00138](https://doi.org/10.1109/COMPSAC65507.2025.00138)

---

## Disclosure

AI assistance was used for literature search, code authoring and drafting throughout. Records are kept in `provenance/` so an accurate disclosure can be produced at submission.

---

## How to cite

Citation metadata is in `CITATION.cff`. On GitHub, the "Cite this repository" button in the sidebar produces APA and BibTeX entries from it.

---

## License

Released under the MIT License. See `LICENSE`.

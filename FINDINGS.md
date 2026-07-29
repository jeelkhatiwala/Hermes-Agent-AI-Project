# Results

Hermes Agent v0.19.0, Windows 11, SQLite 3.45.1, claude-opus-4-8.
67 runs, 15 scenarios, 0 failures. 22 full deletions scored.

---

## 1. What survives deleting a conversation

Artifact-level, contiguous match ≥16 characters. Adjusted figures reweight
each class to a common length distribution, because artifact length is itself
a strong predictor (see §2).

| Artifact | n | Raw | Length-adjusted |
|---|---|---|---|
| exit_code | 15 | 100.0% | 100.0% |
| tool_output | 18 | 50.0% | 80.6% |
| call_id | 59 | 61.0% | 61.0% |
| user_text | 141 | 58.9% | 60.5% |
| reasoning | 71 | 69.0% | 58.9% |
| tool_name | 27 | 55.6% | 55.6% |
| tool_argument | 63 | 60.3% | 32.7% |
| agent_text | 163 | 20.9% | 22.3% |
| **timestamp** | **400** | **0.0%** | **0.0%** |

Median across 22 full deletions: **29.3%**

**Nothing is queryable. Zero, every class.** All recovery is from freed pages.

**Agent replies survive three times worse than user prompts at equal length.**
22.3% against 60.5% after adjustment, and the gap holds inside every length
bin: at 64–127 characters, 33.3% against 59.8%; at 128–511, 13.6% against
66.7%. Mechanism unresolved.

## 2. Length predicts survival, inversely

557 artifacts, timestamps excluded.

| Length (chars) | n | Survives |
|---|---|---|
| 0–15 | 42 | 71.4% |
| 16–31 | 80 | 66.2% |
| 32–63 | 130 | 53.1% |
| 64–127 | 188 | 51.1% |
| 128–511 | 102 | 30.4% |
| 512+ | 15 | 0.0% |

Monotonic, no exceptions. **Shorter artifacts survive better.** A short string
needs one intact fragment; a long one needs a long contiguous run to survive
the B-tree rebalance that follows deletion.

Length accounts for 44% of the apparent differences between artifact classes:
spread falls from 79.1 points uncontrolled to 44.0 points within length bins.

## 3. Recovery window

| Seizure point | Survives | n |
|---|---|---|
| Immediately after deletion | 30.7% | 30 |
| After continued agent use | 5.6% | 3 |

Decay: **25.1 percentage points.**

## 4. Timestamps

0 of 418, every scenario, every threshold. Stored as binary floats, so no string exists to carve.

**What** an agent did is partially recoverable. **When** is not.

## 5. Environment

| Property | Value |
|---|---|
| Journal mode | `delete` (rollback), never WAL |
| `-wal` / `-shm` files | none exist |
| `secure_delete` (Windows build) | 0 → freed pages retain content |
| `secure_delete` (Debian build, same version) | 1 → freed pages wiped |
| Deletion | `DELETE FROM`, no `VACUUM` |

Same SQLite version, opposite outcome. Recoverability depends on the build, not the software.

## 6. Write path

| Event | Files changed |
|---|---|
| Turn (steady state) | 3 — `state.db`, `agent.log`, `errors.log` |
| + session creation | +2 lock files |
| + memory write | +2 (`.md` and its `.lock`) |

Idle baseline: 0 changes over 30 minutes, 12 samples.

Memory formation is detectable from file deltas without reading the database.

## 7. Agent internals

| Measure | Value |
|---|---|
| Internal events extracted | 927 |
| Tool calls | 102 across 8 tools |
| API calls (from logs) | 456 |
| Ratio | 4.5× more model work than the conversation shows |

Tools: memory 38, terminal 30, write_file 8, read_file 7, execute_code 6, skill_manage 6, patch 4, search_files 3.

`execute_code` and `skill_manage` were never scripted. The agent wrote itself a skill: `skills/productivity/csv-column-total/SKILL.md`.

## 8. Nondeterminism, 10 identical runs

| Layer | Result |
|---|---|
| Which files written | identical, Jaccard 1.000 |
| File sizes | identical, `state.db` 204,800 bytes, SD 0 |
| File contents | all 10 hashes distinct |

Structure and allocation are deterministic. Content is not.

## 9. Standard carving fails

Freelist walking, the textbook method, recovered **zero** conversation content. Freed pages held only the system prompt and bundled skills. All recovered conversation came from unallocated space inside pages still in use.

---

## How

Snapshot the agent's state directory, run one scripted turn, snapshot again, attribute the delta. Every turn carries a unique marker so a capture is verified rather than assumed. Reset to a clean snapshot between runs.

Then delete the session and compare the before and after databases, per artifact, by raw byte search.

Reconstruction runs blind: it reads only the seized disk state, never the activity log, and is scored against it afterwards.

## Tools used

Hermes v0.19.0 pinned. Anthropic API. Python 3.11.9 with SQLite 3.45.1. Custom harness for capture and differential analysis. No third-party forensic tooling; output is written in log2timeline `l2tcsv` format for comparability.

## Caveats

Single model, single OS, single agent. Sessions compressed in time, not longitudinal. One deletion route tested (`sessions delete`); `sessions prune` deleted nothing in 3 runs and is unexplained. Decay figure rests on 3 runs. Scripted sessions have not yet been validated against interactive ones.

Absolute percentages move with the match threshold; the orderings do not. Full sweep in `survival/SENSITIVITY.md`.

An earlier draft reported that agent reasoning outlives the user's own words. That was a length artifact and does not survive adjustment: user text 60.5% against reasoning 58.9%, a difference within noise. Full analysis in `survival/LENGTH_SURVIVAL.md`.

## Prior work

Gruber & Hilgert (arXiv:2604.05589) analysed OpenClaw, which **soft-deletes** (renames the transcript file). Hermes **hard-deletes** SQLite rows. They state two gaps this fills: they did not assess evidence durability over time, and called for analysis of additional agentic systems.

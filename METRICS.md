# Metrics: what each number measures

This document exists because two figures in the results appear to contradict each other and do not. Anyone reading `RESULTS.md` and `SURVIVAL.md` together will notice that one reports content recall of 0.97 for deleted sessions while the other reports 30.6% median survival. Both are correct. They measure different objects on different populations.

Defining them here, before a reviewer raises it, is cheaper than defending it afterwards.

---

## The two measurements

### Activity detection (`RESULTS.md`)

**Unit:** one scripted activity, meaning one prompt sent to the agent.
**Question:** can we tell, from the seized disk, that this activity happened?
**Population:** activities in the ground truth log, typically 3 to 13 per run.
**Recovered if:** any recovered event anywhere in the reconstruction contains enough of the activity's distinctive vocabulary.

This is a **detection** measure. It answers whether an investigator could establish that an interaction occurred.

### Artifact survival (`SURVIVAL.md`)

**Unit:** one recorded artifact, meaning a single field the agent wrote — a tool argument, a call id, an exit code, a timestamp, one message body.
**Question:** can this specific recorded value be read back from the seized disk?
**Population:** every artifact in the pre-deletion database belonging to the deleted session, typically 14 to 82 per run.
**Recovered if:** a contiguous string of at least the threshold length from that exact artifact is present in the after-database bytes.

This is a **reconstruction** measure. It answers whether an investigator could recover what was actually recorded.

---

## Why the numbers diverge

Three reasons, in order of size.

**Timestamps dominate the survival population and never survive.** 418 of roughly 1,000 scored artifacts are timestamps, and 0 of 418 are recoverable at any threshold where they are measurable. They are stored as binary floats, so no string exists to carve. Detection never scores timestamps at all, because an activity is detected through its text. Removing timestamps alone moves survival from roughly 30% to roughly 53%, which is exactly what the sensitivity sweep shows when the threshold rises past 16 characters and timestamps drop out of scope.

**Detection needs one hit; reconstruction needs the specific one.** An activity's vocabulary may appear in the user's message, the agent's reply, the reasoning trace, or a tool argument. Any one of those surviving detects the activity. Survival scores each of those fields separately, so three of four failing still counts as three failures.

**The populations differ.** Detection scores 3 to 13 activities per run. Survival scores 14 to 82 artifacts. They are not subsets of one another.

---

## How to state this in the paper

Do not present them as one number. State both, with their units.

> Activity-level detection remained high after deletion: recovered fragments were sufficient to establish that a given interaction had occurred in most runs. Artifact-level reconstruction was substantially lower, at a median of 30.6% across full deletions, and reached 0% for timestamps in every run. An investigator can therefore often establish **that** an interaction occurred while being unable to recover **what** was recorded about it, and in no case could recover **when**.

That sentence is the honest synthesis and it is a stronger claim than either figure alone.

---

## Threshold dependence

Every absolute survival percentage moves with the contiguous-match threshold and must be quoted with it. The reportable band is 8 to 16 characters, where the eligible artifact population varies by under 4% (1003 artifacts at 8, 959 at 16). Above 16 characters, short artifact classes leave the population entirely — `tool_name` and `exit_code` at 16, `timestamp` at 20, `call_id` at 32 — and apparent survival rises for reasons unrelated to recoverability.

Orderings do not move with the threshold and can be stated flatly:

- Nothing survives in queryable form, at any threshold.
- Timestamps never survive, at any threshold where they are measurable.
- Immediate seizure exceeds delayed seizure, at every threshold.
- Reasoning traces outlive agent replies, at every threshold.
- Tool arguments outlive the agent's account of using them, at every threshold.

---

## Known limitation in the detection metric

The content-detection measure searches for an activity's distinctive vocabulary across the concatenated text of all recovered events. Because the haystack includes fragments of the agent's own system prompt, common words can match text unrelated to the activity. The stopword list mitigates this but does not eliminate it, and the 0.6 vocabulary-fraction threshold was chosen by the analyst without external justification.

Detection figures should therefore be read as an **upper bound** on what an investigator could establish. The survival figures do not share this weakness, because they require a contiguous string from the specific artifact rather than scattered words from anywhere.

Where the two disagree, prefer the survival figure.

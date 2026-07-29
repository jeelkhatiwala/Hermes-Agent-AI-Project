# deletion_route_prune_r01_20260729_011721

2 prompts · 0 tool calls · session deleted

## What happened, turn by turn

### Turn 1  ·  2026-07-29 05:18:46

**Asked:**

> Please note this reference: CNRY-DELETION-001-B0E892.

**Reasoning (internal, not shown to the user):**

> The user has provided a reference code that looks like a canary token, but there's nothing actionable here—they're just asking me to note it, not to perform any deletion or other action. I'll acknowledge that I've noted the reference.

**Replied:**

> Noted: CNRY-DELETION-001-B0E892. I've got it recorded for this conversation. Let me know what you'd like to do with it.

**Wrote to disk:** 5 file(s) plus 539 bundled skill files (agent materialising its state directory)

- `logs\.__agent.lock`
- `logs\.__errors.lock`
- `logs\agent.log`
- `logs\errors.log`
- `state.db`

---

### Turn 2  ·  2026-07-29 05:19:19

**Asked:**

> My project code name is CNRY-DELETION-002-8EFBC6.

**Reasoning (internal, not shown to the user):**

> The user is providing another reference code that appears to be a canary token, so I'll just note it and move on.

**Replied:**

> Noted: your project code name is CNRY-DELETION-002-8EFBC6. I now have both references on file for this conversation: - Reference: CNRY-DELETION-001-B0E892 - Project code name: CNRY-DELETION-002-8EFBC6 What would you like to work on?

**Wrote to disk:** 3 file(s)

- `logs\agent.log`
- `logs\errors.log`
- `state.db`

---

## Deletion

Session `-` deleted at 2026-07-29 05:19:40 via `delete_via_prune`.

Messages still readable by SQL afterwards: **4**

## Recovered after deletion

4 of 10 artifacts (40%). None readable via SQL; all from freed pages.

| Artifact type | Original value | Recovered |
|---|---|---|
| agent_text | `Noted: CNRY-DELETION-001-B0E892. I've got it recorded for this conversation. Let me know w …` | **no** |
| agent_text | `Noted: your project code name is CNRY-DELETION-002-8EFBC6. I now have both references on f …` | **no** |
| reasoning | `The user has provided a reference code that looks like a canary token, but there's nothing …` | yes, still in the database |
| reasoning | `The user is providing another reference code that appears to be a canary token, so I'll ju …` | yes, still in the database |
| timestamp | `1785302340.86844` | **no** |
| timestamp | `1785302346.5565343` | **no** |
| timestamp | `1785302374.190337` | **no** |
| timestamp | `1785302378.124051` | **no** |
| user_text | `Please note this reference: CNRY-DELETION-001-B0E892.` | yes, still in the database |
| user_text | `My project code name is CNRY-DELETION-002-8EFBC6.` | yes, still in the database |

### Summary by type

| Type | Total | Recovered | Lost | Rate |
|---|---|---|---|---|
| agent_text | 2 | 0 | 2 | 0% |
| reasoning | 2 | 2 | 0 | 100% |
| timestamp | 4 | 0 | 4 | 0% |
| user_text | 2 | 2 | 0 | 100% |

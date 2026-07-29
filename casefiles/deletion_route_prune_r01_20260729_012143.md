# deletion_route_prune_r01_20260729_012143

2 prompts · 0 tool calls · session deleted

## What happened, turn by turn

### Turn 1  ·  2026-07-29 05:23:08

**Asked:**

> Please note this reference: CNRY-DELETION-001-75CE4C.

**Reasoning (internal, not shown to the user):**

> I'm seeing what looks like a canary token for a deletion test, so I should just acknowledge it without taking any action.

**Replied:**

> Noted: CNRY-DELETION-001-75CE4C. I've got that reference. Let me know what you'd like to do with it or how I can help.

**Wrote to disk:** 5 file(s) plus 539 bundled skill files (agent materialising its state directory)

- `logs\.__agent.lock`
- `logs\.__errors.lock`
- `logs\agent.log`
- `logs\errors.log`
- `state.db`

---

### Turn 2  ·  2026-07-29 05:23:40

**Asked:**

> My project code name is CNRY-DELETION-002-1FE223.

**Replied:**

> Got it. Noted your project code name: CNRY-DELETION-002-1FE223. What would you like to work on?

**Wrote to disk:** 3 file(s)

- `logs\agent.log`
- `logs\errors.log`
- `state.db`

---

## Deletion

Session `-` deleted at 2026-07-29 05:23:59 via `delete_via_prune`.

Messages still readable by SQL afterwards: **4**

## Recovered after deletion

3 of 9 artifacts (33%). None readable via SQL; all from freed pages.

| Artifact type | Original value | Recovered |
|---|---|---|
| agent_text | `Noted: CNRY-DELETION-001-75CE4C. I've got that reference. Let me know what you'd like to d …` | **no** |
| agent_text | `Got it. Noted your project code name: CNRY-DELETION-002-1FE223. What would you like to wor …` | **no** |
| reasoning | `I'm seeing what looks like a canary token for a deletion test, so I should just acknowledg …` | yes, still in the database |
| timestamp | `1785302602.0663419` | **no** |
| timestamp | `1785302607.8827543` | **no** |
| timestamp | `1785302635.2754583` | **no** |
| timestamp | `1785302637.8411548` | **no** |
| user_text | `Please note this reference: CNRY-DELETION-001-75CE4C.` | yes, still in the database |
| user_text | `My project code name is CNRY-DELETION-002-1FE223.` | yes, still in the database |

### Summary by type

| Type | Total | Recovered | Lost | Rate |
|---|---|---|---|---|
| agent_text | 2 | 0 | 2 | 0% |
| reasoning | 1 | 1 | 0 | 100% |
| timestamp | 4 | 0 | 4 | 0% |
| user_text | 2 | 2 | 0 | 100% |

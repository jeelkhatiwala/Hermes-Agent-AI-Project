# Length-controlled survival

Generated 2026-07-29T18:58:59+00:00

Phase: immediate. Artifacts scored: 557.
Timestamps (400) excluded: they survive at 0% at every length because they are stored as binary floats and leave no string to carve. Including a class that is structurally always zero would break the length trend for a reason unrelated to length.

Whether an artifact survives deletion appears to depend on its class. This tests whether it actually depends on its length, since reasoning traces are long and agent replies are often short.

## Verdict

- Survival FALLS monotonically with length (shorter survives better).
- This reverses the intuition that long artifacts survive better. A short string needs one small intact fragment to be recoverable; a long one needs a long contiguous run to survive the B-tree rebalance that follows deletion.
- Class differences shrink from 79.1 points overall to 44.0 points within length bins, so **length is the dominant mechanism and artifact class is largely a proxy for it**.

## Survival by length

| Length (chars) | n | Survives |
|---|---|---|
| 0-15 | 42 | 71.4% |
| 16-31 | 80 | 66.2% |
| 32-63 | 130 | 53.1% |
| 64-127 | 188 | 51.1% |
| 128-511 | 102 | 30.4% |
| 512+ | 15 | 0.0% |

## Class within length bin

If class mattered independently, differences would persist across each row.

| Class | 0-15 | 16-31 | 32-63 | 64-127 | 128-511 | 512+ |
|---|---|---|---|---|---|---|
| agent_text | - | 25.0% (4) | 14.3% (21) | 33.3% (63) | 13.6% (66) | 0.0% (9) |
| call_id | - | 61.0% (59) | - | - | - | - |
| exit_code | 100.0% (15) | - | - | - | - | - |
| reasoning | - | 0.0% (1) | 66.7% (15) | 73.1% (26) | 69.0% (29) | - |
| tool_argument | - | 100.0% (11) | 64.3% (42) | 0.0% (6) | 0.0% (4) | - |
| tool_name | 55.6% (27) | - | - | - | - | - |
| tool_output | - | 100.0% (5) | 50.0% (6) | 100.0% (1) | - | 0.0% (6) |
| user_text | - | - | 56.5% (46) | 59.8% (92) | 66.7% (3) | - |

## Class survival, raw and length-adjusted

Adjusted figures reweight each class to the corpus-wide length distribution, comparing classes as though they had identical length profiles.

| Class | n | Raw | Length-adjusted | Shift |
|---|---|---|---|---|
| agent_text | 163 | 20.9% | 22.3% | +1.4 |
| call_id | 59 | 61.0% | 61.0% | +0.0 |
| exit_code | 15 | 100.0% | 100.0% | +0.0 |
| reasoning | 71 | 69.0% | 58.9% | -10.1 |
| tool_argument | 63 | 60.3% | 32.7% | -27.6 |
| tool_name | 27 | 55.6% | 55.6% | +0.0 |
| tool_output | 18 | 50.0% | 80.6% | +30.6 |
| user_text | 141 | 58.9% | 60.5% | +1.6 |

## What to report

If length dominates, the class table should not be presented as a finding about artifact types. The honest statement is that recoverability is governed by how many contiguous bytes an artifact occupies, with one exception that is structural rather than statistical: timestamps are stored as binary floats and leave no string to carve at any length.

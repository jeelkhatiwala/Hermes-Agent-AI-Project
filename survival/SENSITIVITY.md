# Sensitivity analysis

Generated 2026-07-29T16:38:29+00:00

Two parameters govern whether an artifact counts as recovered, and an earlier version of this analysis conflated them into one. They are separated here.

- **Strictness**: how many contiguous characters must be found.
- **Eligibility**: how long an artifact must be to be scored at all.

Only the first is a robustness question. The second changes which artifact classes are in the population, and raising it removes timestamps, which never survive, so survival appears to improve for reasons that have nothing to do with recoverability.

## Sweep A: strictness (population fixed at >= 32 chars)

| Probe chars | Artifacts | Median | Immediate | After use | Tool args | Reasoning | Agent text | User text |
|---|---|---|---|---|---|---|---|---|
| 8 | 460 | 76.9% | 83.3% | 44.4% | 81.1% | 82.9% | 73.8% | 68.0% |
| 12 | 460 | 69.2% | 74.2% | 33.3% | 81.1% | 76.3% | 69.6% | 62.0% |
| 16 | 460 | 69.2% | 71.4% | 22.2% | 81.1% | 73.7% | 67.9% | 56.0% |
| 20 | 460 | 69.2% | 69.2% | 22.2% | 75.5% | 68.4% | 67.3% | 56.0% |
| 24 | 460 | 69.2% | 69.2% | 22.2% | 75.5% | 68.4% | 63.1% | 56.0% |
| 32 | 460 | 63.6% | 65.5% | 22.2% | 64.2% | 65.8% | 54.2% | 56.0% |

The artifact count is identical on every row by construction. Any movement in the percentages is caused by match strictness alone, which is what a robustness check should isolate.

## Sweep B: eligibility (probe is the full artifact)

| Min length | Eligible | Median | Immediate | After use | Timestamps | Classes dropped |
|---|---|---|---|---|---|---|
| 8 | 1003 | 30.8% | 32.0% | 5.6% | 0.0% | - |
| 12 | 979 | 30.6% | 30.7% | 5.6% | 0.0% | - |
| 16 | 959 | 30.6% | 30.7% | 5.6% | 0.0% | tool_name;exit_code |
| 20 | 541 | 53.3% | 54.2% | 10.0% | None% | timestamp;tool_name;exit_code |
| 24 | 540 | 53.3% | 54.2% | 10.0% | None% | timestamp;tool_name;exit_code |
| 32 | 460 | 50.0% | 51.7% | 11.1% | None% | timestamp;tool_name;exit_code;call_id |

This sweep does not test robustness. It documents which artifact classes are measurable at each eligibility threshold, and shows that the apparent improvement at higher thresholds is the removal of timestamps from the population.

## What holds regardless of either parameter

- **Timestamps never survive.** 0% wherever they are measurable. Structural: stored as binary floats, so no string exists to carve.
- **The recovery window closes with continued use**, at every strictness setting.
- **Reasoning outlives replies**, at every strictness setting.

## Correction notice

A previous version of this document claimed that raising the threshold made each match stricter. It did not. The scorer returned the entire artifact string whenever it passed the length gate, so the parameter varied eligibility only. Survival percentages were consequently frozen across thresholds 8 to 24, which was visible in the output and should have been the tell. Sweep A is the corrected experiment.

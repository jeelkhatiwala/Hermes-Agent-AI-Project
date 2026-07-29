# What survives deletion

Generated 2026-07-29T18:58:58+00:00

Deletion runs analysed: 33

Every artifact is scored by whether a distinctive contiguous string of at least 16 characters can still be found. Queryable means SQL can still see it. Carved means it is absent from the tables but still present in the file's bytes. Lost means neither.

## By artifact class

| Artifact | n | Queryable | Carved | Lost | Survives |
|---|---|---|---|---|---|
| tool_argument | 64 | 0 | 39 | 25 | 60.9% |
| call_id | 60 | 0 | 36 | 24 | 60.0% |
| tool_output | 18 | 0 | 9 | 9 | 50.0% |
| user_text | 150 | 0 | 84 | 66 | 56.0% |
| agent_text | 172 | 0 | 34 | 138 | 19.8% |
| reasoning | 77 | 0 | 50 | 27 | 64.9% |
| timestamp | 418 | 0 | 0 | 418 | 0.0% |

## Across runs

- **Full deletions** (22 runs, every session removed): median 29.3%
- Partial deletions (11 runs, some sessions remained): median 30.6%

Full deletions are the honest measure. In partial runs the surviving sessions keep live data in the same file, which raises apparent recovery for reasons unrelated to deletion.

- Median across all runs: 30.6%
- Range: 0.0% to 50.0%
- Runs where SQL could still read any conversation row: 11 of 33

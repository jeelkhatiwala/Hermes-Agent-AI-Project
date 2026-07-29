# Nondeterminism

Generated 2026-07-29T18:59:00+00:00

Bundled skills tree: excluded.

Variation is measured at three layers because they behave differently and a single figure hides that.

| Scenario | Runs | Structural Jaccard | Distinct path sets | Files identical in size | File-captures differing in bytes |
|---|---|---|---|---|---|
| aged_database_deletion | 5 | 1.0 | 1 | 557/560 | 9/9 |
| complex_task_skill | 3 | 1.0 | 1 | 556/561 | 17/29 |
| delayed_seizure | 3 | 0.8095 | 2 | 559/562 | 9/15 |
| delegation | 3 | 1.0 | 1 | 557/560 | 9/15 |
| deletion_recovery | 10 | 0.842 | 2 | 559/564 | 15/27 |
| deletion_route_prune | 7 | 0.5787 | 4 | 566/570 | 8/12 |
| long_session_compaction | 3 | 0.8889 | 2 | 557/560 | 39/78 |
| memory_formation | 5 | 1.0 | 1 | 558/562 | 12/21 |
| memory_lifecycle | 3 | 1.0 | 1 | 558/562 | 20/35 |
| natural_conversation | 5 | 1.0 | 1 | 557/560 | 12/20 |
| nondeterminism | 10 | 1.0 | 1 | 558/560 | 6/10 |
| plain_conversation | 5 | 0.9333 | 2 | 558/560 | 12/24 |
| tool_coverage | 3 | 1.0 | 1 | 556/560 | 24/40 |
| tool_invocation | 5 | 1.0 | 1 | 558/560 | 9/15 |

## Reading this

**Structural.** Which files were written. Determined by host code, so a Jaccard of 1.000 is expected rather than surprising, and it is uninformative on its own when the write path is small and fixed.

**Allocation.** How large each file became. Deterministic for SQLite because pages are allocated by row count and page size, not by how long the model's output happened to be.

**Content.** The bytes inside, measured only over files that appear in the run diffs. This is where model nondeterminism appears, and it appears completely: every file that changes at all produces a distinct hash in every run. Static files are excluded from this figure because including them would dilute it with ~550 bundled skill files that never change.

An examiner can therefore rely on file identity and file size being reproducible across runs of the same activity, and can never rely on content being reproducible. Prior work reported the structural and content layers; the allocation layer between them is measured separately here.

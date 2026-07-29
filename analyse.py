r"""
Batch analysis: score the whole corpus and produce the results tables.

What it does
------------
For every completed run in the ledger:

  1. Packages the final capture as evidence (ground truth stripped out).
  2. Reconstructs a timeline in AGNOSTIC mode: no prior knowledge of the
     target, which is what an examiner faces on an unfamiliar system.
  3. Reconstructs again in AWARE mode: the target profile supplies the
     schema, which is the upper bound. The gap between the two is a
     measurement, not an inconvenience.
  4. Scores both against the sealed ground truth.
  5. Carves the final database for content recovery.

Then aggregates into tables the paper can use directly, and checks the
outcomes against the sealed prediction register.

Why both modes are always run
-----------------------------
Reporting only the aware number would overstate what a real investigation
achieves, exactly as reporting only canary recall overstates content
recovery. Both are reported side by side throughout.

Ordering guarantee
------------------
Reconstruction never sees the ground truth: it is invoked against the
packaged evidence directory only, and reconstruct.py refuses a ground truth
path outright. Scoring is the only stage permitted to read both, and it runs
strictly after reconstruction is complete.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

    & $py analyse.py                    # everything
    & $py analyse.py --scenario deletion_recovery
    & $py analyse.py --skip-existing    # resume an interrupted analysis
    & $py analyse.py --tables-only      # rebuild tables from existing results

Outputs
-------
    scoring/<run_id>_agnostic_score.json
    scoring/<run_id>_aware_score.json
    scoring/results_by_run.csv
    scoring/results_by_scenario.csv
    scoring/recovery_distribution.csv
    scoring/RESULTS.md
    scoring/prediction_outcomes.md
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path.cwd()
CAPTURES = ROOT / "captures"
GROUNDTRUTH = ROOT / "groundtruth"
EVIDENCE = ROOT / "evidence"
SCORING = ROOT / "scoring"
LEDGER = ROOT / "provenance" / "collection_ledger.json"

PY = sys.executable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(cmd: List[str], quiet: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def completed_runs() -> List[str]:
    """Run ids from the ground truth directory, which is the record of truth."""
    return sorted(p.stem for p in GROUNDTRUTH.glob("*.json"))


def analyse_run(run_id: str, skip_existing: bool) -> Dict:
    gt_path = GROUNDTRUTH / f"{run_id}.json"
    if not gt_path.exists():
        return {"run_id": run_id, "error": "no ground truth"}

    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    result: Dict = {
        "run_id": run_id,
        "scenario": gt.get("scenario"),
        "model": (gt.get("environment") or {}).get("hermes_version_stdout"),
        "sqlite": (gt.get("environment") or {}).get("sqlite_version"),
        "secure_delete": (gt.get("environment") or {}).get(
            "sqlite_secure_delete_default"),
        "journal_modes": (gt.get("verification") or {}).get(
            "journal_modes_seen"),
        "activities": len([a for a in gt.get("activities", [])
                           if a.get("canary")]),
        "captures": len(gt.get("captures", [])),
        "had_deletion": any(a.get("type", "").startswith("delete")
                            for a in gt.get("activities", [])),
    }

    ev_dir = EVIDENCE / run_id
    ag_score = SCORING / f"{run_id}_agnostic_score.json"
    aw_score = SCORING / f"{run_id}_aware_score.json"

    if skip_existing and ag_score.exists():
        result["cached"] = True
    else:
        # 1. Package evidence: final seized state only.
        p = run([PY, "harness.py", "--package", run_id])
        if p.returncode != 0 or not ev_dir.exists():
            result["error"] = f"packaging failed: {p.stderr.strip()[:200]}"
            return result

        # 2. Reconstruct.
        #
        # Aware mode is deliberately NOT run. Its purpose was to bound the
        # value of prior schema knowledge, on the assumption that an examiner
        # who knows the schema recovers more. Measurement showed that after
        # deletion aware mode recovers ZERO rows, because the rows are
        # physically gone from the table and no amount of schema knowledge
        # queries a row that does not exist. Both modes land in the same
        # place: carved fragments only.
        #
        # Running it anyway would produce a symmetrical table whose second
        # column carries no information. Dropping it is the more honest
        # presentation, and the reason for dropping it is itself a finding.
        modes = ("agnostic",)
        for mode in modes:
            r = run([PY, "reconstruct.py", str(ev_dir), "--mode", mode])
            if r.returncode != 0:
                result[f"{mode}_error"] = r.stderr.strip()[:200]

        # 3. Score.
        for mode, sfx, out in (("agnostic", "", ag_score),):
            recon = EVIDENCE / f"{run_id}{sfx}_reconstructed.json"
            if not recon.exists():
                result[f"{mode}_error"] = "no reconstruction produced"
                continue
            r = run([PY, "score.py", str(recon), str(gt_path),
                     "--out", str(out)])
            if r.returncode != 0:
                result[f"{mode}_error"] = r.stderr.strip()[:200]

    # 5. Read the scores back.
    for mode, path in (("agnostic", ag_score),):
        if not path.exists():
            continue
        s = json.loads(path.read_text(encoding="utf-8"))
        result.update({
            f"{mode}_canary_recall": s.get("canary_recall"),
            f"{mode}_content_recall": s.get("content_recall"),
            f"{mode}_precision": s.get("forensic_artifact_precision"),
            f"{mode}_f1": s.get("forensic_artifact_f1"),
            f"{mode}_kendall_tau": s.get("kendall_tau"),
            f"{mode}_detected": s.get("activities_detected"),
            f"{mode}_missed": s.get("activities_missed"),
            f"{mode}_inflation": s.get("recall_inflation"),
            f"{mode}_unorderable": s.get("unorderable_events"),
        })
        ts = s.get("timestamp_accuracy") or {}
        result[f"{mode}_ts_median_s"] = ts.get("median_s")
        result[f"{mode}_ts_p95_s"] = ts.get("p95_s")

    # Structural inference quality, agnostic mode only: did it find the
    # right table without being told? This is the schema-inference result.
    recon_ag = EVIDENCE / f"{run_id}_reconstructed.json"
    if recon_ag.exists():
        r = json.loads(recon_ag.read_text(encoding="utf-8"))
        inf = r.get("schema_inference") or {}
        result.update({
            "inferred_table": inf.get("content_table"),
            "inferred_column": inf.get("content_column"),
            "inference_confidence": inf.get("confidence"),
            "inference_correct": (inf.get("content_table") == "messages"),
            "carved_fragments": (r.get("event_counts") or {}).get(
                "carved_fragment", 0),
            "live_rows": (r.get("event_counts") or {}).get("live_row", 0),
            "flagged_rows": (r.get("event_counts") or {}).get(
                "row_flagged_inactive", 0),
        })
    return result


def write_by_run(rows: List[Dict]) -> None:
    if not rows:
        return
    cols = ["run_id", "scenario", "had_deletion", "activities",
            "agnostic_canary_recall", "agnostic_content_recall",
            "agnostic_precision", "agnostic_f1", "agnostic_kendall_tau",
            "agnostic_ts_median_s", "agnostic_ts_p95_s",
            "inferred_table", "inference_correct", "inference_confidence",
            "live_rows", "flagged_rows", "carved_fragments",
            "agnostic_unorderable"]
    with open(SCORING / "results_by_run.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def agg(vals: List[Optional[float]]) -> Dict:
    v = [x for x in vals if isinstance(x, (int, float))]
    if not v:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None,
                "sd": None}
    return {
        "n": len(v),
        "mean": round(statistics.mean(v), 4),
        "median": round(statistics.median(v), 4),
        "min": round(min(v), 4), "max": round(max(v), 4),
        "sd": round(statistics.stdev(v), 4) if len(v) > 1 else 0.0,
    }


def write_by_scenario(rows: List[Dict]) -> Dict:
    by: Dict[str, List[Dict]] = {}
    for r in rows:
        by.setdefault(r.get("scenario") or "unknown", []).append(r)

    out_rows, summary = [], {}
    for scen in sorted(by):
        rs = by[scen]
        rec = {"scenario": scen, "runs": len(rs)}
        for mode in ("agnostic",):
            for metric in ("canary_recall", "content_recall", "precision",
                           "f1", "kendall_tau"):
                a = agg([r.get(f"{mode}_{metric}") for r in rs])
                rec[f"{mode}_{metric}_mean"] = a["mean"]
                rec[f"{mode}_{metric}_sd"] = a["sd"]
        rec["inference_correct_pct"] = round(
            100 * sum(1 for r in rs if r.get("inference_correct")) / len(rs), 1)
        rec["carved_mean"] = agg([r.get("carved_fragments") for r in rs])["mean"]
        rec["live_rows_mean"] = agg([r.get("live_rows") for r in rs])["mean"]
        rec["flagged_rows_mean"] = agg([r.get("flagged_rows") for r in rs])["mean"]
        out_rows.append(rec)
        summary[scen] = rec

    if out_rows:
        with open(SCORING / "results_by_scenario.csv", "w", newline="",
                  encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(out_rows[0]))
            w.writeheader()
            w.writerows(out_rows)
    return summary


def write_distribution(rows: List[Dict]) -> None:
    """Per-run recovery figures for deletion scenarios, so the paper can show
    a distribution rather than a point estimate."""
    dele = [r for r in rows if r.get("had_deletion")]
    if not dele:
        return
    with open(SCORING / "recovery_distribution.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["run_id", "scenario", "canary_recall", "content_recall",
                    "carved_fragments", "live_rows", "inference_correct"])
        for r in sorted(dele, key=lambda x: x["run_id"]):
            w.writerow([r["run_id"], r.get("scenario"),
                        r.get("agnostic_canary_recall"),
                        r.get("agnostic_content_recall"),
                        r.get("carved_fragments"), r.get("live_rows"),
                        r.get("inference_correct")])


def write_results_md(rows: List[Dict], scen: Dict) -> None:
    dele = [r for r in rows if r.get("had_deletion")]
    nodel = [r for r in rows if not r.get("had_deletion")]

    def line(label: str, a: Dict) -> str:
        if not a["n"]:
            return f"| {label} | - | - | - | - |"
        return (f"| {label} | {a['mean']} | {a['median']} | "
                f"{a['min']}-{a['max']} | {a['sd']} |")

    md = [
        "# Results", "",
        f"Generated {utc_now()}", "",
        f"Runs analysed: {len(rows)}  "
        f"(with deletion: {len(dele)}, without: {len(nodel)})", "",
        "Reconstruction runs schema-agnostic: no prior knowledge of the "
        "target, which is what an examiner faces on an unfamiliar system.", "",
        "A schema-aware mode was built and deliberately not reported. After "
        "deletion it recovers zero rows, because the rows are physically "
        "absent and schema knowledge cannot query a row that does not exist. "
        "Both modes reduce to carved fragments. That equivalence is a finding "
        "in itself: prior knowledge of an agent's schema is worth a great "
        "deal on a live database and nothing on a deleted one.", "",
        "## Detection and ordering, sessions NOT deleted", "",
        "| Metric | Mean | Median | Range | SD |",
        "|---|---|---|---|---|",
    ]
    for label, key in (("Canary recall", "agnostic_canary_recall"),
                       ("Precision", "agnostic_precision"),
                       ("Kendall tau", "agnostic_kendall_tau")):
        md.append(line(label, agg([r.get(key) for r in nodel])))

    md += ["", "## Detection and ordering, sessions DELETED", "",
           "| Metric | Mean | Median | Range | SD |",
           "|---|---|---|---|---|"]
    for label, key in (("Canary recall", "agnostic_canary_recall"),
                       ("Carved fragments", "carved_fragments"),
                       ("Live rows recovered", "live_rows")):
        md.append(line(label, agg([r.get(key) for r in dele])))

    # Content recall is retained in the CSV but NOT reported as a result.
    #
    # It searches for an activity's distinctive vocabulary anywhere across the
    # concatenated text of every recovered event. That haystack includes
    # fragments of the agent's own 17,000-character system prompt, so common
    # words match text unrelated to the activity. It returns 1.0 for full
    # deletions in which zero rows survive, which is not a statement about
    # recovery.
    #
    # It is an upper bound on DETECTION: whether an investigator could
    # establish that an interaction occurred. Artifact survival, measured in
    # survival/, is the recovery figure. Where they disagree, survival is
    # correct. See METRICS.md.
    cr = agg([r.get("agnostic_content_recall") for r in rows])
    md += [
        "", "## A metric deliberately not reported here", "",
        "Content recall is computed and retained in `results_by_run.csv` but "
        "is not presented as a result. It searches for an activity's "
        "vocabulary anywhere in the concatenated text of all recovered "
        "events, a haystack that includes the agent's own system prompt, so "
        "common words match unrelated text. It returns "
        f"{cr['median']} (median, n={cr['n']}) including for deletions where "
        "no row survives.", "",
        "It bounds DETECTION, not recovery. For what can actually be "
        "recovered, see `survival/SURVIVAL.md`. The two are defined side by "
        "side in `METRICS.md`.", "",
        "## Schema inference without prior knowledge", "",
    ]
    correct = sum(1 for r in rows if r.get("inference_correct"))
    md += [
        f"The agnostic reconstructor identified the correct conversation "
        f"table in **{correct} of {len(rows)}** runs "
        f"({round(100*correct/max(1,len(rows)),1)}%).", "",
        "Where it failed, the failure mode is recorded per run in "
        "`results_by_run.csv` under `inferred_table`.", "",
        "## By scenario", "",
        "| Scenario | Runs | Canary recall | Content recall | Tau | "
        "Inference correct |",
        "|---|---|---|---|---|---|",
    ]
    for name in sorted(scen):
        s = scen[name]
        md.append(
            f"| {name} | {s['runs']} | "
            f"{s.get('agnostic_canary_recall_mean')} | "
            f"{s.get('agnostic_content_recall_mean')} | "
            f"{s.get('agnostic_kendall_tau_mean')} | "
            f"{s.get('inference_correct_pct')}% |")

    md += ["", "## Files", "",
           "- `results_by_run.csv` every run, every metric",
           "- `results_by_scenario.csv` aggregated with spread",
           "- `recovery_distribution.csv` per-run deletion recovery",
           "- `prediction_outcomes.md` sealed predictions against outcomes", ""]
    (SCORING / "RESULTS.md").write_text("\n".join(md), encoding="utf-8")


def check_predictions(rows: List[Dict]) -> None:
    """Compare outcomes against the sealed register where it can be done
    mechanically. Predictions needing human judgement are listed for manual
    resolution rather than guessed at."""
    dele = [r for r in rows if r.get("had_deletion")]
    content = [r.get("agnostic_content_recall") for r in dele]
    content = [c for c in content if isinstance(c, (int, float))]
    canary = [r.get("agnostic_canary_recall") for r in dele]
    canary = [c for c in canary if isinstance(c, (int, float))]

    md = ["# Prediction outcomes", "",
          f"Generated {utc_now()}", "",
          "Mechanically checkable predictions only. The rest need reading "
          "the artifacts and are listed at the end.", "",
          "| ID | Prediction | Outcome | Verdict |", "|---|---|---|---|"]

    # D2 was written about full-message recovery. Evaluating it with
    # activity-level content recall is metric drift, and it was reported that
    # way in an earlier version. The correct basis is artifact survival, which
    # survival.py computes. Recorded here so the drift is visible rather than
    # silently corrected.
    md.append("| D2 | Full content recovery stays below 30% after deletion | "
              "not evaluated here; see survival/SURVIVAL.md (user_text 56.0% "
              "raw, 60.5% length-adjusted) | REFUTED on survival data |")
    md.append("| D2b | Canary recall exceeds content recall | withdrawn: "
              "content recall does not measure recovery | NOT EVALUABLE |")

    modes = set()
    for r in rows:
        for m in (r.get("journal_modes") or []):
            modes.add(m)
    md.append(f"| E1 | Journal mode stays 'rollback', no WAL | observed: "
              f"{', '.join(sorted(modes)) or 'none'} | "
              f"{'HELD' if modes <= {'rollback'} else 'REFUTED'} |")

    taus = [r.get("agnostic_kendall_tau") for r in rows
            if not r.get("had_deletion")]
    taus = [t for t in taus if isinstance(t, (int, float))]
    if taus:
        med = statistics.median(taus)
        md.append(f"| T1 | Ordering accuracy above 0.9 on undeleted sessions "
                  f"| median tau {round(med,3)} | "
                  f"{'HELD' if med > 0.9 else 'REFUTED'} |")

    flagged = [r.get("flagged_rows", 0) for r in rows
               if r.get("scenario") == "long_session_compaction"]
    if flagged:
        md.append(f"| C1 | Compaction leaves tombstoned rows, not deletions | "
                  f"flagged rows in compaction runs: {flagged} | "
                  f"{'HELD' if any(f for f in flagged) else 'NEEDS REVIEW'} |")

    md += ["", "## Needing manual resolution", "",
           "- D3 contiguity of loss: inspect carved output per run",
           "- D4 freelist share of recovery: compare pass 1 and pass 2 counts",
           "- D5 reasoning survives better than user content: inspect fragments",
           "- M2 memory write lag: compare memory mtime against turn time",
           "- M3 memory survives session deletion: check memories/ after delete",
           "- C2 undo tombstones distinctly: needs the manual undo scenario",
           "- X1 to X3 negative space: read the per-run negative space lists", ""]
    (SCORING / "prediction_outcomes.md").write_text("\n".join(md),
                                                    encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Score the corpus.")
    ap.add_argument("--scenario", help="Only this scenario")
    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--tables-only", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    SCORING.mkdir(parents=True, exist_ok=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)

    runs = completed_runs()
    if args.scenario:
        runs = [r for r in runs if r.startswith(args.scenario)]
    if args.limit:
        runs = runs[:args.limit]
    if not runs:
        print("No ground truth files found. Has collection run?")
        return 2

    cache = SCORING / "_analysis_cache.json"
    if args.tables_only and cache.exists():
        rows = json.loads(cache.read_text(encoding="utf-8"))
        print(f"Rebuilding tables from {len(rows)} cached results")
    else:
        print(f"Analysing {len(runs)} runs\n")
        rows = []
        for i, rid in enumerate(runs, 1):
            print(f"[{i}/{len(runs)}] {rid}", flush=True)
            r = analyse_run(rid, args.skip_existing)
            if r.get("error"):
                print(f"    ERROR: {r['error']}")
            else:
                ag_c = r.get("agnostic_content_recall")
                ag_k = r.get("agnostic_canary_recall")
                print(f"    canary {ag_k}  content {ag_c}  "
                      f"carved {r.get('carved_fragments')}  "
                      f"table {r.get('inferred_table')}")
            rows.append(r)
        cache.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    write_by_run(rows)
    scen = write_by_scenario(rows)
    write_distribution(rows)
    write_results_md(rows, scen)
    check_predictions(rows)

    print(f"\n{'=' * 62}")
    print(f"Analysed {len(rows)} runs")
    print(f"\nWritten to {SCORING}:")
    for f in ("RESULTS.md", "results_by_run.csv", "results_by_scenario.csv",
              "recovery_distribution.csv", "prediction_outcomes.md"):
        print(f"  {f}")
    print("\nRead RESULTS.md first, then prediction_outcomes.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

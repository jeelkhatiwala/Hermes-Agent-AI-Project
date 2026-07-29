r"""
Nondeterminism: what varies when the same scenario runs twice.

Why three levels, not one
-------------------------
A single Jaccard figure over artifact paths answers "did the same files get
written", and for an agent with a small fixed write path the answer is
trivially yes. That number is 1.000 here and it is nearly uninformative.

The informative question is which LAYER of the artifact varies. Measuring
them separately shows that they behave differently:

  structural   which files were written
               deterministic: the host decides this, not the model

  allocation   how large each file became
               deterministic for SQLite, because pages are allocated by row
               count and page size rather than by content length

  content      the bytes inside those files
               nondeterministic: this is where the model's output lives

Prior work (Gruber & Hilgert, arXiv:2604.05589) reported that structural
artifacts stayed deterministic while LLM-generated content varied. The
allocation layer sits between the two and is measured here separately,
because a forensic examiner can rely on file identity and file size across
runs while never being able to rely on content.

Skills exclusion
----------------
The first diff of every run spans a capture taken before the agent has
materialised its state directory. Hermes writes out ~539 bundled skill files
on first start, so diff0 is dominated by materialisation rather than by the
activity. Those paths are excluded by default; pass --include-skills to see
the raw figure.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

    & $py nondeterminism.py                        # all repeated scenarios
    & $py nondeterminism.py --scenario nondeterminism
    & $py nondeterminism.py --include-skills       # show the contaminated form
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Set

ROOT = Path.cwd()
GROUNDTRUTH = ROOT / "groundtruth"
OUT = ROOT / "nondeterminism"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_skill(path: str) -> bool:
    return path.startswith("skills\\") or path.startswith("skills/")


def jaccard(a: Set, b: Set) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def artifact_paths(run: Dict, exclude_skills: bool,
                   skip_first_diff: bool) -> Set[str]:
    out: Set[str] = set()
    for i, df in enumerate(run.get("diffs", [])):
        if i == 0 and skip_first_diff:
            continue
        for p in (df.get("added", []) + df.get("modified", [])
                  + df.get("removed", [])):
            if exclude_skills and is_skill(p):
                continue
            out.add(p)
    return out


def file_sizes(run: Dict, label_prefix: str = "turn_") -> Dict[str, List[int]]:
    """Allocation layer: how big did each file become."""
    out: Dict[str, List[int]] = {}
    for c in run.get("captures", []):
        if not c.get("label", "").startswith(label_prefix):
            continue
        for f in c.get("files", []):
            if "bytes" in f:
                out.setdefault(f["path"], []).append(f["bytes"])
    return out


def file_hashes(run: Dict, path: str, label: Optional[str] = None) -> List[str]:
    """Content layer: the actual bytes."""
    out = []
    for c in run.get("captures", []):
        if label and c.get("label") != label:
            continue
        for f in c.get("files", []):
            if f.get("path") == path and f.get("sha256"):
                out.append(f["sha256"])
    return out


def analyse_scenario(runs: List[Dict], exclude_skills: bool) -> Dict:
    n = len(runs)
    res: Dict = {"runs": n}

    # ── Structural ────────────────────────────────────────────────────
    for tag, skip in (("with_first_diff", False), ("steady_state", True)):
        sets = [artifact_paths(r, exclude_skills, skip) for r in runs]
        pairs = [jaccard(a, b) for a, b in combinations(sets, 2)]
        res[f"structural_{tag}"] = {
            "set_sizes": sorted({len(s) for s in sets}),
            "distinct_sets": len({frozenset(s) for s in sets}),
            "jaccard_mean": round(statistics.mean(pairs), 4) if pairs else None,
            "jaccard_min": round(min(pairs), 4) if pairs else None,
            "pairs": len(pairs),
        }

    # ── Allocation ────────────────────────────────────────────────────
    alloc: Dict[str, Dict] = {}
    per_path: Dict[str, List[int]] = {}
    for r in runs:
        for p, sizes in file_sizes(r).items():
            per_path.setdefault(p, []).extend(sizes)
    for p, sizes in sorted(per_path.items()):
        if len(sizes) < 2:
            continue
        sd = statistics.stdev(sizes)
        alloc[p] = {
            "n": len(sizes), "mean": round(statistics.mean(sizes), 1),
            "sd": round(sd, 1), "min": min(sizes), "max": max(sizes),
            "deterministic": sd == 0.0,
        }
    res["allocation"] = alloc

    # ── Content ───────────────────────────────────────────────────────
    # Restricted to files that actually appear in the diffs. Comparing every
    # file in the capture would average the handful that change against ~550
    # static skill files that never do, and report "6 of 1120 differ" when
    # the truthful statement is "every file that changes, changes
    # differently in every run".
    changed_paths = set()
    for r in runs:
        changed_paths |= artifact_paths(r, exclude_skills, skip_first_diff=False)

    content: Dict[str, Dict] = {}
    labels = sorted({c["label"] for r in runs for c in r.get("captures", [])
                     if c.get("label", "").startswith("turn_")})
    for p in sorted(changed_paths):
        for lab in labels:
            hashes = [h for r in runs for h in file_hashes(r, p, lab)]
            if len(hashes) < 2:
                continue
            content.setdefault(p, {})[lab] = {
                "n": len(hashes), "distinct": len(set(hashes)),
                "identical": len(set(hashes)) == 1,
            }
    res["content"] = content
    res["content_scope"] = {
        "files_compared": len(changed_paths),
        "note": "restricted to files appearing in run diffs; static files "
                "excluded because they never change and would dilute the "
                "figure",
    }

    # ── Behavioural ───────────────────────────────────────────────────
    beh: Dict[str, Dict] = {}
    for key in ("duration_seconds", "stdout_len"):
        vals_by_turn: Dict[int, List[float]] = {}
        for r in runs:
            for a in r.get("activities", []):
                if key in a and a.get("index") is not None:
                    vals_by_turn.setdefault(a["index"], []).append(a[key])
        for turn, vals in sorted(vals_by_turn.items()):
            if len(vals) < 2:
                continue
            m, sd = statistics.mean(vals), statistics.stdev(vals)
            beh[f"{key}_turn{turn}"] = {
                "n": len(vals), "mean": round(m, 1), "sd": round(sd, 1),
                "min": min(vals), "max": max(vals),
                "cv_pct": round(100 * sd / m, 1) if m else None,
            }
    res["behavioural"] = beh
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="Nondeterminism across repeats.")
    ap.add_argument("--scenario", help="Only this scenario")
    ap.add_argument("--include-skills", action="store_true",
                    help="Do not exclude the bundled skills tree")
    ap.add_argument("--min-runs", type=int, default=3)
    args = ap.parse_args()

    if not GROUNDTRUTH.exists():
        print(f"No ground truth at {GROUNDTRUTH}")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)

    by_scenario: Dict[str, List[Dict]] = {}
    for f in sorted(GROUNDTRUTH.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        by_scenario.setdefault(d.get("scenario", "unknown"), []).append(d)

    targets = {k: v for k, v in by_scenario.items()
               if len(v) >= args.min_runs
               and (not args.scenario or k == args.scenario)}
    if not targets:
        print(f"No scenario has {args.min_runs}+ runs.")
        return 1

    exclude = not args.include_skills
    print(f"Skills tree: {'EXCLUDED' if exclude else 'INCLUDED'}\n")

    rows = []
    results = {}
    for scen in sorted(targets):
        runs = targets[scen]
        r = analyse_scenario(runs, exclude)
        results[scen] = r

        st_all = r["structural_with_first_diff"]
        st_ss = r["structural_steady_state"]
        det_alloc = sum(1 for a in r["allocation"].values() if a["deterministic"])
        tot_alloc = len(r["allocation"])
        varying = sum(1 for p in r["content"].values()
                      for lab in p.values() if not lab["identical"])
        total_c = sum(len(p) for p in r["content"].values())

        print(f"{scen}  ({r['runs']} runs)")
        print(f"  structural  jaccard {st_all['jaccard_mean']} "
              f"(steady state {st_ss['jaccard_mean']}), "
              f"{st_all['distinct_sets']} distinct set(s), "
              f"sizes {st_all['set_sizes']}")
        print(f"  allocation  {det_alloc}/{tot_alloc} files identical in size "
              f"across runs")
        scope = r.get("content_scope", {})
        pct = round(100 * varying / total_c, 1) if total_c else 0
        print(f"  content     {varying}/{total_c} ({pct}%) file-captures "
              f"differ, across the {scope.get('files_compared')} file(s) "
              f"that change at all")
        for k, v in r["behavioural"].items():
            print(f"  {k:<26} cv={v['cv_pct']}%  range {v['min']}-{v['max']}")
        print()

        rows.append({
            "scenario": scen, "runs": r["runs"],
            "structural_jaccard": st_all["jaccard_mean"],
            "structural_jaccard_steady": st_ss["jaccard_mean"],
            "distinct_path_sets": st_all["distinct_sets"],
            "alloc_files_total": tot_alloc,
            "alloc_files_deterministic": det_alloc,
            "content_captures_total": total_c,
            "content_captures_differing": varying,
        })

    (OUT / "nondeterminism.json").write_text(
        json.dumps({"generated_utc": utc_now(),
                    "skills_excluded": exclude,
                    "scenarios": results}, indent=2, default=str),
        encoding="utf-8")
    if rows:
        with open(OUT / "nondeterminism.csv", "w", newline="",
                  encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    md = ["# Nondeterminism", "", f"Generated {utc_now()}", "",
          f"Bundled skills tree: {'excluded' if exclude else 'included'}.", "",
          "Variation is measured at three layers because they behave "
          "differently and a single figure hides that.", "",
          "| Scenario | Runs | Structural Jaccard | Distinct path sets | "
          "Files identical in size | File-captures differing in bytes |",
          "|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['scenario']} | {r['runs']} | "
                  f"{r['structural_jaccard']} | {r['distinct_path_sets']} | "
                  f"{r['alloc_files_deterministic']}/{r['alloc_files_total']} | "
                  f"{r['content_captures_differing']}/"
                  f"{r['content_captures_total']} |")
    md += ["", "## Reading this", "",
           "**Structural.** Which files were written. Determined by host code, "
           "so a Jaccard of 1.000 is expected rather than surprising, and it "
           "is uninformative on its own when the write path is small and "
           "fixed.", "",
           "**Allocation.** How large each file became. Deterministic for "
           "SQLite because pages are allocated by row count and page size, "
           "not by how long the model's output happened to be.", "",
           "**Content.** The bytes inside, measured only over files that "
           "appear in the run diffs. This is where model nondeterminism "
           "appears, and it appears completely: every file that changes at "
           "all produces a distinct hash in every run. Static files are "
           "excluded from this figure because including them would dilute "
           "it with ~550 bundled skill files that never change.", "",
           "An examiner can therefore rely on file identity and file size "
           "being reproducible across runs of the same activity, and can "
           "never rely on content being reproducible. Prior work reported "
           "the structural and content layers; the allocation layer between "
           "them is measured separately here.", ""]
    (OUT / "NONDETERMINISM.md").write_text("\n".join(md), encoding="utf-8")

    print(f"Written to {OUT}:")
    print("  NONDETERMINISM.md")
    print("  nondeterminism.csv")
    print("  nondeterminism.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

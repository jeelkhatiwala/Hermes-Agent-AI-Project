r"""
What survives deletion.

The question
------------
An agent records a great deal about its own execution: which tool ran, with
what arguments, what it returned, what it was thinking, how many tokens it
used. When a user deletes the conversation, how much of that record survives
on disk?

Method
------
Every deletion run in this corpus has two captures:

    before   the last capture before the delete command
    after    the capture immediately following it

For each run:

  1. Extract the full internal execution record from the BEFORE database.
     This is ground truth: what the agent actually did.
  2. Attempt recovery from the AFTER database, two ways.
       queryable  what SQL can still see
       carved     what raw byte search finds in freed pages and slack
  3. Score each artifact class separately, because they do not survive
     equally and an average would hide that.

Artifact classes scored
-----------------------
    tool_name       which tool ran
    tool_argument   the literal argument, e.g. the command executed
    exit_code       whether it succeeded
    call_id         the unique invocation identifier
    user_text       what the user typed
    agent_text      what the agent replied
    reasoning       the agent's internal reasoning trace
    timestamp       when it happened

An artifact counts as recovered only if a distinctive, contiguous string from
it is present. A scattered-word match is not recovery: it is coincidence in a
large haystack, and treating it as recovery is how a metric ends up reporting
that everything survives when nothing does.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"
    & $py survival.py
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path.cwd()
CAPTURES = ROOT / "captures"
OUT = ROOT / "survival"

# A recovered string must be at least this long to count. Short strings match
# by accident in a large file; this is the difference between measuring
# recovery and measuring coincidence.
MIN_DISTINCTIVE = 16


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_rows(db: Path) -> Tuple[List[Dict], Optional[str]]:
    if not db.exists():
        return [], "not found"
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return [], f"{type(exc).__name__}: {exc}"
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        want = [c for c in ("id", "session_id", "role", "content",
                            "tool_call_id", "tool_calls", "tool_name",
                            "timestamp", "token_count", "reasoning",
                            "reasoning_content", "active", "compacted")
                if c in cols]
        if not want:
            return [], "no messages table"
        return ([dict(zip(want, r)) for r in
                 conn.execute(f"SELECT {','.join(want)} FROM messages ORDER BY id")],
                None)
    except sqlite3.Error as exc:
        return [], f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()


def sessions_in(db: Path) -> Set[str]:
    """Session ids present in a database."""
    if not db.exists():
        return set()
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return set()
    try:
        return {r[0] for r in conn.execute("SELECT id FROM sessions")}
    except sqlite3.Error:
        return set()
    finally:
        conn.close()


def artifacts_from_rows(rows: List[Dict],
                        only_sessions: Optional[Set[str]] = None) -> List[Dict]:
    """Every distinctive string the agent recorded, tagged by class.

    `only_sessions` restricts scoring to sessions that were actually deleted.
    Without it, a run that deletes one session out of several scores the
    surviving sessions' artifacts as "recovered", which they are, but not
    because deletion failed to remove them. That inflates survival and was
    doing so before this restriction existed.
    """
    out: List[Dict] = []
    for r in rows:
        if only_sessions is not None and r.get("session_id") not in only_sessions:
            continue
        role = r.get("role")
        ts = r.get("timestamp")

        if role == "user" and (r.get("content") or "").strip():
            out.append({"cls": "user_text", "value": r["content"].strip(),
                        "row_id": r.get("id"), "timestamp": ts})

        if role == "assistant":
            if (r.get("content") or "").strip():
                out.append({"cls": "agent_text", "value": r["content"].strip(),
                            "row_id": r.get("id"), "timestamp": ts})
            reas = r.get("reasoning") or r.get("reasoning_content")
            if reas and str(reas).strip():
                out.append({"cls": "reasoning", "value": str(reas).strip(),
                            "row_id": r.get("id"), "timestamp": ts})
            raw = r.get("tool_calls")
            if raw:
                try:
                    calls = json.loads(raw)
                    if isinstance(calls, dict):
                        calls = [calls]
                except (json.JSONDecodeError, TypeError):
                    calls = []
                for c in calls:
                    if not isinstance(c, dict):
                        continue
                    fn = c.get("function") or {}
                    name = fn.get("name")
                    cid = c.get("call_id") or c.get("id")
                    if name:
                        out.append({"cls": "tool_name", "value": name,
                                    "row_id": r.get("id"), "timestamp": ts})
                    if cid:
                        out.append({"cls": "call_id", "value": cid,
                                    "row_id": r.get("id"), "timestamp": ts})
                    args = fn.get("arguments")
                    if isinstance(args, str) and args.strip():
                        try:
                            parsed = json.loads(args)
                            for k, v in (parsed.items()
                                         if isinstance(parsed, dict) else []):
                                if isinstance(v, str) and v.strip():
                                    out.append({"cls": "tool_argument",
                                                "value": v.strip(),
                                                "row_id": r.get("id"),
                                                "timestamp": ts,
                                                "arg_name": k})
                        except json.JSONDecodeError:
                            out.append({"cls": "tool_argument",
                                        "value": args.strip(),
                                        "row_id": r.get("id"), "timestamp": ts})

        if role == "tool" and (r.get("content") or "").strip():
            body = r["content"].strip()
            try:
                d = json.loads(body)
                if isinstance(d, dict) and "exit_code" in d:
                    out.append({"cls": "exit_code",
                                "value": f'"exit_code": {d["exit_code"]}',
                                "row_id": r.get("id"), "timestamp": ts})
                if isinstance(d, dict) and isinstance(d.get("output"), str) \
                        and d["output"].strip():
                    out.append({"cls": "tool_output",
                                "value": d["output"].strip(),
                                "row_id": r.get("id"), "timestamp": ts})
            except json.JSONDecodeError:
                out.append({"cls": "tool_output", "value": body,
                            "row_id": r.get("id"), "timestamp": ts})

        if ts:
            out.append({"cls": "timestamp", "value": repr(ts),
                        "row_id": r.get("id"), "timestamp": ts})
    return out


def make_probe(value: str, min_len: int = MIN_DISTINCTIVE,
               probe_len: Optional[int] = None) -> Optional[str]:
    """Build the string we will search for.

    Two independent parameters, previously conflated into one:

      min_len    ELIGIBILITY. Artifacts shorter than this are not scored at
                 all. Changing it changes which artifact classes are in the
                 population, which is why raising it appeared to improve
                 survival: it removed timestamps, which never survive.

      probe_len  STRICTNESS. How many contiguous characters must be found.
                 None means the whole artifact, which is the strictest
                 possible test. A shorter probe is easier to find.

    The earlier implementation returned the whole string whenever it passed
    the length gate, so the parameter only ever varied eligibility and never
    strictness. A sweep over it therefore measured population composition
    while being presented as a robustness check on match strictness.
    """
    v = " ".join(str(value).split())
    if len(v) < min_len:
        return None
    if probe_len is None or probe_len >= len(v):
        return v
    return v[:probe_len]


def score_survival(before_artifacts: List[Dict], after_db: Path,
                   min_len: int = MIN_DISTINCTIVE,
                   probe_len: Optional[int] = None) -> Dict:
    """How much of the before-record can be found in the after-database."""
    try:
        raw = after_db.read_bytes()
    except OSError as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}

    after_rows, err = read_rows(after_db)
    queryable_text = "\n".join(
        str(v) for r in after_rows for v in r.values()
        if isinstance(v, str))

    per_class: Dict[str, Dict[str, int]] = {}
    details: List[Dict] = []

    for a in before_artifacts:
        probe = make_probe(a["value"], min_len, probe_len)
        if not probe:
            continue
        cls = a["cls"]
        per_class.setdefault(cls, {"total": 0, "queryable": 0, "carved": 0,
                                   "lost": 0})
        per_class[cls]["total"] += 1

        in_query = probe in queryable_text
        in_bytes = probe.encode("utf-8", errors="ignore") in raw

        if in_query:
            per_class[cls]["queryable"] += 1
            state = "queryable"
        elif in_bytes:
            per_class[cls]["carved"] += 1
            state = "carved"
        else:
            per_class[cls]["lost"] += 1
            state = "lost"

        details.append({"cls": cls, "state": state,
                        "row_id": a.get("row_id"),
                        "preview": probe[:100]})

    return {"per_class": per_class, "details": details,
            "after_row_count": len(after_rows), "after_error": err}


CAP_INDEX = re.compile(r"cap_(\d+)")


def capture_index(d: Path) -> int:
    m = CAP_INDEX.match(d.name)
    return int(m.group(1)) if m else -1


def find_pairs() -> List[Dict]:
    """Runs containing a deletion, paired by capture INDEX not by name.

    Capture directories are named cap_NNN_label and NNN encodes order. Sorting
    or filtering by name is wrong whenever captures follow the deletion: in the
    delayed_seizure scenario the sequence is cap_003_turn, cap_900_delete,
    cap_905_churn ... and a name filter that excludes "delete" selects
    cap_915_churn as the "before" state, which is after the deletion. That
    compares the timeline backwards and reports 0% survival for reasons that
    have nothing to do with deletion.

    Two comparisons are produced per run:

        immediate  last turn before deletion  ->  the deletion capture
                   what an examiner gets by seizing at once

        final      last turn before deletion  ->  the last capture of the run
                   what they get after the agent kept working, which is the
                   realistic case and the one that measures decay
    """
    pairs = []
    if not CAPTURES.exists():
        return pairs
    for run_dir in sorted(CAPTURES.iterdir()):
        if not run_dir.is_dir() or run_dir.name == "baseline":
            continue
        points = sorted((d for d in run_dir.iterdir() if d.is_dir()),
                        key=capture_index)
        if not points:
            continue
        del_idx = next((i for i, p in enumerate(points)
                        if "delete" in p.name or "prune" in p.name), None)
        if del_idx is None or del_idx == 0:
            continue
        before = points[del_idx - 1]
        pairs.append({"run_id": run_dir.name, "before": before,
                      "after": points[del_idx], "phase": "immediate"})
        if del_idx < len(points) - 1:
            pairs.append({"run_id": run_dir.name, "before": before,
                          "after": points[-1], "phase": "final",
                          "captures_after_delete": len(points) - 1 - del_idx})
    return pairs


def sensitivity_sweep(args) -> int:
    """Two sweeps, because two different parameters were previously conflated.

    SWEEP A, strictness. Population held fixed at artifacts of at least 32
    characters, so every threshold scores exactly the same set. Only the probe
    length varies. This is the real robustness check: does the finding depend
    on how many contiguous characters we demand?

    SWEEP B, population. Probe held at the full artifact, eligibility varied.
    This is what the previous version measured while describing it as
    strictness. It is still worth reporting, but as what it is: a statement
    about which artifact classes are measurable at all, not about match
    difficulty.
    """
    pairs = find_pairs()
    if not pairs:
        print("No deletion runs found.")
        return 2

    def run_config(min_len: int, probe_len: Optional[int]) -> Dict:
        totals: Dict[str, Dict[str, int]] = {}
        per_run = []
        for p in pairs:
            before_db, after_db = p["before"] / "state.db", p["after"] / "state.db"
            brows, err = read_rows(before_db)
            if err or not brows:
                continue
            removed = sessions_in(before_db) - sessions_in(after_db)
            if not removed:
                continue
            arts = artifacts_from_rows(brows, only_sessions=removed)
            if not arts:
                continue
            res = score_survival(arts, after_db, min_len, probe_len)
            if res.get("error"):
                continue
            scored = sum(v["total"] for v in res["per_class"].values())
            surv = sum(v["queryable"] + v["carved"]
                       for v in res["per_class"].values())
            if scored:
                per_run.append({"pct": 100 * surv / scored,
                                "phase": p.get("phase", "immediate")})
            for cls, c in res["per_class"].items():
                t = totals.setdefault(cls, {"total": 0, "queryable": 0,
                                            "carved": 0, "lost": 0})
                for k in ("total", "queryable", "carved", "lost"):
                    t[k] += c[k]
        imm = [r["pct"] for r in per_run if r["phase"] == "immediate"]
        fin = [r["pct"] for r in per_run if r["phase"] == "final"]
        eligible = sum(v["total"] for v in totals.values())
        dropped = [c for c in ("timestamp", "tool_name", "exit_code", "call_id",
                               "tool_argument", "user_text", "agent_text",
                               "reasoning", "tool_output")
                   if c not in totals or not totals[c]["total"]]
        row = {
            "eligible": eligible, "comparisons": len(per_run),
            "classes_dropped": ";".join(dropped) or "-",
            "median_all": round(statistics.median([r["pct"] for r in per_run]), 1)
            if per_run else None,
            "median_immediate": round(statistics.median(imm), 1) if imm else None,
            "median_final": round(statistics.median(fin), 1) if fin else None,
            "any_queryable": sum(v["queryable"] for v in totals.values()),
        }
        for cls in ("timestamp", "tool_argument", "reasoning", "agent_text",
                    "user_text", "call_id"):
            c = totals.get(cls)
            row[cls] = (round(100 * (c["queryable"] + c["carved"]) / c["total"], 1)
                        if c and c["total"] else None)
        return row

    FIXED_POP = 32
    probe_lens = [8, 12, 16, 20, 24, 32]
    elig_lens = [8, 12, 16, 20, 24, 32]

    print(f"SWEEP A: strictness. Population fixed at artifacts >= {FIXED_POP} "
          f"chars.\n         Only the number of contiguous characters "
          f"required varies.\n")
    rows_a = []
    for pl in probe_lens:
        r = run_config(FIXED_POP, pl)
        r["probe_len"] = pl
        rows_a.append(r)
        print(f"  probe={pl:>3} chars: {r['eligible']:>5} artifacts   "
              f"median {r['median_all']}%   immediate {r['median_immediate']}%   "
              f"final {r['median_final']}%")

    print(f"\nSWEEP B: population. Probe is the full artifact.\n"
          f"         Only which artifacts are eligible varies.\n")
    rows_b = []
    for ml in elig_lens:
        r = run_config(ml, None)
        r["min_len"] = ml
        rows_b.append(r)
        note = f"  DROPPED: {r['classes_dropped']}" \
            if r["classes_dropped"] != "-" else ""
        print(f"  min_len={ml:>3}: {r['eligible']:>5} artifacts   "
              f"median {r['median_all']}%   immediate {r['median_immediate']}%   "
              f"final {r['median_final']}%{note}")

    with open(OUT / "sensitivity_strictness.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows_a[0]))
        w.writeheader(); w.writerows(rows_a)
    with open(OUT / "sensitivity_population.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows_b[0]))
        w.writeheader(); w.writerows(rows_b)

    md = ["# Sensitivity analysis", "", f"Generated {utc_now()}", "",
          "Two parameters govern whether an artifact counts as recovered, and "
          "an earlier version of this analysis conflated them into one. They "
          "are separated here.", "",
          "- **Strictness**: how many contiguous characters must be found.",
          "- **Eligibility**: how long an artifact must be to be scored at all.",
          "",
          "Only the first is a robustness question. The second changes which "
          "artifact classes are in the population, and raising it removes "
          "timestamps, which never survive, so survival appears to improve for "
          "reasons that have nothing to do with recoverability.", "",
          f"## Sweep A: strictness (population fixed at >= {FIXED_POP} chars)",
          "",
          "| Probe chars | Artifacts | Median | Immediate | After use | "
          "Tool args | Reasoning | Agent text | User text |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in rows_a:
        md.append(f"| {r['probe_len']} | {r['eligible']} | {r['median_all']}% "
                  f"| {r['median_immediate']}% | {r['median_final']}% "
                  f"| {r['tool_argument']}% | {r['reasoning']}% "
                  f"| {r['agent_text']}% | {r['user_text']}% |")

    md += ["", "The artifact count is identical on every row by construction. "
           "Any movement in the percentages is caused by match strictness "
           "alone, which is what a robustness check should isolate.", "",
           "## Sweep B: eligibility (probe is the full artifact)", "",
           "| Min length | Eligible | Median | Immediate | After use | "
           "Timestamps | Classes dropped |",
           "|---|---|---|---|---|---|---|"]
    for r in rows_b:
        md.append(f"| {r['min_len']} | {r['eligible']} | {r['median_all']}% "
                  f"| {r['median_immediate']}% | {r['median_final']}% "
                  f"| {r['timestamp']}% | {r['classes_dropped']} |")

    md += ["", "This sweep does not test robustness. It documents which "
           "artifact classes are measurable at each eligibility threshold, "
           "and shows that the apparent improvement at higher thresholds is "
           "the removal of timestamps from the population.", "",
           "## What holds regardless of either parameter", ""]

    if all(r["any_queryable"] == 0 for r in rows_a + rows_b):
        md.append("- **Nothing remains queryable.** Zero artifacts recoverable "
                  "through SQL under every configuration tested.")
    ts = [r["timestamp"] for r in rows_b if r["timestamp"] is not None]
    if ts and all(t == 0 for t in ts):
        md.append("- **Timestamps never survive.** 0% wherever they are "
                  "measurable. Structural: stored as binary floats, so no "
                  "string exists to carve.")
    if all((r["median_immediate"] or 0) > (r["median_final"] or 0)
           for r in rows_a if r["median_final"] is not None):
        md.append("- **The recovery window closes with continued use**, at "
                  "every strictness setting.")
    if all((r["reasoning"] or 0) > (r["agent_text"] or 0)
           for r in rows_a if r["reasoning"] is not None):
        md.append("- **Reasoning outlives replies**, at every strictness "
                  "setting.")
    md += ["", "## Correction notice", "",
           "A previous version of this document claimed that raising the "
           "threshold made each match stricter. It did not. The scorer "
           "returned the entire artifact string whenever it passed the length "
           "gate, so the parameter varied eligibility only. Survival "
           "percentages were consequently frozen across thresholds 8 to 24, "
           "which was visible in the output and should have been the tell. "
           "Sweep A is the corrected experiment.", ""]
    (OUT / "SENSITIVITY.md").write_text("\n".join(md), encoding="utf-8")

    print(f"\nWritten to {OUT}:")
    print("  SENSITIVITY.md")
    print("  sensitivity_strictness.csv")
    print("  sensitivity_population.csv")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="What survives deletion.")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--min-len", type=int, default=MIN_DISTINCTIVE,
                    help="Minimum contiguous string length to count as "
                         "recovered (default 16)")
    ap.add_argument("--probe-len", type=int, default=None,
                    help="Contiguous characters required for a match. "
                         "Default is the whole artifact, the strictest test")
    ap.add_argument("--sensitivity", action="store_true",
                    help="Sweep the threshold and report whether findings "
                         "hold across it, instead of a single run")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    if args.sensitivity:
        return sensitivity_sweep(args)
    pairs = find_pairs()
    if args.limit:
        pairs = pairs[:args.limit]
    if not pairs:
        print("No deletion runs found under captures/.")
        return 2

    print(f"Deletion runs found: {len(pairs)}\n")

    totals: Dict[str, Dict[str, int]] = {}
    per_run_rows = []

    for i, p in enumerate(pairs, 1):
        before_db = p["before"] / "state.db"
        after_db = p["after"] / "state.db"
        rows, err = read_rows(before_db)
        if err or not rows:
            print(f"[{i}/{len(pairs)}] {p['run_id']}: skipped ({err or 'no rows'})")
            continue

        # Only score sessions that the deletion actually removed.
        before_sessions = sessions_in(before_db)
        after_sessions = sessions_in(after_db)
        removed = before_sessions - after_sessions
        if not removed:
            print(f"[{i}/{len(pairs)}] {p['run_id']}: skipped "
                  f"(no session was removed)")
            continue

        arts = artifacts_from_rows(rows, only_sessions=removed)
        if not arts:
            print(f"[{i}/{len(pairs)}] {p['run_id']}: skipped "
                  f"(no artifacts in the removed session)")
            continue
        res = score_survival(arts, after_db, args.min_len,
                             getattr(args, "probe_len", None))
        if res.get("error"):
            print(f"[{i}/{len(pairs)}] {p['run_id']}: {res['error']}")
            continue

        scored = sum(v["total"] for v in res["per_class"].values())
        surv = sum(v["queryable"] + v["carved"]
                   for v in res["per_class"].values())
        pct = round(100 * surv / scored, 1) if scored else 0.0
        partial = "" if not after_sessions else \
            f"  [partial: {len(after_sessions)} session(s) remain]"
        print(f"[{i}/{len(pairs)}] {p['run_id']} [{p.get('phase')}]: "
              f"{scored} artifacts from {len(removed)} deleted session(s), "
              f"{pct}% survive{partial}")

        for cls, c in res["per_class"].items():
            t = totals.setdefault(cls, {"total": 0, "queryable": 0,
                                        "carved": 0, "lost": 0})
            for k in ("total", "queryable", "carved", "lost"):
                t[k] += c[k]

        per_run_rows.append({
            "run_id": p["run_id"], "phase": p.get("phase", "immediate"),
            "artifacts": scored,
            "survived": surv, "survival_pct": pct,
            "after_rows": res["after_row_count"],
            "sessions_deleted": len(removed),
            "sessions_remaining": len(after_sessions),
            "full_deletion": len(after_sessions) == 0,
        })

        (OUT / f"{p['run_id']}_{p.get('phase','immediate')}_survival.json").write_text(
            json.dumps({"run_id": p["run_id"],
                        "before": str(p["before"]), "after": str(p["after"]),
                        **res}, indent=2, default=str), encoding="utf-8")

    if not totals:
        print("\nNothing scored.")
        return 1

    print(f"\n{'=' * 72}")
    print("WHAT SURVIVES DELETION, by artifact class")
    print(f"{'=' * 72}")
    print(f"{'artifact':<16}{'n':>7}{'queryable':>12}{'carved':>10}"
          f"{'lost':>8}{'survives':>11}")
    print("-" * 72)

    order = ["tool_name", "tool_argument", "exit_code", "call_id",
             "tool_output", "user_text", "agent_text", "reasoning",
             "timestamp"]
    table = []
    for cls in order + [c for c in totals if c not in order]:
        c = totals.get(cls)
        if not c or not c["total"]:
            continue
        surv = 100 * (c["queryable"] + c["carved"]) / c["total"]
        print(f"{cls:<16}{c['total']:>7}{c['queryable']:>12}{c['carved']:>10}"
              f"{c['lost']:>8}{surv:>10.1f}%")
        table.append({"artifact_class": cls, "total": c["total"],
                      "queryable": c["queryable"], "carved": c["carved"],
                      "lost": c["lost"], "survival_pct": round(surv, 1)})

    with open(OUT / "survival_by_class.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)
    with open(OUT / "survival_by_run.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(per_run_rows[0]))
        w.writeheader()
        w.writerows(per_run_rows)

    imm = [r for r in per_run_rows if r.get("phase") == "immediate"]
    fin = [r for r in per_run_rows if r.get("phase") == "final"]
    full = [r for r in per_run_rows if r.get("full_deletion")]
    partial = [r for r in per_run_rows if not r.get("full_deletion")]
    pcts = [r["survival_pct"] for r in per_run_rows]
    pcts_full = [r["survival_pct"] for r in full]
    md = [
        "# What survives deletion", "", f"Generated {utc_now()}", "",
        f"Deletion runs analysed: {len(per_run_rows)}", "",
        "Every artifact is scored by whether a distinctive contiguous string "
        f"of at least {MIN_DISTINCTIVE} characters can still be found. "
        "Queryable means SQL can still see it. Carved means it is absent from "
        "the tables but still present in the file's bytes. Lost means neither.",
        "", "## By artifact class", "",
        "| Artifact | n | Queryable | Carved | Lost | Survives |",
        "|---|---|---|---|---|---|",
    ]
    for t in table:
        md.append(f"| {t['artifact_class']} | {t['total']} | {t['queryable']} "
                  f"| {t['carved']} | {t['lost']} | {t['survival_pct']}% |")
    md += ["", "## Across runs", "",
           f"- **Full deletions** ({len(full)} runs, every session removed): "
           f"median {round(statistics.median(pcts_full), 1)}%"
           if pcts_full else "- No full deletions",
           f"- Partial deletions ({len(partial)} runs, some sessions "
           f"remained): median "
           f"{round(statistics.median([r['survival_pct'] for r in partial]), 1)}%"
           if partial else "",
           "",
           "Full deletions are the honest measure. In partial runs the "
           "surviving sessions keep live data in the same file, which raises "
           "apparent recovery for reasons unrelated to deletion.", "",
           f"- Median across all runs: {round(statistics.median(pcts), 1)}%",
           f"- Range: {min(pcts)}% to {max(pcts)}%",
           f"- Runs where SQL could still read any conversation row: "
           f"{sum(1 for r in per_run_rows if r['after_rows'] > 0)} of "
           f"{len(per_run_rows)}", ""]
    (OUT / "SURVIVAL.md").write_text("\n".join(md), encoding="utf-8")

    print(f"\n{'=' * 72}")
    if pcts_full:
        print(f"Median survival, FULL deletions only ({len(full)} runs): "
              f"{round(statistics.median(pcts_full), 1)}%")
    if partial:
        print(f"Median survival, partial deletions ({len(partial)} runs): "
              f"{round(statistics.median([r['survival_pct'] for r in partial]), 1)}%")
        print("  Partial runs left other sessions in place; their recovery is "
              "higher\n  because unrelated live data shares the file.")
    print(f"Median across all {len(per_run_rows)} comparisons: "
          f"{round(statistics.median(pcts), 1)}%")
    if imm and fin:
        mi = statistics.median([r["survival_pct"] for r in imm])
        mf = statistics.median([r["survival_pct"] for r in fin])
        print(f"\nRECOVERY WINDOW")
        print(f"  seized immediately after deletion : {round(mi,1)}%  "
              f"({len(imm)} runs)")
        print(f"  seized after continued use        : {round(mf,1)}%  "
              f"({len(fin)} runs)")
        print(f"  decay                             : "
              f"{round(mi - mf, 1)} percentage points")
    print(f"\nWritten to {OUT}:")
    print("  SURVIVAL.md")
    print("  survival_by_class.csv")
    print("  survival_by_run.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

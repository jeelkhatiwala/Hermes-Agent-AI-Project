r"""
Length-controlled survival: is it the artifact class or its length?

The problem this settles
------------------------
The headline table reports survival by artifact class, and the spread looks
dramatic:

    reasoning       64.9%
    tool_argument   60.9%
    user_text       56.0%
    agent_text      19.8%

The corrected sensitivity sweep undermines that reading. When the population
is restricted to artifacts of at least 32 characters, agent_text rises from
19.8% to 54.2% and the spread largely collapses. That is the signature of a
confound: reasoning traces are long, agent replies include many short ones,
and length is doing the work that class appears to be doing.

The mechanism matters for practice. "Look for reasoning traces" and "look for
anything long" are different instructions to an investigator, and only one of
them is supported if length is the driver.

Method
------
Bin every artifact by its own length, then compute survival within each bin.
If survival rises with length and the class differences shrink inside bins,
length is the mechanism and class is a proxy. If class differences persist at
equal length, class is real.

Reported three ways:

    by length bin           survival against length, all classes pooled
    by class within bin     whether class still separates at equal length
    class means, adjusted   each class reweighted to the corpus-wide length
                            distribution, so classes are compared as if they
                            had identical length profiles

The third is the number that belongs in the paper if length turns out to
dominate, because it answers "does this class survive better than that one,
holding length constant".

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"
    & $py length_survival.py
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import survival as S  # reuse the verified extraction and pairing logic

ROOT = Path.cwd()
OUT = ROOT / "survival"

# Bin edges in characters. Chosen to give roughly comparable counts given the
# observed distribution, and to place a boundary at 32 so the figures line up
# with the sensitivity sweep's fixed population.
BINS: List[Tuple[int, Optional[int]]] = [
    (0, 16), (16, 32), (32, 64), (64, 128), (128, 512), (512, None)
]


def bin_label(lo: int, hi: Optional[int]) -> str:
    return f"{lo}-{hi - 1}" if hi else f"{lo}+"


def bin_of(n: int) -> str:
    for lo, hi in BINS:
        if n >= lo and (hi is None or n < hi):
            return bin_label(lo, hi)
    return bin_label(*BINS[-1])


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def collect() -> List[Dict]:
    """Every scored artifact across every deletion, with its length and fate."""
    rows: List[Dict] = []
    for p in S.find_pairs():
        before_db = p["before"] / "state.db"
        after_db = p["after"] / "state.db"
        brows, err = S.read_rows(before_db)
        if err or not brows:
            continue
        removed = S.sessions_in(before_db) - S.sessions_in(after_db)
        if not removed:
            continue
        arts = S.artifacts_from_rows(brows, only_sessions=removed)
        if not arts:
            continue
        try:
            raw = after_db.read_bytes()
        except OSError:
            continue
        after_rows, _ = S.read_rows(after_db)
        queryable = "\n".join(str(v) for r in after_rows for v in r.values()
                              if isinstance(v, str))

        for a in arts:
            v = " ".join(str(a["value"]).split())
            if len(v) < 8:          # below any threshold we report
                continue
            in_q = v in queryable
            in_b = v.encode("utf-8", errors="ignore") in raw
            rows.append({
                "run_id": p["run_id"],
                "phase": p.get("phase", "immediate"),
                "cls": a["cls"],
                "length": len(v),
                "bin": bin_of(len(v)),
                "state": "queryable" if in_q else ("carved" if in_b else "lost"),
                "survived": in_q or in_b,
            })
    return rows


def rate(rows: List[Dict]) -> Optional[float]:
    if not rows:
        return None
    return round(100 * sum(1 for r in rows if r["survived"]) / len(rows), 1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Length-controlled survival.")
    ap.add_argument("--phase", choices=["immediate", "final", "all"],
                    default="immediate",
                    help="Which seizure point to analyse (default immediate)")
    ap.add_argument("--include-timestamps", action="store_true",
                    help="Include timestamps. They never survive for a "
                         "structural reason (binary floats leave no string to "
                         "carve), so including them puts a class that is "
                         "always 0%% into a length trend and breaks it for a "
                         "cause unrelated to length.")
    args = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    rows = collect()
    if not rows:
        print("No artifacts collected. Has collection run?")
        return 2
    if args.phase != "all":
        rows = [r for r in rows if r["phase"] == args.phase]

    ts_n = len([r for r in rows if r["cls"] == "timestamp"])
    if not args.include_timestamps:
        rows = [r for r in rows if r["cls"] != "timestamp"]

    print(f"Artifacts scored: {len(rows)}  (phase: {args.phase})")
    if not args.include_timestamps and ts_n:
        print(f"Timestamps excluded: {ts_n}. They survive at 0% regardless of "
              f"length,\n  because they are stored as binary floats and leave "
              f"no string to carve.\n  That is a structural finding, not a "
              f"point on a length curve.")
    print()

    # ── 1. Survival against length ────────────────────────────────────
    labels = [bin_label(lo, hi) for lo, hi in BINS]
    print("SURVIVAL BY LENGTH, all classes pooled")
    print(f"{'length (chars)':<16}{'n':>7}{'survives':>11}")
    print("-" * 34)
    by_bin = {}
    for lab in labels:
        sub = [r for r in rows if r["bin"] == lab]
        if not sub:
            continue
        by_bin[lab] = {"n": len(sub), "rate": rate(sub)}
        print(f"{lab:<16}{len(sub):>7}{by_bin[lab]['rate']:>10}%")

    # Direction matters and was initially assumed wrong. A short string needs
    # one small intact fragment to be found; a long one needs a long
    # contiguous run to survive a B-tree rebalance. The expectation that long
    # artifacts survive better is not obviously correct and the data decides.
    seq = [v["rate"] for v in by_bin.values() if v["rate"] is not None]
    rising = all(seq[i] <= seq[i + 1] for i in range(len(seq) - 1))
    falling = all(seq[i] >= seq[i + 1] for i in range(len(seq) - 1))
    if rising and not falling:
        trend = "RISES monotonically with length (longer survives better)"
    elif falling and not rising:
        trend = "FALLS monotonically with length (shorter survives better)"
    elif rising and falling:
        trend = "flat"
    else:
        trend = "not monotonic in either direction"
    print(f"\nTrend: {trend}")
    if seq:
        print(f"       {seq[0]}% at the shortest bin, {seq[-1]}% at the longest")

    # ── 2. Class within length bin ────────────────────────────────────
    classes = sorted({r["cls"] for r in rows})
    print("\nSURVIVAL BY CLASS WITHIN EACH LENGTH BIN")
    print("(if class matters independently, differences persist across a row)")
    header = f"{'class':<16}" + "".join(f"{lab:>13}" for lab in labels)
    print(header)
    print("-" * len(header))
    grid: Dict[str, Dict[str, Optional[float]]] = {}
    for cls in classes:
        grid[cls] = {}
        line = f"{cls:<16}"
        for lab in labels:
            sub = [r for r in rows if r["cls"] == cls and r["bin"] == lab]
            v = rate(sub)
            grid[cls][lab] = v
            line += f"{(f'{v}% ({len(sub)})' if v is not None else '-'):>13}"
        print(line)

    # Spread within each bin: how much does class explain at equal length?
    print("\nSpread of class survival within each bin (max minus min):")
    spreads = {}
    for lab in labels:
        vals = [grid[c][lab] for c in classes
                if grid[c][lab] is not None
                and len([r for r in rows if r["cls"] == c and r["bin"] == lab]) >= 5]
        if len(vals) >= 2:
            spreads[lab] = round(max(vals) - min(vals), 1)
            print(f"  {lab:<12} {spreads[lab]:>6} points  "
                  f"({len(vals)} classes with n>=5)")

    raw_spread = None
    class_rates = {c: rate([r for r in rows if r["cls"] == c]) for c in classes}
    valid = [v for v in class_rates.values() if v is not None]
    if valid:
        raw_spread = round(max(valid) - min(valid), 1)
        print(f"\n  Uncontrolled spread across classes: {raw_spread} points")
        if spreads:
            mean_within = round(statistics.mean(spreads.values()), 1)
            print(f"  Mean spread within length bins    : {mean_within} points")
            print(f"\n  => length explains roughly "
                  f"{round(100 * (1 - mean_within / raw_spread))}% of the "
                  f"apparent class effect")

    # ── 3. Length-adjusted class means ────────────────────────────────
    # Reweight each class to the corpus-wide length distribution, so classes
    # are compared as though they had identical length profiles.
    print("\nCLASS SURVIVAL, RAW vs LENGTH-ADJUSTED")
    total = len(rows)
    weights = {lab: len([r for r in rows if r["bin"] == lab]) / total
               for lab in labels}
    print(f"{'class':<16}{'n':>7}{'raw':>9}{'adjusted':>11}{'shift':>9}")
    print("-" * 52)
    adjusted = {}
    for cls in classes:
        sub = [r for r in rows if r["cls"] == cls]
        raw = rate(sub)
        num = den = 0.0
        for lab in labels:
            cell = [r for r in sub if r["bin"] == lab]
            if not cell:
                continue
            num += weights[lab] * (rate(cell) or 0)
            den += weights[lab]
        adj = round(num / den, 1) if den else None
        adjusted[cls] = {"n": len(sub), "raw": raw, "adjusted": adj,
                         "shift": round(adj - raw, 1)
                         if (adj is not None and raw is not None) else None}
        shift = adjusted[cls]["shift"]
        raw_s = f"{raw}%" if raw is not None else "-"
        adj_s = f"{adj}%" if adj is not None else "-"
        sh_s = f"{shift:+}" if shift is not None else "-"
        print(f"{cls:<16}{len(sub):>7}{raw_s:>9}{adj_s:>11}{sh_s:>9}")

    # ── Output ────────────────────────────────────────────────────────
    with open(OUT / "length_survival.csv", "w", newline="",
              encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["class", "length_bin", "n", "survival_pct"])
        for cls in classes:
            for lab in labels:
                sub = [r for r in rows if r["cls"] == cls and r["bin"] == lab]
                if sub:
                    w.writerow([cls, lab, len(sub), rate(sub)])

    verdict = []
    verdict.append(f"Survival {trend}.")
    if falling and not rising:
        verdict.append(
            "This reverses the intuition that long artifacts survive better. "
            "A short string needs one small intact fragment to be recoverable; "
            "a long one needs a long contiguous run to survive the B-tree "
            "rebalance that follows deletion.")
    if raw_spread and spreads:
        mw = statistics.mean(spreads.values())
        if mw < raw_spread * 0.6:
            verdict.append(
                f"Class differences shrink from {raw_spread} points overall to "
                f"{round(mw, 1)} points within length bins, so **length is the "
                f"dominant mechanism and artifact class is largely a proxy for "
                f"it**.")
        else:
            verdict.append(
                f"Class differences persist at equal length "
                f"({round(mw, 1)} points within bins against {raw_spread} "
                f"overall), so **class matters independently of length**.")

    md = ["# Length-controlled survival", "", f"Generated {utc_now()}", "",
          f"Phase: {args.phase}. Artifacts scored: {len(rows)}.",
          (f"Timestamps ({ts_n}) excluded: they survive at 0% at every length "
           f"because they are stored as binary floats and leave no string to "
           f"carve. Including a class that is structurally always zero would "
           f"break the length trend for a reason unrelated to length."
           if not args.include_timestamps and ts_n else ""), "",
          "Whether an artifact survives deletion appears to depend on its "
          "class. This tests whether it actually depends on its length, since "
          "reasoning traces are long and agent replies are often short.", "",
          "## Verdict", ""]
    md += [f"- {v}" for v in verdict] or ["- Inconclusive."]
    md += ["", "## Survival by length", "",
           "| Length (chars) | n | Survives |", "|---|---|---|"]
    for lab in labels:
        if lab in by_bin:
            md.append(f"| {lab} | {by_bin[lab]['n']} | {by_bin[lab]['rate']}% |")

    md += ["", "## Class within length bin", "",
           "If class mattered independently, differences would persist across "
           "each row.", "",
           "| Class | " + " | ".join(labels) + " |",
           "|" + "---|" * (len(labels) + 1)]
    for cls in classes:
        cells = []
        for lab in labels:
            v = grid[cls][lab]
            n = len([r for r in rows if r["cls"] == cls and r["bin"] == lab])
            cells.append(f"{v}% ({n})" if v is not None else "-")
        md.append(f"| {cls} | " + " | ".join(cells) + " |")

    md += ["", "## Class survival, raw and length-adjusted", "",
           "Adjusted figures reweight each class to the corpus-wide length "
           "distribution, comparing classes as though they had identical "
           "length profiles.", "",
           "| Class | n | Raw | Length-adjusted | Shift |", "|---|---|---|---|---|"]
    for cls in classes:
        a = adjusted[cls]
        md.append(f"| {cls} | {a['n']} | {a['raw']}% | "
                  f"{a['adjusted']}% | {a['shift']:+} |"
                  if a["adjusted"] is not None else
                  f"| {cls} | {a['n']} | {a['raw']}% | - | - |")

    md += ["", "## What to report", "",
           "If length dominates, the class table should not be presented as a "
           "finding about artifact types. The honest statement is that "
           "recoverability is governed by how many contiguous bytes an "
           "artifact occupies, with one exception that is structural rather "
           "than statistical: timestamps are stored as binary floats and "
           "leave no string to carve at any length.", ""]
    (OUT / "LENGTH_SURVIVAL.md").write_text("\n".join(md), encoding="utf-8")

    print(f"\nWritten to {OUT}:")
    print("  LENGTH_SURVIVAL.md")
    print("  length_survival.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

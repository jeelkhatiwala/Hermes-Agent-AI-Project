r"""
Scoring: reconstructed timeline against sealed ground truth.

This is the only tool permitted to read both sides. It runs after
reconstruction is complete, never before, and it refuses to run if the
reconstruction file was produced from a ground truth path.

Metrics
-------
Established measures are used in preference to invented ones.

From Khatiwala, Addai and Xu, arXiv:2602.20202:
  Forensic Artifact Precision  recovered events that correspond to a real
                               activity, over all recovered events
  Forensic Artifact Recall     activities detected, over all activities
                               that occurred
  Forensic Artifact F1         harmonic mean of the two

Ordering:
  Kendall tau                  rank correlation between the true activity
                               order and the reconstructed order, computed
                               over activities detected in both

Timing:
  timestamp deviation          median and 95th percentile of the difference
                               between the recovered time and the true time

Attribution is by canary. Each activity carries a unique token, so an event
containing that token is attributable to that activity without inference.
This is why the canary design matters: it removes the researcher's judgement
from the matching step.

Negative space is reported explicitly. Activities that left no recoverable
trace are listed, because a finding that an activity class is unrecoverable
is a result in its own right.

Usage
-----
  & $py score.py evidence\<run_id>_reconstructed.json groundtruth\<run_id>.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Tuple


CANARY_STRIP = re.compile(r"\b[A-Z][A-Z0-9]{2,}(?:-[A-Z0-9]{2,}){2,}\b")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def parse_iso(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def kendall_tau(pairs: List[Tuple[int, int]]) -> Optional[float]:
    """Rank correlation. Implemented directly to avoid a scipy dependency."""
    n = len(pairs)
    if n < 2:
        return None
    concordant = discordant = 0
    for (a1, b1), (a2, b2) in combinations(pairs, 2):
        da, db = a1 - a2, b1 - b2
        if da == 0 or db == 0:
            continue
        if (da > 0) == (db > 0):
            concordant += 1
        else:
            discordant += 1
    total = concordant + discordant
    return (concordant - discordant) / total if total else None


def content_tokens(text: str, min_len: int = 4) -> List[str]:
    """Distinctive words from a prompt, canary removed.

    Used for the unbiased recall measure. Stopwords and short words are
    dropped because they match everywhere and would inflate the score.
    """
    stop = {"the", "and", "that", "this", "with", "from", "have", "what",
            "please", "your", "you", "for", "are", "was", "were", "will",
            "would", "could", "should", "marker", "canary", "acknowledge"}
    cleaned = CANARY_STRIP.sub(" ", text or "")
    words = re.findall(r"[A-Za-z][A-Za-z0-9']{%d,}" % (min_len - 1), cleaned)
    return [w for w in words if w.lower() not in stop]


def content_recovered(tokens: List[str], haystack: str,
                      threshold: float = 0.6) -> bool:
    """Is enough of the original text present to call it recovered?

    A single shared word proves nothing. The threshold requires most of the
    distinctive vocabulary of the message to be present, which is a far
    weaker claim than exact reconstruction but a far stronger one than a
    planted marker being findable.
    """
    if not tokens:
        return False
    hits = sum(1 for t in tokens if t in haystack)
    return (hits / len(tokens)) >= threshold


def score(recon: Dict, truth: Dict) -> Dict:
    timeline = recon["timeline"]

    # Ground truth activities that carry a canary are the scoreable set.
    # Canary-bearing activities are scoreable both ways. Activities without a
    # canary (the natural_conversation control) are scoreable on content only,
    # which is the unbiased measure and the more honest one.
    all_acts = [a for a in truth["activities"]
                if a.get("type", "").startswith("user_turn")]
    activities = [a for a in all_acts if a.get("canary")]
    canary_mode = bool(activities)
    if not all_acts:
        return {"error": "no user turns in ground truth"}
    if not canary_mode:
        activities = all_acts

    detected, missed = [], []
    for order, act in enumerate(activities, start=1):
        cn = act.get("canary")
        if cn is None:
            continue
        # Tolerant match: an extracted token may be a prefix of the true
        # canary (regex truncation) or carry adjacent bytes (carving noise).
        hits = [e for e in timeline if cn in e.get("canaries", [])]
        if not hits:
            hits = [e for e in timeline
                    if any(c in cn or cn in c for c in e.get("canaries", []))]
        if not hits:
            hits = [e for e in timeline if cn in (e.get("content_preview") or "")]
        if not hits:
            missed.append({
                "index": act["index"], "type": act["type"], "canary": cn,
                "prompt": (act.get("prompt") or "")[:120],
            })
            continue
        best = max(hits, key=lambda e: e.get("confidence", 0))
        true_ts = parse_iso(act.get("sent_utc") or act.get("utc"))
        rec_ts = best.get("timestamp")
        detected.append({
            "index": act["index"], "type": act["type"], "canary": cn,
            "true_order": order,
            "recovered_position": best.get("position"),
            "recovered_kind": best["kind"],
            "confidence": best.get("confidence"),
            "true_utc": act.get("sent_utc") or act.get("utc"),
            "recovered_utc": best.get("timestamp_iso"),
            "timestamp_deviation_s": (
                abs(rec_ts - true_ts) if (rec_ts and true_ts) else None),
            "hit_count": len(hits),
            "hit_kinds": sorted({h["kind"] for h in hits}),
        })

    # Precision: recovered events attributable to a real activity.
    known = {a["canary"] for a in activities if a.get("canary")}
    with_canary = [e for e in timeline if e.get("canaries")]
    def matches_known(c: str) -> bool:
        return any(c == k or c in k or k in c for k in known)

    attributable = [e for e in with_canary
                    if any(matches_known(c) for c in e["canaries"])]
    spurious = [e for e in with_canary
                if not any(matches_known(c) for c in e["canaries"])]

    precision = len(attributable) / len(with_canary) if with_canary else None
    recall = (len(detected) / len(activities)) if canary_mode else None
    f1 = (2 * precision * recall / (precision + recall)
          if precision and recall and (precision + recall) else None)

    # ── Unbiased recall: can the CONTENT be recovered, ignoring canaries? ──
    # Canaries are unique high-entropy tokens we planted. Finding them
    # measures marker survival, not conversation recovery, and reporting
    # canary recall alone would overstate what an examiner could do.
    # This second measure searches for the distinctive vocabulary of each
    # message instead, with the canary stripped out.
    # Search the full recovered text of every event, not the truncated
    # preview. Scoring against a 400-character preview would understate
    # recovery for long messages.
    haystack = "\n".join(
        (e.get("all_text") or e.get("content_preview") or "")
        for e in timeline)
    content_detected, content_missed = [], []
    for act in activities:
        prompt = act.get("prompt") or ""
        toks = content_tokens(prompt)
        if not toks:
            continue
        if content_recovered(toks, haystack):
            content_detected.append(act["index"])
        else:
            content_missed.append({
                "index": act["index"], "type": act["type"],
                "prompt": prompt[:120],
                "tokens_sought": len(toks),
                "tokens_found": sum(1 for t in toks if t in haystack),
            })
    scoreable = len(content_detected) + len(content_missed)
    content_recall = (len(content_detected) / scoreable) if scoreable else None

    ordered_pairs = [
        (d["true_order"], d["recovered_position"]) for d in detected
        if d["recovered_position"] is not None
    ]
    tau = kendall_tau(ordered_pairs)

    devs = [d["timestamp_deviation_s"] for d in detected
            if d["timestamp_deviation_s"] is not None]
    timing = None
    if devs:
        devs_sorted = sorted(devs)
        n = len(devs_sorted)
        # Nearest-rank percentile: index = ceil(p * n) - 1, clamped.
        # The previous form used int() instead of ceil(), which for n=2 gave
        # int(1.9) - 1 = 0, returning the MINIMUM as the 95th percentile.
        # That made p95 fall below the median in 22 of 66 runs, which is
        # impossible, and every reported p95 figure was wrong.
        idx = min(n - 1, max(0, math.ceil(0.95 * n) - 1))
        timing = {
            "n": n,
            "median_s": round(statistics.median(devs_sorted), 3),
            "p95_s": round(devs_sorted[idx], 3),
            "max_s": round(max(devs_sorted), 3),
            # A 95th percentile over fewer than 20 points is the maximum by
            # construction. Reported so the figure is not read as a percentile
            # when it cannot be one.
            "p95_meaningful": n >= 20,
        }

    by_kind: Dict[str, int] = {}
    for d in detected:
        by_kind[d["recovered_kind"]] = by_kind.get(d["recovered_kind"], 0) + 1

    return {
        "activities_total": len(activities),
        "activities_detected": len(detected),
        "activities_missed": len(missed),
        "forensic_artifact_precision": round(precision, 4) if precision else None,
        "canary_mode": canary_mode,
        "forensic_artifact_recall": round(recall, 4) if recall is not None else None,
        "forensic_artifact_f1": round(f1, 4) if f1 else None,
        "canary_recall": round(recall, 4) if recall is not None else None,
        "content_recall": round(content_recall, 4) if content_recall is not None else None,
        "content_scoreable": scoreable,
        "content_detected": len(content_detected),
        "content_not_recovered": content_missed,
        "recall_inflation": (round(recall - content_recall, 4)
                             if (content_recall is not None and recall is not None)
                             else None),
        "kendall_tau": round(tau, 4) if tau is not None else None,
        "ordering_pairs_scored": len(ordered_pairs),
        "timestamp_accuracy": timing,
        "detected_by_artifact_kind": by_kind,
        "spurious_events": len(spurious),
        "unorderable_events": recon.get("unorderable_events"),
        "detected": detected,
        "negative_space": missed,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Score a reconstruction.")
    ap.add_argument("reconstruction", type=Path)
    ap.add_argument("ground_truth", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    for p in (args.reconstruction, args.ground_truth):
        if not p.exists():
            print(f"Not found: {p}")
            return 2

    recon = json.loads(args.reconstruction.read_text(encoding="utf-8"))
    truth = json.loads(args.ground_truth.read_text(encoding="utf-8"))

    ev = Path(recon.get("evidence_path", "")).resolve()
    if "groundtruth" in {p.lower() for p in ev.parts}:
        print("REFUSING: that reconstruction was produced from a ground truth")
        print("path, so the blind phase was not blind. Re-package and re-run.")
        return 2

    r = score(recon, truth)
    if "error" in r:
        print(r["error"])
        return 2

    print(f"Run      : {truth.get('run_id')}")
    print(f"Scenario : {truth.get('scenario')}\n")

    print("Detection")
    print(f"  activities        : {r['activities_total']}")
    print(f"  detected          : {r['activities_detected']}")
    print(f"  not recovered     : {r['activities_missed']}")
    print(f"  precision         : {r['forensic_artifact_precision']}")
    if r["canary_recall"] is not None:
        print(f"  canary recall     : {r['canary_recall']}   "
              f"(biased: markers we planted)")
    else:
        print("  canary recall     : n/a  (no-canary control scenario)")
    print(f"  CONTENT recall    : {r['content_recall']}   "
          f"(unbiased: {r['content_detected']}/{r['content_scoreable']} messages)")
    if r["recall_inflation"] is not None:
        print(f"  inflation         : {r['recall_inflation']}  "
              f"<- how much canaries overstate recovery")
    print(f"  F1                : {r['forensic_artifact_f1']}")

    print("\nOrdering")
    print(f"  Kendall tau       : {r['kendall_tau']}  "
          f"({r['ordering_pairs_scored']} activities)")
    print(f"  unorderable events: {r['unorderable_events']}")

    if r["timestamp_accuracy"]:
        t = r["timestamp_accuracy"]
        print("\nTimestamp accuracy")
        print(f"  median deviation  : {t['median_s']}s")
        print(f"  95th percentile   : {t['p95_s']}s")
        print(f"  worst             : {t['max_s']}s")

    print("\nDetected via")
    for k in sorted(r["detected_by_artifact_kind"]):
        print(f"  {k:<22} {r['detected_by_artifact_kind'][k]:>4}")

    if r["negative_space"]:
        print("\nNegative space, activities leaving no recoverable trace")
        for m in r["negative_space"]:
            print(f"  [{m['index']}] {m['type']}  {m['canary']}")
            if m["prompt"]:
                print(f"        {m['prompt']}")
        print("\n  This is a result, not a failure. Report it as one.")

    out = args.out or args.reconstruction.with_name(
        args.reconstruction.stem.replace("_reconstructed", "") + "_score.json")
    out.write_text(json.dumps({
        "tool": "hermes_timeline_scoring", "version": "1.0",
        "scored_utc": utc_now(),
        "run_id": truth.get("run_id"), "scenario": truth.get("scenario"),
        "reconstruction": str(args.reconstruction),
        "ground_truth": str(args.ground_truth),
        **r,
    }, indent=2), encoding="utf-8")
    print(f"\nWritten: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

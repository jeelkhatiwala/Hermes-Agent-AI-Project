r"""
Deletion recovery probe.

Question
--------
When Hermes deletes a session, does the message content remain recoverable
in the database file?

Why this must be measured, not inferred
---------------------------------------
Source reading (hermes_state.py @ fb8d824) shows deletion uses plain
DELETE FROM statements and sets no `secure_delete` pragma. That suggests
freed pages keep their content and stay carvable.

But `secure_delete` also has a COMPILE-TIME default. If the SQLite library
your Python links was built with SQLITE_SECURE_DELETE=ON, deleted content is
zeroed on free regardless of what the application code does. You cannot tell
which applies by reading Hermes' source, and you cannot tell by running
`PRAGMA secure_delete` from a different Python, because that reports the
setting of whichever library is asking.

So this probe measures the actual behaviour of the actual library Hermes uses.

What it does
------------
1. Reports the SQLite version and secure_delete default of the interpreter
   running it, and warns if that is not Hermes' interpreter.
2. Builds a scratch database, writes rows containing unique canary strings,
   deletes them the same way Hermes does, and greps the raw file bytes for
   the canaries.
3. Repeats under an explicit secure_delete=OFF connection, to separate
   "the library zeroes on free" from "something else removed it".
4. Optionally scans a real captured state.db copy for canaries you supply.

This tells you the recoverability ceiling for this environment before any
scenario is designed around it.

Usage
-----
Run with the SAME Python that runs Hermes, or the answer is about the wrong
library. On a default Windows install that is:

    & "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe" probe_deletion.py

To also scan a captured database copy for canaries from a real session:

    ... probe_deletion.py --scan path\to\state.db --canary CANARY-ALPHA-7731

NEVER point --scan at the live database. Use a copy.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

READ_CHUNK = 1024 * 1024


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def interpreter_record() -> Dict:
    """Which SQLite is actually going to answer the question."""
    conn = sqlite3.connect(":memory:")
    try:
        version = conn.execute("SELECT sqlite_version()").fetchone()[0]
        source_id = conn.execute("SELECT sqlite_source_id()").fetchone()[0]
        secure_default = conn.execute("PRAGMA secure_delete").fetchone()[0]
    finally:
        conn.close()

    # Mirrors is_sqlite_wal_reset_vulnerable() in hermes_state.py @ fb8d824.
    info = sqlite3.sqlite_version_info
    if info < (3, 7, 0):
        vulnerable = False
    elif info >= (3, 51, 3):
        vulnerable = False
    elif (3, 50, 7) <= info < (3, 51, 0):
        vulnerable = False
    elif (3, 44, 6) <= info < (3, 45, 0):
        vulnerable = False
    else:
        vulnerable = True

    return {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "sqlite_version": version,
        "sqlite_source_id": source_id,
        "secure_delete_default": secure_default,
        "wal_reset_vulnerable": vulnerable,
        "expected_journal_mode": "delete" if vulnerable else "wal",
    }


def looks_like_hermes_python() -> bool:
    exe = Path(sys.executable).resolve()
    return "hermes" in str(exe).lower() and "venv" in str(exe).lower()


def file_contains(path: Path, needles: List[str]) -> Dict[str, bool]:
    """Raw byte scan. No SQLite involved, so freed pages are visible."""
    found = {n: False for n in needles}
    encoded = {n: n.encode("utf-8") for n in needles}
    overlap = max(len(b) for b in encoded.values()) - 1 if encoded else 0
    tail = b""
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(READ_CHUNK)
                if not chunk:
                    break
                window = tail + chunk
                for name, needle in encoded.items():
                    if not found[name] and needle in window:
                        found[name] = True
                tail = window[-overlap:] if overlap else b""
    except OSError as exc:
        return {"__error__": f"{type(exc).__name__}: {exc}"}
    return found


def run_trial(label: str, secure_delete: Optional[bool], tmpdir: Path) -> Dict:
    """Write canary rows, delete them, then look for them in the raw bytes.

    secure_delete=None leaves the library default alone, which is the
    condition Hermes actually runs under, since its source sets no such pragma.
    """
    db = tmpdir / f"probe_{label}.db"
    if db.exists():
        db.unlink()

    canaries = [f"CANARY-{label.upper()}-{i:04d}-{os.urandom(4).hex()}"
                for i in range(1, 6)]
    survivor = f"SURVIVOR-{label.upper()}-{os.urandom(4).hex()}"

    conn = sqlite3.connect(str(db))
    try:
        if secure_delete is not None:
            conn.execute(f"PRAGMA secure_delete={'ON' if secure_delete else 'OFF'}")
        effective = conn.execute("PRAGMA secure_delete").fetchone()[0]
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]

        # Shape mirrors Hermes' messages table closely enough for the
        # question at hand: text content in a row that later gets deleted.
        conn.execute(
            "CREATE TABLE messages ("
            "  id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,"
            "  content TEXT, timestamp REAL, active INTEGER, compacted INTEGER)"
        )
        # Padding makes each row large enough to occupy its own space rather
        # than being lost in a shared page, so the test is not trivially
        # defeated by page packing.
        pad = "x" * 2000
        for i, c in enumerate(canaries):
            conn.execute(
                "INSERT INTO messages (session_id, role, content, timestamp,"
                " active, compacted) VALUES (?,?,?,?,1,0)",
                ("doomed-session", "user", f"{c} {pad}", 1000.0 + i),
            )
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp,"
            " active, compacted) VALUES (?,?,?,?,1,0)",
            ("kept-session", "user", f"{survivor} {pad}", 2000.0),
        )
        conn.commit()

        present_before = file_contains(db, canaries + [survivor])

        # Delete the way Hermes does: plain DELETE FROM, no VACUUM.
        conn.execute("DELETE FROM messages WHERE session_id = ?", ("doomed-session",))
        conn.commit()

        freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    finally:
        conn.close()

    present_after = file_contains(db, canaries + [survivor])

    recovered = [c for c in canaries if present_after.get(c)]
    wiped = [c for c in canaries if not present_after.get(c)]

    return {
        "label": label,
        "requested_secure_delete": secure_delete,
        "effective_secure_delete": effective,
        "journal_mode": journal,
        "page_size": page_size,
        "freelist_count_after_delete": freelist,
        "db_size_bytes": db.stat().st_size,
        "canaries_written": len(canaries),
        "all_present_before_delete": all(present_before.get(c) for c in canaries),
        "control_survivor_still_present": present_after.get(survivor),
        "recovered_after_delete": len(recovered),
        "wiped_after_delete": len(wiped),
        "recoverable": len(recovered) > 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Measure deleted-row recoverability.")
    ap.add_argument("--scan", type=Path, default=None,
                    help="Optional: a COPY of a real state.db to scan for canaries.")
    ap.add_argument("--canary", action="append", default=[],
                    help="Canary string to look for in --scan. Repeatable.")
    args = ap.parse_args()

    interp = interpreter_record()

    print("Interpreter running this probe")
    print(f"  python            : {interp['python']}")
    print(f"  executable        : {interp['python_executable']}")
    print(f"  sqlite version    : {interp['sqlite_version']}")
    print(f"  secure_delete dflt: {interp['secure_delete_default']}")
    print(f"  WAL-reset bug     : {interp['wal_reset_vulnerable']}")
    print(f"  => Hermes on this interpreter would use journal_mode="
          f"{interp['expected_journal_mode']}")
    print()

    if not looks_like_hermes_python():
        print("WARNING: this does not look like the Hermes venv interpreter.")
        print("  The answer below describes THIS library, which may differ from")
        print("  the one Hermes links. Re-run with:")
        print(r"    & \"$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe\" probe_deletion.py")
        print()

    tmpdir = Path(tempfile.mkdtemp(prefix="hermes_deletion_probe_"))
    trials = [
        run_trial("default", None, tmpdir),   # what Hermes actually gets
        run_trial("off", False, tmpdir),      # forced OFF, upper bound
        run_trial("on", True, tmpdir),        # forced ON, lower bound
    ]

    print("Trials: write 5 canary rows, DELETE them, scan raw file bytes")
    print(f"{'trial':<10}{'secure_delete':<16}{'recovered':<12}{'freelist':<10}")
    for t in trials:
        print(f"{t['label']:<10}{str(t['effective_secure_delete']):<16}"
              f"{t['recovered_after_delete']}/{t['canaries_written']:<10}"
              f"{t['freelist_count_after_delete']:<10}")
    print()

    default_trial = trials[0]
    if default_trial["recoverable"]:
        verdict = "recoverable"
        print("RESULT: deleted content REMAINS in the file under default settings.")
        print("  Freed pages keep their bytes. Carving is viable on this environment.")
    else:
        verdict = "wiped_on_delete"
        print("RESULT: deleted content is GONE from the file under default settings.")
        print("  This library zeroes freed pages. Carving from the main database")
        print("  will not recover deleted sessions on this environment.")

    off_trial = trials[1]
    if not default_trial["recoverable"] and off_trial["recoverable"]:
        print("  Confirmed cause: the library's secure_delete default, not Hermes.")
        print("  A different SQLite build would give a different answer, so this")
        print("  is an environmental property and must be reported as one.")

    if not default_trial["control_survivor_still_present"]:
        print("  WARNING: the control row also vanished. Treat this run as invalid.")

    scan_result = None
    if args.scan:
        print()
        if not args.canary:
            print("--scan given without --canary. Nothing to look for.")
        elif not args.scan.exists():
            print(f"--scan path does not exist: {args.scan}")
        else:
            print(f"Scanning {args.scan.name} for {len(args.canary)} canary string(s)")
            scan_result = file_contains(args.scan, args.canary)
            for name, hit in scan_result.items():
                print(f"  {'FOUND    ' if hit else 'not found'} {name}")

    out = {
        "probe": "hermes_deletion_recovery",
        "version": "1.0",
        "captured_utc": utc_now(),
        "verdict": verdict,
        "interpreter": interp,
        "interpreter_is_hermes_venv": looks_like_hermes_python(),
        "trials": trials,
        "scan": {"path": str(args.scan) if args.scan else None,
                 "results": scan_result},
    }
    out_path = Path.cwd() / f"probe_deletion_{datetime.now():%Y%m%d_%H%M%S}.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nWritten to: {out_path}")
    print("Keep this. It is the evidence behind any deletion claim in the paper.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

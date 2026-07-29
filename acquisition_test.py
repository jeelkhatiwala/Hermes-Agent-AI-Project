"""
Acquisition test for the Hermes timeline reconstruction study.

Purpose
-------
Determine whether the capture harness can take a raw byte copy of Hermes'
live SQLite databases and their side files while the agent process is
running and holding them open, on native Windows.

This must be answered before the harness is built, because the fallback
(Volume Shadow Copy) changes the acquisition path.

Critical constraint
-------------------
This script NEVER opens the databases with sqlite3 or any SQLite client.
Verified in hermes_state.py at commit fb8d824: closing a connection issues
PRAGMA wal_checkpoint(TRUNCATE), which folds the WAL into the main database
and discards the frame history. That history is evidence. Reading the
database to study it would destroy part of what is being studied.

Everything here is byte-level file I/O and os.stat only.

Usage
-----
    1. Start Hermes and send at least one message, so the databases exist
       and the agent holds them open.
    2. Leave Hermes running.
    3. Run:  python acquisition_test.py

Output
------
Console report plus a JSON result file. The JSON is the record of which
acquisition method the harness must use, and is retained as provenance.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
READ_CHUNK = 1024 * 1024


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def hermes_home() -> Path:
    """Resolve the Hermes home directory.

    Mirrors _get_platform_default_hermes_home() in hermes_constants.py at
    commit fb8d824: HERMES_HOME wins; on Windows the default is
    %LOCALAPPDATA%\\hermes, falling back to %USERPROFILE%\\AppData\\Local\\hermes;
    elsewhere it is ~/.hermes.
    """
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env)
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
        return base / "hermes"
    return Path.home() / ".hermes"


# Directories excluded from the database search.
# The installer clones the full source tree (7500+ files, its own .git, and a
# venv) to {HERMES_HOME}/hermes-agent. That is application code, not user
# state: any .db in there is a test fixture or a packaged resource, not
# evidence. Excluded here and reported separately so the exclusion is on the
# record rather than silent.
EXCLUDED_DIRS = ("hermes-agent",)


def find_databases(home: Path) -> tuple:
    """Every .db file in the Hermes home, excluding the source clone.

    Deliberately not limited to state.db. hermes_state.py references
    kanban.db alongside it, and the study must not assume the target set.

    Returns (kept, excluded) so the exclusion is auditable.
    """
    if not home.exists():
        return ([], [])
    kept, excluded = [], []
    for p in home.rglob("*.db"):
        if not p.is_file():
            continue
        rel_parts = p.relative_to(home).parts
        if rel_parts and rel_parts[0] in EXCLUDED_DIRS:
            excluded.append(p)
        else:
            kept.append(p)
    return (sorted(kept), sorted(excluded))


def side_files(db: Path) -> List[Path]:
    found = []
    for suffix in SIDE_SUFFIXES:
        candidate = db.with_name(db.name + suffix)
        if candidate.exists():
            found.append(candidate)
    return found


def sha256_of(path: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(READ_CHUNK)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def try_open_read(path: Path) -> Dict:
    """Can we open the file for reading at all while it is locked?"""
    result = {"ok": False, "error": None, "bytes_read": 0}
    try:
        with open(path, "rb") as fh:
            data = fh.read(4096)
            result["bytes_read"] = len(data)
        result["ok"] = True
    except OSError as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def try_full_copy(path: Path, dest_dir: Path) -> Dict:
    """Attempt a full byte copy, the operation the harness actually needs."""
    result = {"ok": False, "error": None, "dest": None, "sha256": None,
              "bytes": 0, "seconds": None}
    dest = dest_dir / path.name
    started = time.perf_counter()
    try:
        with open(path, "rb") as src, open(dest, "wb") as out:
            while True:
                chunk = src.read(READ_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
        result["seconds"] = round(time.perf_counter() - started, 4)
        result["ok"] = True
        result["dest"] = str(dest)
        result["bytes"] = dest.stat().st_size
        result["sha256"] = sha256_of(dest)
    except OSError as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def journal_mode_from_header(db: Path) -> Dict:
    """Read the journal mode from the database header WITHOUT opening SQLite.

    Bytes 18 and 19 of the SQLite header are the file format write and read
    versions. Value 2 means WAL, value 1 means the rollback journal (DELETE
    and friends). Reference: SQLite file format documentation, section on
    the database header, https://www.sqlite.org/fileformat.html

    This matters because hermes_state.py contains a documented fallback from
    WAL to DELETE on some filesystems and old SQLite builds. The harness must
    record which mode is actually in force, since it decides whether a WAL
    file and its frame history exist at all.
    """
    out = {"write_version": None, "read_version": None, "mode": "unknown",
           "error": None, "magic_ok": None}
    try:
        with open(db, "rb") as fh:
            header = fh.read(100)
    except OSError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    if len(header) < 20:
        out["error"] = "header shorter than 20 bytes"
        return out
    out["magic_ok"] = header[:16] == b"SQLite format 3\x00"
    wv, rv = header[18], header[19]
    out["write_version"], out["read_version"] = wv, rv
    if wv == 2 and rv == 2:
        out["mode"] = "wal"
    elif wv == 1 and rv == 1:
        out["mode"] = "rollback (delete/truncate/persist)"
    else:
        out["mode"] = f"mixed or unrecognised (write={wv}, read={rv})"
    return out


def stability_probe(db: Path, settle_seconds: float = 2.0) -> Dict:
    """Two copies a short interval apart, to see whether bytes move under us.

    A hash difference is not a failure. It is the expected signature of a
    live database and is itself useful: it tells the harness how quickly
    state changes, which informs how tight the quiesce window must be.
    """
    out = {"first": None, "second": None, "identical": None,
           "interval_seconds": settle_seconds, "error": None}
    try:
        first = sha256_of(db)
        time.sleep(settle_seconds)
        second = sha256_of(db)
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    out["first"], out["second"] = first, second
    if first is not None and second is not None:
        out["identical"] = (first == second)
    return out


def environment_record() -> Dict:
    return {
        "captured_utc": utc_now(),
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "python": sys.version.split()[0],
        "hermes_home_env": os.environ.get("HERMES_HOME", ""),
        "localappdata_env": os.environ.get("LOCALAPPDATA", ""),
    }


def examine(path: Path, dest_dir: Path, is_database: bool) -> Dict:
    stat = path.stat()
    record = {
        "path": str(path),
        "name": path.name,
        "is_database": is_database,
        "size_bytes": stat.st_size,
        "mtime_utc": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "open_read": try_open_read(path),
        "full_copy": None,
        "header": None,
        "stability": None,
    }
    if record["open_read"]["ok"]:
        record["full_copy"] = try_full_copy(path, dest_dir)
        if is_database:
            record["header"] = journal_mode_from_header(path)
            record["stability"] = stability_probe(path)
    return record


def main() -> int:
    home = hermes_home()
    print(f"Hermes home resolved to: {home}")
    if not home.exists():
        print("FAIL: that directory does not exist.")
        print("Start Hermes and send at least one message, then run this again.")
        return 2

    databases, excluded = find_databases(home)
    if excluded:
        print(f"Excluded {len(excluded)} .db file(s) inside the source clone "
              f"({', '.join(EXCLUDED_DIRS)}). Application code, not evidence.")
    if not databases:
        print("FAIL: no .db files found under the Hermes home.")
        print("Send at least one message so the session store is created.")
        return 2

    dest_dir = Path.cwd() / f"acquisition_test_{datetime.now():%Y%m%d_%H%M%S}"
    dest_dir.mkdir(parents=True, exist_ok=False)
    print(f"Copies will be written to: {dest_dir}\n")

    records = []
    for db in databases:
        print(f"Database: {db.name}  ({db.stat().st_size:,} bytes)")
        records.append(examine(db, dest_dir, is_database=True))
        for side in side_files(db):
            print(f"  side file: {side.name}  ({side.stat().st_size:,} bytes)")
            records.append(examine(side, dest_dir, is_database=False))
        print()

    copied = [r for r in records if r["full_copy"] and r["full_copy"]["ok"]]
    refused = [r for r in records if not (r["full_copy"] and r["full_copy"]["ok"])]

    if not refused:
        verdict = "plain_copy_sufficient"
        headline = ("PASS. Every database and side file copied while the agent "
                    "held them open. The harness uses plain byte copies and "
                    "Volume Shadow Copy is not required.")
    elif copied:
        verdict = "partial"
        headline = ("PARTIAL. Some files copied and some were refused. The "
                    "refused set is listed below; the harness needs a shadow "
                    "copy path for at least those.")
    else:
        verdict = "shadow_copy_required"
        headline = ("BLOCKED. No file could be copied while locked. The harness "
                    "must acquire through Volume Shadow Copy.")

    print("=" * 68)
    print(headline)
    print("=" * 68)

    if refused:
        print("\nRefused:")
        for r in refused:
            err = (r["full_copy"] or {}).get("error") or r["open_read"].get("error")
            print(f"  {r['name']}: {err}")

    wal_present = any(r["name"].endswith("-wal") for r in records)
    modes = {r["name"]: r["header"]["mode"] for r in records if r.get("header")}
    print("\nJournal mode from file header (no SQLite connection opened):")
    for name, mode in modes.items():
        print(f"  {name}: {mode}")
    print(f"WAL side file present: {wal_present}")
    if not wal_present:
        print("  NOTE: no -wal file. Either the agent is not in WAL mode, or it")
        print("  was closed and the TRUNCATE checkpoint removed it. Confirm the")
        print("  agent was running when this was taken.")

    print("\nShort-interval stability (live databases are expected to change):")
    for r in records:
        s = r.get("stability")
        if s and s.get("identical") is not None:
            state = "unchanged" if s["identical"] else "changed"
            print(f"  {r['name']}: {state} over {s['interval_seconds']}s")

    result = {
        "test": "hermes_acquisition_test",
        "version": "1.0",
        "verdict": verdict,
        "environment": environment_record(),
        "hermes_home": str(home),
        "copy_destination": str(dest_dir),
        "databases_found": [str(p) for p in databases],
        "databases_excluded": [str(p) for p in excluded],
        "exclusion_rule": list(EXCLUDED_DIRS),
        "wal_side_file_present": wal_present,
        "records": records,
    }
    out_path = dest_dir / "acquisition_test_result.json"
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"\nFull result written to: {out_path}")
    print("Keep this file. It is the provenance record for the acquisition "
          "method the harness uses.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

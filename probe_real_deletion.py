r"""
Real deletion probe: what survives when Hermes deletes a session.

Difference from probe_deletion.py
---------------------------------
That probe tested the SQLite library on a synthetic database. It established
that freed pages keep their bytes on this machine. This probe tests Hermes'
OWN deletion path on the real state.db, which is a different question.

Source (hermes_state.py @ fb8d824, delete_session) shows deletion:
  - runs plain DELETE FROM messages / DELETE FROM sessions, no VACUUM
  - cascade-deletes delegate subagent children
  - orphans branch children (parent_session_id -> NULL)
  - removes on-disk transcript files (.json / .jsonl / request_dump_*)
    from the sessions/ directory
  - fires FTS triggers that DELETE the row from messages_fts and
    messages_fts_trigram

So there are four surfaces to check, not one:
  1. the live database (queryable rows)
  2. freed pages in the database file (carvable bytes)
  3. the FTS index tables
  4. transcript files in sessions/

The interesting result is a canary that is NOT queryable but IS present in
the raw bytes. That is recoverable deleted evidence.

How to run
----------
Use the Hermes interpreter so the SQLite build matches:

  $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

STAGE 1, before deleting anything:

  & $py probe_real_deletion.py --stage before

  It copies state.db, lists the sessions it can see, and records every
  message body so it knows what to look for later.

STAGE 2, delete a session using Hermes itself. Whatever the normal user
route is (a CLI command, a slash command, the dashboard). Note which
session you deleted.

STAGE 3:

  & $py probe_real_deletion.py --stage after

  It copies state.db again and reports, per session, what is still
  queryable, what is gone from the query but still in the file bytes,
  and what has been wiped entirely.

Safety
------
Never opens the live database. It copies raw bytes first and reads only
the copy, because opening a database can modify it (-shm creation, journal
files, and on WAL installs a checkpoint on close that would destroy frame
history). Copies are written under ./deletion_probe/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

READ_CHUNK = 1024 * 1024
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
WORKDIR = Path.cwd() / "deletion_probe"

# A canary is any token that is distinctive enough to survive a raw byte
# search without matching noise. Study canaries look like CANARY-ALPHA-7731.
CANARY_RE = re.compile(r"\b[A-Z][A-Z0-9]{2,}-[A-Z0-9]{2,}-[A-Z0-9]{3,}\b")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "hermes"
    return Path.home() / ".hermes"


def sha256_of(path: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(READ_CHUNK), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def copy_database(db: Path, dest_dir: Path, tag: str) -> Dict:
    """Raw byte copy of the database and any side files. No SQLite involved."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    record = {"source": str(db), "tag": tag, "files": []}
    targets = [db] + [db.with_name(db.name + s) for s in SIDE_SUFFIXES]
    for src in targets:
        if not src.exists():
            continue
        dst = dest_dir / f"{tag}_{src.name}"
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            for chunk in iter(lambda: fin.read(READ_CHUNK), b""):
                fout.write(chunk)
        record["files"].append({
            "name": src.name,
            "copy": str(dst),
            "bytes": dst.stat().st_size,
            "sha256": sha256_of(dst),
        })
    return record


def read_sessions(db_copy: Path) -> Dict:
    """Enumerate sessions and message bodies from a COPY, read-only."""
    out = {"sessions": [], "messages": [], "fts_rows": None, "error": None}
    try:
        conn = sqlite3.connect(f"file:{db_copy.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    try:
        for row in conn.execute(
            "SELECT id, title, started_at, ended_at, message_count, archived "
            "FROM sessions ORDER BY started_at"
        ):
            out["sessions"].append({
                "id": row[0], "title": row[1], "started_at": row[2],
                "ended_at": row[3], "message_count": row[4], "archived": row[5],
            })
        for row in conn.execute(
            "SELECT id, session_id, role, content, timestamp, active, compacted "
            "FROM messages ORDER BY id"
        ):
            out["messages"].append({
                "id": row[0], "session_id": row[1], "role": row[2],
                "content": row[3] or "", "timestamp": row[4],
                "active": row[5], "compacted": row[6],
            })
        try:
            out["fts_rows"] = conn.execute(
                "SELECT COUNT(*) FROM messages_fts"
            ).fetchone()[0]
        except sqlite3.Error:
            out["fts_rows"] = None
    except sqlite3.Error as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()
    return out


def extract_canaries(messages: List[Dict]) -> Dict[str, List[str]]:
    """Map canary token -> session ids that contained it."""
    found: Dict[str, List[str]] = {}
    for m in messages:
        for token in CANARY_RE.findall(m["content"]):
            found.setdefault(token, [])
            if m["session_id"] not in found[token]:
                found[token].append(m["session_id"])
    return found


def scan_bytes(path: Path, needles: List[str]) -> Dict[str, bool]:
    """Raw byte search. Sees freed pages, which SQL queries cannot."""
    if not needles:
        return {}
    found = {n: False for n in needles}
    encoded = {n: n.encode("utf-8") for n in needles}
    overlap = max(len(b) for b in encoded.values()) - 1
    tail = b""
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(READ_CHUNK), b""):
            window = tail + chunk
            for name, needle in encoded.items():
                if not found[name] and needle in window:
                    found[name] = True
            tail = window[-overlap:] if overlap else b""
    return found


def inventory_sessions_dir(home: Path) -> List[Dict]:
    """Transcript files, which delete_session also removes."""
    sdir = home / "sessions"
    if not sdir.exists():
        return []
    items = []
    for p in sorted(sdir.rglob("*")):
        if p.is_file():
            items.append({
                "name": str(p.relative_to(sdir)),
                "bytes": p.stat().st_size,
                "sha256": sha256_of(p),
            })
    return items


def stage_before(db: Path, home: Path) -> int:
    WORKDIR.mkdir(parents=True, exist_ok=True)
    copy_rec = copy_database(db, WORKDIR, "before")
    db_copy = Path(copy_rec["files"][0]["copy"])
    data = read_sessions(db_copy)
    if data["error"]:
        print(f"ERROR reading copy: {data['error']}")
        return 2

    canaries = extract_canaries(data["messages"])
    files = inventory_sessions_dir(home)

    print(f"Sessions found: {len(data['sessions'])}")
    for s in data["sessions"]:
        started = (datetime.fromtimestamp(s["started_at"], timezone.utc).isoformat()
                   if s["started_at"] else "unknown")
        n = sum(1 for m in data["messages"] if m["session_id"] == s["id"])
        print(f"  {s['id']}")
        print(f"    title    : {s['title']}")
        print(f"    started  : {started}")
        print(f"    messages : {n}")
    print(f"\nMessages recorded : {len(data['messages'])}")
    print(f"FTS index rows    : {data['fts_rows']}")
    print(f"Canary tokens seen: {len(canaries)}")
    for token, sids in sorted(canaries.items()):
        print(f"  {token}  (session {', '.join(sids)})")
    print(f"Transcript files in sessions/: {len(files)}")

    manifest = {
        "probe": "hermes_real_deletion",
        "stage": "before",
        "captured_utc": utc_now(),
        "hermes_home": str(home),
        "database": str(db),
        "copy": copy_rec,
        "sessions": data["sessions"],
        "messages": [
            {k: m[k] for k in ("id", "session_id", "role", "timestamp",
                               "active", "compacted")}
            for m in data["messages"]
        ],
        "message_contents": {str(m["id"]): m["content"] for m in data["messages"]},
        "fts_rows": data["fts_rows"],
        "canaries": canaries,
        "sessions_dir_files": files,
    }
    out = WORKDIR / "before.json"
    out.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"\nWritten: {out}")
    if not canaries:
        print("\nNOTE: no canary tokens detected. The scan will still work, but")
        print("      it is far more reliable with distinctive strings. Consider")
        print("      starting a session containing tokens like CANARY-ALPHA-7731")
        print("      before testing deletion.")
    print("\nNext: delete ONE session using Hermes itself, then run --stage after")
    return 0


def stage_after(db: Path, home: Path) -> int:
    before_path = WORKDIR / "before.json"
    if not before_path.exists():
        print(f"No before.json at {before_path}. Run --stage before first.")
        return 2
    before = json.loads(before_path.read_text(encoding="utf-8"))

    copy_rec = copy_database(db, WORKDIR, "after")
    db_copy = Path(copy_rec["files"][0]["copy"])
    data = read_sessions(db_copy)
    if data["error"]:
        print(f"ERROR reading copy: {data['error']}")
        return 2

    before_ids = {s["id"] for s in before["sessions"]}
    after_ids = {s["id"] for s in data["sessions"]}
    removed = sorted(before_ids - after_ids)
    kept = sorted(before_ids & after_ids)

    print(f"Sessions before : {len(before_ids)}")
    print(f"Sessions after  : {len(after_ids)}")
    print(f"Removed         : {len(removed)}")
    for sid in removed:
        print(f"  {sid}")
    if not removed:
        print("\nNo session was removed. Delete one through Hermes, then re-run.")
        return 1

    canaries: Dict[str, List[str]] = before["canaries"]
    deleted_canaries = [c for c, sids in canaries.items()
                        if any(s in removed for s in sids)]
    kept_canaries = [c for c, sids in canaries.items()
                     if all(s in kept for s in sids)]

    # Queryable check: does any surviving row still contain the token?
    live_text = "\n".join(m["content"] for m in data["messages"])
    queryable = {c: (c in live_text) for c in deleted_canaries}

    # Byte-level check on the post-deletion file. This is the one that matters.
    in_bytes = scan_bytes(db_copy, deleted_canaries + kept_canaries)

    after_files = inventory_sessions_dir(home)
    before_names = {f["name"] for f in before["sessions_dir_files"]}
    after_names = {f["name"] for f in after_files}
    files_removed = sorted(before_names - after_names)

    print(f"\nCanaries belonging to deleted session(s): {len(deleted_canaries)}")
    print(f"{'canary':<34}{'queryable':<12}{'in file bytes':<15}{'verdict'}")
    recoverable, wiped = [], []
    for c in sorted(deleted_canaries):
        q = queryable.get(c, False)
        b = in_bytes.get(c, False)
        if not q and b:
            verdict = "RECOVERABLE"
            recoverable.append(c)
        elif not q and not b:
            verdict = "wiped"
            wiped.append(c)
        else:
            verdict = "still live (not deleted?)"
        print(f"{c:<34}{str(q):<12}{str(b):<15}{verdict}")

    if kept_canaries:
        ok = all(in_bytes.get(c) for c in kept_canaries)
        print(f"\nControl (canaries from sessions NOT deleted): "
              f"{'all still present' if ok else 'MISSING - run is suspect'}")

    print(f"\nFTS index rows: {before['fts_rows']} -> {data['fts_rows']}")
    print(f"Transcript files removed from sessions/: {len(files_removed)}")
    for f in files_removed:
        print(f"  {f}")

    if recoverable:
        verdict = "recoverable"
        print(f"\nRESULT: {len(recoverable)} of {len(deleted_canaries)} deleted "
              f"canaries remain in the database file after deletion.")
        print("  Deleted session content is carvable on this environment.")
    elif wiped:
        verdict = "wiped"
        print(f"\nRESULT: all {len(wiped)} deleted canaries are gone from the file.")
        print("  Something in Hermes' deletion path removes the bytes, even though")
        print("  the library preserves freed pages. Worth finding out what.")
    else:
        verdict = "inconclusive"
        print("\nRESULT: inconclusive. No canary was clearly deleted.")

    out = {
        "probe": "hermes_real_deletion",
        "stage": "after",
        "captured_utc": utc_now(),
        "verdict": verdict,
        "copy": copy_rec,
        "sessions_removed": removed,
        "sessions_kept": kept,
        "canaries_of_deleted_sessions": deleted_canaries,
        "queryable_after_delete": queryable,
        "present_in_file_bytes": in_bytes,
        "recoverable": recoverable,
        "wiped": wiped,
        "fts_rows_before": before["fts_rows"],
        "fts_rows_after": data["fts_rows"],
        "transcript_files_removed": files_removed,
    }
    out_path = WORKDIR / "after.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nWritten: {out_path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--stage", choices=["before", "after"], required=True)
    ap.add_argument("--db", type=Path, default=None,
                    help="Path to state.db. Defaults to the Hermes home.")
    args = ap.parse_args()

    home = hermes_home()
    db = args.db or (home / "state.db")
    if not db.exists():
        print(f"state.db not found at {db}")
        print("Start Hermes and send a message so the session store is created.")
        return 2

    print(f"Hermes home : {home}")
    print(f"Database    : {db} ({db.stat().st_size:,} bytes)")
    print(f"SQLite      : {sqlite3.sqlite_version}")
    print(f"Stage       : {args.stage}\n")

    return stage_before(db, home) if args.stage == "before" else stage_after(db, home)


if __name__ == "__main__":
    raise SystemExit(main())

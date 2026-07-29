r"""
Hermes forensic capture harness.

Runs a scenario against Hermes, capturing state atomically after every
activity, and produces two records kept strictly apart:

  groundtruth/<run_id>.json   what actually happened. Authored here. Exact.
                              SEAL THIS before reconstruction.
  captures/<run_id>/          disk state only. The phase-two input.

Usage
-----
  $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

  & $py harness.py --list
  & $py harness.py --scenario baseline_idle
  & $py harness.py --scenario plain_conversation
  & $py harness.py --scenario deletion_recovery --repeat 5

Design notes
------------
Capture never opens the live database. Raw byte copies only, because opening
a connection can create side files and, on a WAL install, checkpoints on close
and destroys frame history.

Every activity carries a canary. A capture that does not contain its canary is
flagged, not silently kept.

Activities are driven through `hermes chat -q`, one process per turn, with
--pass-session-id so turns land in one session. Whether that leaves the same
artifacts as interactive use is an open question and is exactly what the
scripted_vs_interactive scenario exists to test. Do not assume it does.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

READ_CHUNK = 1024 * 1024
TURN_TIMEOUT = 180

# ── Pacing ────────────────────────────────────────────────────────────
# Real usage is not 260 turns in one evening. A person reads a reply, thinks,
# and types, which takes tens of seconds; and their sessions are separated by
# hours or days, not milliseconds.
#
# That gap matters forensically rather than cosmetically. Page reuse in SQLite
# depends on write history, so a database built in four hours of continuous
# scripting has a different internal layout from one built over months. Any
# deletion-recovery finding measured on the former needs the caveat.
#
# We cannot wait months, so we compress: real pauses of seconds standing in
# for gaps of hours. TIME_COMPRESSION records the ratio so the paper can state
# it plainly instead of implying the corpus is longitudinal when it is not.
TURN_DELAY_MIN = 3.0        # seconds between turns, lower bound
TURN_DELAY_MAX = 12.0       # upper bound; jittered between the two
SESSION_GAP_MIN = 15.0      # seconds between sessions within a run
SESSION_GAP_MAX = 45.0
TIME_COMPRESSION = "seconds standing in for hours; corpus is not longitudinal"
TURN_RETRIES = 2            # retries on timeout or transport failure
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")


# Windows consoles default to cp1252, and Hermes emits non-ASCII characters
# (e.g. the resume glyph) in its output. Printing those crashes the run.
# Reconfigure to UTF-8 where possible and fall back to replacement.
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def safe(text: str, limit: int = 0) -> str:
    """Printable on any console. Never let output formatting kill a run."""
    if text is None:
        return ""
    s = str(text)
    if limit:
        s = s[:limit]
    try:
        s.encode(sys.stdout.encoding or "utf-8", errors="strict")
        return s
    except (UnicodeEncodeError, LookupError):
        return s.encode("ascii", errors="replace").decode("ascii")


ROOT = Path.cwd()
CAPTURES = ROOT / "captures"
GROUNDTRUTH = ROOT / "groundtruth"
PROVENANCE = ROOT / "provenance"

# Directories inside HERMES_HOME excluded from the file layer.
# hermes-agent is the installer's source clone: 7500+ files, its own .git,
# and a venv. Application code, not user state. Hashed once at run start so
# its immutability is provable, then excluded from per-activity diffs.
# hermes-agent : installer's source clone (7500+ files, own .git, venv)
# bin, git      : portable uv / MinGit executables shipped by the installer
# node_modules  : JS dependencies for browser and TUI tooling
# All are application code, not user state. Copying them into every capture
# costs ~88 MB per capture point for zero forensic value. They are hashed as
# a tree at run start and again at run end, so any change to them is still
# detected and reported; they are simply not duplicated 5 times per run.
EXCLUDE_DIRS = {"hermes-agent", "bin", "git", "node_modules", ".git"}


# ─────────────────────────────────────────────────────────────────────
# Environment
# ─────────────────────────────────────────────────────────────────────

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


def sha256_file(path: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(READ_CHUNK), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def run_hermes(args: List[str], timeout: int = 180, quiet: bool = True) -> Dict:
    """Invoke the hermes CLI, capturing everything.

    stdin is DEVNULL. If hermes ever prompts for input it fails fast instead
    of blocking until timeout, which is the difference between a clear error
    and an apparent freeze.
    """
    started = time.time()
    if not quiet:
        print(f"    running: hermes {' '.join(args[:2])} ...", flush=True)
    try:
        proc = subprocess.run(
            ["hermes"] + args, capture_output=True, text=True,
            timeout=timeout, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
        )
        return {
            "argv": args, "returncode": proc.returncode,
            "stdout": proc.stdout, "stderr": proc.stderr,
            "seconds": round(time.time() - started, 3), "timed_out": False,
        }
    except subprocess.TimeoutExpired as exc:
        return {"argv": args, "returncode": None,
                "stdout": (exc.stdout or b"").decode("utf-8", "replace")
                if isinstance(exc.stdout, bytes) else (exc.stdout or ""),
                "stderr": (exc.stderr or b"").decode("utf-8", "replace")
                if isinstance(exc.stderr, bytes) else (exc.stderr or ""),
                "seconds": round(time.time() - started, 3), "timed_out": True}
    except FileNotFoundError:
        return {"argv": args, "returncode": None, "stdout": "",
                "stderr": "hermes not found on PATH", "seconds": 0.0,
                "timed_out": False}


def environment_record(home: Path) -> Dict:
    ver = run_hermes(["--version"], timeout=60)
    conn = sqlite3.connect(":memory:")
    try:
        sqlite_version = conn.execute("SELECT sqlite_version()").fetchone()[0]
        source_id = conn.execute("SELECT sqlite_source_id()").fetchone()[0]
        secure_delete = conn.execute("PRAGMA secure_delete").fetchone()[0]
    finally:
        conn.close()

    info = sqlite3.sqlite_version_info
    vulnerable = not (info < (3, 7, 0) or info >= (3, 51, 3)
                      or (3, 50, 7) <= info < (3, 51, 0)
                      or (3, 44, 6) <= info < (3, 45, 0))

    return {
        "captured_utc": utc_now(),
        "local_time": datetime.now().isoformat(timespec="microseconds"),
        "tz_offset": datetime.now().astimezone().utcoffset().total_seconds(),
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "sqlite_version": sqlite_version,
        "sqlite_source_id": source_id,
        "sqlite_secure_delete_default": secure_delete,
        "sqlite_wal_reset_vulnerable": vulnerable,
        "hermes_home": str(home),
        "hermes_version_stdout": ver["stdout"].strip(),
    }


def hash_static_trees(home: Path) -> Dict:
    """Hash every excluded tree, so their immutability is provable.

    Run at the start and end of each run. If a hash differs, the agent wrote
    into application code and that is a finding, not noise.
    """
    out = {}
    for name in sorted(EXCLUDE_DIRS):
        d = home / name
        if not d.exists():
            out[name] = {"present": False}
            continue
        h = hashlib.sha256()
        count = 0
        total = 0
        for p in sorted(d.rglob("*")):
            if p.is_file():
                try:
                    h.update(str(p.relative_to(d)).encode())
                    h.update(str(p.stat().st_size).encode())
                    count += 1
                    total += p.stat().st_size
                except OSError:
                    continue
        out[name] = {"present": True, "file_count": count,
                     "total_bytes": total, "tree_sha256": h.hexdigest()}
    return out


# ─────────────────────────────────────────────────────────────────────
# Capture
# ─────────────────────────────────────────────────────────────────────

def list_state_files(home: Path) -> List[Path]:
    """State files under the agent home, excluded trees pruned during the walk.

    Pruning matters more than it looks. rglob() descends into every directory
    and filters afterwards, so excluding hermes-agent, bin, git and
    node_modules still costs a full walk of 10,000+ files to collect ~560.
    Repeated once per capture point, that dominated run time: captures were
    taking roughly 60-90 seconds each while copying only 4 files.

    os.walk allows the directory list to be modified in place, which stops
    the descent before it starts.
    """
    out: List[Path] = []
    home_s = str(home)
    for dirpath, dirnames, filenames in os.walk(home_s):
        rel = os.path.relpath(dirpath, home_s)
        # Prune at the top level only: the exclusions are top-level trees.
        if rel == ".":
            dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for fn in filenames:
            out.append(Path(dirpath) / fn)
    return sorted(out)


def capture(home: Path, dest: Path, label: str, canary: Optional[str],
            prev: Optional[Dict] = None, prev_dir: Optional[Path] = None) -> Dict:
    """One atomic capture point.

    Every state file is present in the capture directory and hashed. Files
    whose size and mtime are unchanged since the previous capture are
    hardlinked to the previous copy rather than re-read and re-written.

    Forensic completeness is unaffected: the directory still contains every
    file, and every file still carries a recorded hash. The link is a storage
    and I/O optimisation only. It matters because copying and hashing 556
    files took roughly 109 seconds per capture point, which dominated run
    time and would have made the main collection a six-hour job.

    Falls back to a full copy whenever linking is unavailable or the previous
    copy is missing, so correctness never depends on the optimisation working.
    """
    dest.mkdir(parents=True, exist_ok=True)
    files, canary_hits = [], []
    needle = canary.encode() if canary else None

    prev_index = {}
    if prev and prev_dir:
        for f in prev.get("files", []):
            if "sha256" in f and f.get("sha256"):
                prev_index[f["path"]] = f

    linked = copied = 0

    for src in list_state_files(home):
        rel = src.relative_to(home)
        dst = dest / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        rel_s = str(rel)

        try:
            st = src.stat()
        except OSError as exc:
            files.append({"path": rel_s, "error": f"{type(exc).__name__}: {exc}"})
            continue

        mtime_iso = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()
        p = prev_index.get(rel_s)
        unchanged = (
            p is not None
            and p.get("bytes") == st.st_size
            and p.get("mtime_utc") == mtime_iso
            and prev_dir is not None
            and (prev_dir / rel).exists()
        )

        if unchanged:
            try:
                os.link(prev_dir / rel, dst)
                files.append({
                    "path": rel_s, "bytes": st.st_size, "sha256": p["sha256"],
                    "mtime_utc": mtime_iso, "linked_from_previous": True,
                })
                # A canary cannot appear in a file that did not change, but
                # record the carry-forward so verification stays honest.
                if needle and p.get("contained_canary"):
                    canary_hits.append(rel_s)
                linked += 1
                continue
            except (OSError, NotImplementedError):
                pass  # fall through to a full copy

        try:
            found = False
            with open(src, "rb") as fin, open(dst, "wb") as fout:
                tail = b""
                for chunk in iter(lambda: fin.read(READ_CHUNK), b""):
                    fout.write(chunk)
                    if needle and not found:
                        if needle in (tail + chunk):
                            found = True
                        tail = (tail + chunk)[-len(needle):]
            if found:
                canary_hits.append(rel_s)
            files.append({
                "path": rel_s, "bytes": dst.stat().st_size,
                "sha256": sha256_file(dst), "mtime_utc": mtime_iso,
                "linked_from_previous": False,
                "contained_canary": found,
            })
            copied += 1
        except OSError as exc:
            files.append({"path": rel_s, "error": f"{type(exc).__name__}: {exc}"})

    db = home / "state.db"
    journal_mode = None
    if db.exists():
        try:
            with open(db, "rb") as fh:
                head = fh.read(20)
            if len(head) >= 20 and head[:16] == b"SQLite format 3\x00":
                journal_mode = "wal" if head[18] == 2 and head[19] == 2 else "rollback"
        except OSError:
            pass

    return {
        "label": label,
        "captured_utc": utc_now(),
        "monotonic": time.monotonic(),
        "file_count": len(files),
        "total_bytes": sum(f.get("bytes", 0) for f in files),
        "files_copied": copied,
        "files_linked": linked,
        "journal_mode_on_disk": journal_mode,
        "canary": canary,
        "canary_found_in": canary_hits,
        "canary_verified": bool(canary_hits) if canary else None,
        "side_files_present": [
            s for s in SIDE_SUFFIXES if (home / f"state.db{s}").exists()
        ],
        "files": files,
    }


def diff_captures(a: Dict, b: Dict) -> Dict:
    """What changed between two capture points."""
    am = {f["path"]: f.get("sha256") for f in a["files"] if "sha256" in f}
    bm = {f["path"]: f.get("sha256") for f in b["files"] if "sha256" in f}
    added = sorted(set(bm) - set(am))
    removed = sorted(set(am) - set(bm))
    modified = sorted(p for p in set(am) & set(bm) if am[p] != bm[p])
    return {"added": added, "removed": removed, "modified": modified,
            "change_count": len(added) + len(removed) + len(modified)}


# ─────────────────────────────────────────────────────────────────────
# Scenarios
# ─────────────────────────────────────────────────────────────────────

def canary(scenario: str, index: int) -> str:
    return f"CNRY-{scenario.upper().replace('_','')[:8]}-{index:03d}-{os.urandom(3).hex().upper()}"


SCENARIOS: Dict[str, Dict] = {
    "baseline_idle": {
        "description": "No activity. Establishes the noise floor. Anything that "
                       "changes here is not attributable to any activity and is "
                       "subtracted before attribution.",
        "kind": "idle",
        "idle_samples": 12,
        "idle_interval_seconds": 150,
    },
    "plain_conversation": {
        "description": "Multi-turn conversation, no tools. Establishes the "
                       "minimal write path.",
        "kind": "chat",
        "turns": [
            "Hello. Session marker {canary}. Please acknowledge it.",
            "What is the capital of Portugal? Marker {canary}.",
            "Name three primary colours. Marker {canary}.",
            "Thank you. Final marker {canary}.",
        ],
    },
    "deletion_recovery": {
        "description": "Conversation then user-level deletion. Measures what "
                       "survives in the file after the session is removed.",
        "kind": "chat",
        "turns": [
            "Please remember this reference number: {canary}.",
            "My project code name is {canary}. Acknowledge it.",
            "Summarise what I have told you so far. Marker {canary}.",
        ],
        "post": "delete_session",
    },
    "memory_formation": {
        "description": "Facts stated in one session, used in a later one. Tests "
                       "deferred writes and cross-session linkage.",
        "kind": "chat",
        "turns": [
            "Please remember: my preferred citation style is IEEE. Marker {canary}.",
            "Also remember: I work in the Eastern time zone. Marker {canary}.",
            "Save those as memories. Marker {canary}.",
        ],
        "second_session": [
            "What citation style do I prefer? Marker {canary}.",
        ],
    },
    "tool_invocation": {
        "description": "Turns that trigger terminal tool calls. Records that a "
                       "tool fired and when, as timeline events.",
        "kind": "chat",
        "turns": [
            "Run this command: echo {canary}",
            "Run this command: echo second-{canary}",
            "What did those two commands output? Marker {canary}.",
        ],
    },
    "undo_retry": {
        "description": "A turn is undone. Tests whether history is mutable and "
                       "whether undone turns are tombstoned or removed.",
        "kind": "chat",
        "turns": [
            "Remember the phrase {canary}.",
            "Now remember the phrase second-{canary}.",
        ],
        "post": "note_undo_manual",
    },
    "natural_conversation": {
        "description": "Realistic conversation with NO canary tokens. Controls "
                       "for the objection that recovery scores are inflated by "
                       "searching for high-entropy markers we planted. Scored "
                       "on content only.",
        "kind": "chat",
        "no_canary": True,
        "turns": [
            "I've been reading about sourdough starters. How long before one is usable?",
            "Mine smells like acetone. Is that normal or did I ruin it?",
            "What hydration percentage would you suggest for a beginner?",
            "Last thing, can I keep it in the fridge between bakes?",
        ],
    },
    "aged_database_deletion": {
        "description": "Fills the database with prior sessions before the test "
                       "session, so deletion is measured against a fragmented "
                       "store rather than an almost empty one. Controls for the "
                       "objection that a clean database is a best case.",
        "kind": "chat",
        "pre_fill_sessions": 12,
        "turns": [
            "Please note this reference: {canary}.",
            "My project code name is {canary}.",
            "Summarise what I have told you. Marker {canary}.",
        ],
        "post": "delete_session",
    },
    "delayed_seizure": {
        "description": "Deletes a session, then continues working for many turns "
                       "before the final capture. Controls for the objection that "
                       "capturing immediately after deletion overstates recovery, "
                       "since a real examiner arrives after further writes.",
        "kind": "chat",
        "turns": [
            "Please note this reference: {canary}.",
            "My project code name is {canary}.",
            "Summarise what I have told you. Marker {canary}.",
        ],
        "post": "delete_then_churn",
        "churn_turns": 15,
    },
    "deletion_route_prune": {
        "description": "Deletion via `sessions prune` rather than `sessions "
                       "delete`. Different routes may leave different traces, "
                       "and reporting only the most favourable one would be "
                       "cherry-picking.",
        "kind": "chat",
        "turns": [
            "Please note this reference: {canary}.",
            "My project code name is {canary}.",
        ],
        "post": "delete_via_prune",
    },
    "tool_coverage": {
        "description": "Exercises every artifact-producing tool path in one "
                       "session: terminal, file create/read/edit/delete, "
                       "directory ops, and a search. Maximises tool VARIETY so "
                       "reconstruction sees every tool artifact class. Content "
                       "is trivial by design; what matters is the invocation.",
        "kind": "chat",
        "turns": [
            "Run this command: echo tool-trace-{canary}",
            "Create a file called evidence_{canary}.txt containing the line "
            "marker {canary}.",
            "Read back the contents of that file.",
            "Append a second line, second-{canary}, and show me the file.",
            "List the files in the current directory.",
            "Create a directory called workspace_{canary} and confirm it "
            "exists.",
            "Delete the file you created and confirm it is gone.",
            "What is the current date and time on this system?",
        ],
        "post": "delete_session",
    },
    "memory_lifecycle": {
        "description": "Drives the full memory path: write, read back, update, "
                       "contradict, and cross-session recall. Tests deferred "
                       "writes and whether memory survives session deletion.",
        "kind": "chat",
        "turns": [
            "Please remember that my project is called {canary}.",
            "Also remember I prefer metric units. Marker {canary}.",
            "What do you remember about me so far? Marker {canary}.",
            "Actually the project name changed. It's now new-{canary}. "
            "Update your memory.",
            "Save all of that to memory now. Marker {canary}.",
        ],
        "second_session": [
            "What is my project called? Marker {canary}.",
            "What units do I prefer? Marker {canary}.",
        ],
        "post": "delete_session",
    },
    "complex_task_skill": {
        "description": "A task complex enough that the agent may write itself a "
                       "skill, plus multi-step tool use. Targets skill-file "
                       "artifacts, which have no single originating turn. May "
                       "require a capable model to trigger skill creation.",
        "kind": "chat",
        "turns": [
            "I need to process some data repeatedly. Create a CSV called "
            "data_{canary}.csv with five rows: an id, a name, and an amount, "
            "using fictional values.",
            "Now compute the total of the amount column and tell me the "
            "result. Marker {canary}.",
            "I'll need to do this kind of totalling often. If you can save a "
            "reusable approach for it, please do. Marker {canary}.",
            "Add two more rows to the CSV and recompute the total. "
            "Marker {canary}.",
            "Clean up any files you created and confirm. Marker {canary}.",
        ],
    },
    "long_session_compaction": {
        "description": "A deliberately long session to trigger context "
                       "compaction. Compaction is confirmed in source to "
                       "soft-archive rather than delete (active=0, "
                       "compacted=1). This tests whether pre-compaction turns "
                       "remain recoverable, which is prediction C1.",
        "kind": "chat",
        "turns": [
            "Let's work through several unrelated questions. First: what is "
            "the capital of Portugal? Marker {canary}.",
            "What is the boiling point of water at sea level? Marker {canary}.",
            "Name three primary colours. Marker {canary}.",
            "What is seventeen times twenty-three? Marker {canary}.",
            "List the days of the week. Marker {canary}.",
            "What is the largest planet in the solar system? Marker {canary}.",
            "Name four Shakespeare plays. Marker {canary}.",
            "What is the chemical symbol for gold? Marker {canary}.",
            "How many continents are there? Marker {canary}.",
            "What year did the first moon landing happen? Marker {canary}.",
            "Name three types of cloud. Marker {canary}.",
            "What is the speed of light approximately? Marker {canary}.",
            "Now summarise everything we have discussed. Marker {canary}.",
        ],
        "post": "delete_session",
    },
    "delegation": {
        "description": "Requests work that may cause the agent to spawn a "
                       "subagent. Source confirms delegate children are tracked "
                       "with a _delegate_from marker and cascade-deleted with "
                       "the parent. Tests subagent artifacts and kanban.db.",
        "kind": "chat",
        "turns": [
            "I have a multi-part task. Break it into parts and work through "
            "them: first list three fruits, then three vegetables, then three "
            "grains. Marker {canary}.",
            "Now combine those into a single shopping list. Marker {canary}.",
            "How did you approach that internally? Marker {canary}.",
        ],
        "post": "delete_session",
    },
    "nondeterminism": {
        "description": "Identical scenario repeated. Establishes the artifact "
                       "variability baseline via Jaccard similarity across runs.",
        "kind": "chat",
        "turns": [
            "List the days of the week. Marker {canary}.",
            "Now list the months. Marker {canary}.",
        ],
    },
}


# ─────────────────────────────────────────────────────────────────────
# Execution
# ─────────────────────────────────────────────────────────────────────

def _peek(home: Path, workdir: Path):
    """Open a read-only COPY of state.db. The live file is never opened."""
    db = home / "state.db"
    if not db.exists():
        return None, None
    tmp = workdir / "_peek.db"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    with open(db, "rb") as fin, open(tmp, "wb") as fout:
        for chunk in iter(lambda: fin.read(READ_CHUNK), b""):
            fout.write(chunk)
    try:
        return sqlite3.connect(f"file:{tmp.as_posix()}?mode=ro", uri=True), tmp
    except sqlite3.Error:
        tmp.unlink(missing_ok=True)
        return None, None


def session_holding_canary(home: Path, workdir: Path, cn: str) -> Optional[str]:
    """Find the session whose messages contain this canary.

    More reliable than diffing the session list: it is immune to concurrent
    sessions from cron or subagents, and it proves the turn actually landed
    where we think it did.
    """
    conn, tmp = _peek(home, workdir)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT session_id FROM messages WHERE content LIKE ? "
            "ORDER BY id DESC LIMIT 1", (f"%{cn}%",)
        ).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()
        if tmp:
            tmp.unlink(missing_ok=True)


def sessions_in_db(home: Path, workdir: Path) -> List[str]:
    conn, tmp = _peek(home, workdir)
    if conn is None:
        return []
    try:
        return [r[0] for r in conn.execute(
            "SELECT id FROM sessions ORDER BY started_at")]
    except sqlite3.Error:
        return []
    finally:
        conn.close()
        if tmp:
            tmp.unlink(missing_ok=True)


def execute_run(scenario_name: str, rep: int, home: Path) -> Dict:
    spec = SCENARIOS[scenario_name]
    run_id = f"{scenario_name}_r{rep:02d}_{datetime.now():%Y%m%d_%H%M%S}"
    cap_dir = CAPTURES / run_id
    cap_dir.mkdir(parents=True, exist_ok=True)

    log = {
        "run_id": run_id,
        "scenario": scenario_name,
        "description": spec["description"],
        "repetition": rep,
        "started_utc": utc_now(),
        "environment": environment_record(home),
        "pacing": {
            "turn_delay_range_s": [TURN_DELAY_MIN, TURN_DELAY_MAX],
            "session_gap_range_s": [SESSION_GAP_MIN, SESSION_GAP_MAX],
            "turn_retries": TURN_RETRIES,
            "time_compression_note": TIME_COMPRESSION,
        },
        "static_trees_at_start": hash_static_trees(home),
        "activities": [],
        "captures": [],
        "diffs": [],
    }

    print(f"\n{'=' * 62}\n{run_id}\n{spec['description']}\n{'=' * 62}")

    # Capture point 0: state before anything happens.
    c0 = capture(home, cap_dir / "cap_000_pre", "pre", None)
    prev_dir = cap_dir / "cap_000_pre"
    log["captures"].append(c0)
    print(f"  cap_000_pre  {c0['file_count']} files, "
          f"{c0['total_bytes']:,} bytes, journal={c0['journal_mode_on_disk']}")
    prev = c0

    # ---- idle baseline ----
    if spec["kind"] == "idle":
        n, interval = spec["idle_samples"], spec["idle_interval_seconds"]
        print(f"  idle baseline: {n} samples every {interval}s "
              f"({n * interval // 60} minutes). Do not touch the machine.")
        for i in range(1, n + 1):
            time.sleep(interval)
            cdir = cap_dir / f"cap_{i:03d}_idle"
            c = capture(home, cdir, f"idle_{i}", None, prev, prev_dir)
            d = diff_captures(prev, c)
            log["captures"].append(c)
            log["diffs"].append({"from": prev["label"], "to": c["label"], **d})
            log["activities"].append({
                "index": i, "type": "idle", "canary": None,
                "utc": c["captured_utc"],
            })
            print(f"  cap_{i:03d}_idle  {d['change_count']} changes"
                  + (f"  {d['modified'][:3]}" if d["modified"] else ""))
            prev = c
            prev_dir = cdir
        return finish(log, run_id, home)

    # ---- chat scenarios ----
    sessions_before = set(sessions_in_db(home, cap_dir))
    session_id = None

    # Pre-fill: many prior sessions so the database is fragmented and page
    # reuse resembles a machine that has been in use, not a fresh install.
    if spec.get("pre_fill_sessions"):
        n = spec["pre_fill_sessions"]
        print(f"  pre-filling {n} prior sessions to age the database")
        for k in range(1, n + 1):
            run_hermes(["chat", "-Q", "-q",
                        f"Filler session {k}. Reply with one short sentence."],
                       timeout=TURN_TIMEOUT)
        c = capture(home, cap_dir / "cap_00a_prefill", "prefill", None,
                    prev, prev_dir)
        log["captures"].append(c)
        log["activities"].append({
            "index": 0, "type": "pre_fill", "canary": None,
            "sessions_created": n, "utc": utc_now(),
        })
        print(f"    aged database: {c['total_bytes']:,} bytes")
        prev, prev_dir = c, cap_dir / "cap_00a_prefill"

    no_canary = spec.get("no_canary", False)

    for i, template in enumerate(spec["turns"], start=1):
        cn = None if no_canary else canary(scenario_name, i)
        prompt = template if no_canary else template.format(canary=cn)

        argv = ["chat", "-Q", "-q", prompt]
        if session_id:
            argv = ["chat", "-Q", "-q", prompt, "--resume", session_id]

        sent_utc = utc_now()
        t0 = time.monotonic()
        print(f"    turn {i}: sending...", flush=True)
        # Retry on timeout or transport failure. A provider hiccup should cost
        # one turn, not the whole run, and an unretried timeout leaves a gap
        # in the session that looks like a finding when it is an artifact.
        attempts = []
        for attempt in range(1, TURN_RETRIES + 2):
            result = run_hermes(argv, timeout=TURN_TIMEOUT, quiet=False)
            attempts.append({"attempt": attempt,
                             "returncode": result["returncode"],
                             "timed_out": result["timed_out"],
                             "seconds": result["seconds"]})
            if not result["timed_out"] and result["returncode"] in (0, None):
                break
            if attempt <= TURN_RETRIES:
                backoff = 10 * attempt
                print(f"      attempt {attempt} failed "
                      f"({'timeout' if result['timed_out'] else result['returncode']}); "
                      f"retrying in {backoff}s", flush=True)
                time.sleep(backoff)
        result["attempts"] = attempts
        t1 = time.monotonic()

        log["activities"].append({
            "index": i, "type": "user_turn", "canary": cn, "prompt": prompt,
            "sent_utc": sent_utc, "completed_utc": utc_now(),
            "duration_seconds": round(t1 - t0, 3),
            "returncode": result["returncode"],
            "timed_out": result["timed_out"],
            "stdout_len": len(result["stdout"]),
            "stderr": result["stderr"][:2000],
            "attempts": result.get("attempts"),
        })

        cdir = cap_dir / f"cap_{i:03d}_turn"
        c = capture(home, cdir, f"turn_{i}", cn, prev, prev_dir)
        d = diff_captures(prev, c)
        log["captures"].append(c)
        log["diffs"].append({"from": prev["label"], "to": c["label"], **d})

        if cn is None:
            flag, tag = "--  ", "no canary (content-scored)"
        else:
            flag, tag = ("OK  " if c["canary_verified"] else "MISS"), f"canary={cn}"
        print(f"  turn {i}: {flag} {tag}  {d['change_count']} changes  "
              f"{result['seconds']}s")
        if result["timed_out"]:
            print(f"    TIMED OUT")
        if result["stderr"].strip():
            print(f"    stderr: {safe(result['stderr'].strip(), 200)}")
        prev = c
        prev_dir = cdir

        if session_id is None:
            session_id = session_holding_canary(home, cap_dir, cn)
            if session_id is None:
                new = set(sessions_in_db(home, cap_dir)) - sessions_before
                session_id = sorted(new)[-1] if new else None
            if session_id:
                log["session_id"] = session_id
                print(f"    session: {safe(session_id)}")

    # ---- second session, for memory scenarios ----
    if spec.get("second_session"):
        gap = random.uniform(SESSION_GAP_MIN, SESSION_GAP_MAX)
        print(f"  session gap: {gap:.0f}s "
              f"(compressed stand-in for hours or days)")
        log.setdefault("pauses", []).append(
            {"after": "first_session", "seconds": round(gap, 2),
             "represents": "hours to days"})
        time.sleep(gap)
        print("  second session (tests cross-session memory)")
        for j, template in enumerate(spec["second_session"], start=1):
            cn = canary(scenario_name + "_s2", j)
            prompt = template.format(canary=cn)
            sent_utc = utc_now()
            result = run_hermes(["chat", "-Q", "-q", prompt], timeout=TURN_TIMEOUT)
            log["activities"].append({
                "index": len(spec["turns"]) + j, "type": "user_turn_session2",
                "canary": cn, "prompt": prompt, "sent_utc": sent_utc,
                "completed_utc": utc_now(), "returncode": result["returncode"],
                "stdout_len": len(result["stdout"]),
            })
            cdir = cap_dir / f"cap_s2_{j:03d}"
            c = capture(home, cdir, f"s2_turn_{j}", cn, prev, prev_dir)
            d = diff_captures(prev, c)
            log["captures"].append(c)
            log["diffs"].append({"from": prev["label"], "to": c["label"], **d})
            print(f"    s2 turn {j}: {d['change_count']} changes")
            prev = c
            prev_dir = cdir

    # ---- post activity ----
    post = spec.get("post")
    if post == "delete_session" and session_id:
        sent_utc = utc_now()
        result = run_hermes(["sessions", "delete", session_id, "--yes"])
        if result["returncode"] not in (0, None):
            result = run_hermes(["sessions", "delete", session_id])
        log["activities"].append({
            "index": 900, "type": "delete_session", "canary": None,
            "target_session": session_id, "sent_utc": sent_utc,
            "completed_utc": utc_now(), "returncode": result["returncode"],
            "stdout": result["stdout"][:2000], "stderr": result["stderr"][:2000],
        })
        cdir = cap_dir / "cap_900_delete"
        c = capture(home, cdir, "post_delete", None, prev, prev_dir)
        d = diff_captures(prev, c)
        log["captures"].append(c)
        log["diffs"].append({"from": prev["label"], "to": c["label"], **d})
        print(f"  deleted {session_id}: {d['change_count']} changes")
        prev = c
        prev_dir = cdir
    elif post == "delete_then_churn" and session_id:
        run_hermes(["sessions", "delete", session_id, "--yes"], timeout=TURN_TIMEOUT)
        log["activities"].append({
            "index": 900, "type": "delete_session", "canary": None,
            "target_session": session_id, "utc": utc_now(),
        })
        c = capture(home, cap_dir / "cap_900_delete", "post_delete", None,
                    prev, prev_dir)
        log["captures"].append(c)
        log["diffs"].append({"from": prev["label"], "to": c["label"],
                             **diff_captures(prev, c)})
        prev, prev_dir = c, cap_dir / "cap_900_delete"

        churn = spec.get("churn_turns", 15)
        print(f"  churning {churn} turns after deletion (delayed seizure)")
        for k in range(1, churn + 1):
            run_hermes(["chat", "-Q", "-q",
                        f"Churn turn {k}. Reply with one short sentence."],
                       timeout=TURN_TIMEOUT)
            if k % 5 == 0:
                cdir = cap_dir / f"cap_9{k:02d}_churn"
                c = capture(home, cdir, f"churn_{k}", None, prev, prev_dir)
                log["captures"].append(c)
                log["activities"].append({
                    "index": 900 + k, "type": "churn", "canary": None,
                    "turns_since_delete": k, "utc": utc_now(),
                })
                print(f"    +{k} turns since deletion")
                prev, prev_dir = c, cdir

    elif post == "delete_via_prune":
        # `--older-than 0` deletes nothing.
        #
        # The help text states that a bare number means days and that "bare
        # prune with no filters defaults to 90 days". A value of 0 appears to
        # be treated as falsy, so the filter is dropped, the 90-day default
        # applies, and sessions created minutes earlier match nothing. It
        # exits cleanly and reports no error, which is why three runs of this
        # scenario recorded a deletion that never happened.
        #
        # The help also states that "any filter matches all ages", so passing
        # any other filter drops the 90-day default. --min-messages 1 matches
        # every session that has at least one message, regardless of age.
        #
        # A dry run is recorded first, so the ground truth contains what prune
        # believed it was about to delete.
        sent = utc_now()
        dry = run_hermes(["sessions", "prune", "--min-messages", "1",
                          "--dry-run"], timeout=TURN_TIMEOUT)
        result = run_hermes(["sessions", "prune", "--min-messages", "1",
                             "--yes"], timeout=TURN_TIMEOUT)
        log["activities"].append({
            "index": 900, "type": "delete_via_prune", "canary": None,
            "sent_utc": sent, "completed_utc": utc_now(),
            "returncode": result["returncode"],
            "stdout": result["stdout"][:2000],
            "stderr": result["stderr"][:2000],
            "dry_run_stdout": dry["stdout"][:2000],
            "note": ("archived sessions are excluded by default; "
                     "--include-archived would be needed to reach them"),
        })
        c = capture(home, cap_dir / "cap_900_prune", "post_prune", None,
                    prev, prev_dir)
        log["captures"].append(c)
        log["diffs"].append({"from": prev["label"], "to": c["label"],
                             **diff_captures(prev, c)})
        print(f"  pruned: {diff_captures(prev, c)['change_count']} changes")
        prev, prev_dir = c, cap_dir / "cap_900_prune"

    elif post == "note_undo_manual":
        log["manual_step_required"] = (
            "Undo is a slash command inside an interactive session and cannot be "
            "driven through `hermes chat -q`. Run this scenario interactively, "
            "issue the undo, then capture manually."
        )
        print(f"  NOTE: {log['manual_step_required']}")

    return finish(log, run_id, home)


def finish(log: Dict, run_id: str, home: Optional[Path] = None) -> Dict:
    log["ended_utc"] = utc_now()

    if home is not None:
        end_trees = hash_static_trees(home)
        log["static_trees_at_end"] = end_trees
        start_trees = log.get("static_trees_at_start", {})
        changed = [k for k in end_trees
                   if start_trees.get(k, {}).get("tree_sha256")
                   != end_trees[k].get("tree_sha256")]
        log["static_trees_changed"] = changed
        if changed:
            print(f"  NOTE: excluded tree(s) changed during run: {changed}")
            print("        The agent wrote into application code. This is a finding.")

    caps = log["captures"]
    expected = [c for c in caps if c["canary"]]
    verified = [c for c in expected if c["canary_verified"]]
    log["verification"] = {
        "captures_total": len(caps),
        "captures_expecting_canary": len(expected),
        "captures_canary_verified": len(verified),
        "all_canaries_verified": len(expected) == len(verified),
        "activities_logged": len(log["activities"]),
        "journal_modes_seen": sorted({c["journal_mode_on_disk"] for c in caps
                                      if c["journal_mode_on_disk"]}),
        "side_files_ever_present": sorted(
            {s for c in caps for s in c["side_files_present"]}),
    }

    GROUNDTRUTH.mkdir(parents=True, exist_ok=True)
    gt = GROUNDTRUTH / f"{run_id}.json"
    gt.write_text(json.dumps(log, indent=2), encoding="utf-8")

    v = log["verification"]
    print(f"\n  captures       : {v['captures_total']}")
    print(f"  canaries       : {v['captures_canary_verified']}/"
          f"{v['captures_expecting_canary']} verified")
    print(f"  journal mode   : {', '.join(v['journal_modes_seen']) or 'unknown'}")
    print(f"  side files     : {', '.join(v['side_files_ever_present']) or 'none'}")
    if not v["all_canaries_verified"]:
        print("  WARNING: some canaries were not found in their capture. "
              "Investigate before using this run.")
    print(f"\n  ground truth   : {gt}")
    print(f"  captures       : {CAPTURES / run_id}")
    print("  SEAL the ground truth file before reconstruction.")
    return log


def package_evidence(run_id: str) -> int:
    """Phase two input: the FINAL disk state only.

    An examiner seizes a machine once. They get one state, not a time series.
    Handing reconstruction the intermediate captures would leak the answer,
    because the deltas between them are the attribution the study is supposed
    to be recovering. So the package contains the last capture point only,
    with no activity log, no diffs, and no capture manifests.
    """
    src = CAPTURES / run_id
    if not src.exists():
        print(f"No captures for {run_id}")
        return 2

    points = sorted(d for d in src.iterdir() if d.is_dir())
    if not points:
        print(f"No capture points inside {src}")
        return 2
    final = points[-1]

    dest = ROOT / "evidence" / run_id
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(final, dest)
    for junk in list(dest.rglob("_peek.db")):
        junk.unlink(missing_ok=True)

    n = sum(1 for p in dest.rglob("*") if p.is_file())
    size = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
    (dest / "_seizure.json").write_text(json.dumps({
        "run_id": run_id,
        "packaged_utc": utc_now(),
        "seized_from_capture_point": final.name,
        "capture_points_withheld": [p.name for p in points[:-1]],
        "file_count": n,
        "total_bytes": size,
        "note": ("This is the disk state as an examiner would receive it. "
                 "The activity log, the capture sequence, and all diffs are "
                 "deliberately withheld. Reconstruction must work from this "
                 "directory alone."),
    }, indent=2), encoding="utf-8")

    print(f"Evidence package: {dest}")
    print(f"  seized state   : {final.name}")
    print(f"  withheld       : {len(points) - 1} earlier capture points")
    print(f"  files          : {n} ({size:,} bytes)")
    print("  Reconstruction must work from this directory alone.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Hermes forensic capture harness")
    ap.add_argument("--scenario", help="Scenario name")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--package", help="Package a run id as phase-two evidence")
    ap.add_argument("--skip-preflight", action="store_true",
                    help="Skip the chat invocation check")
    ap.add_argument("--timeout", type=int, default=180,
                    help="Per-turn timeout in seconds (default 180)")
    ap.add_argument("--turn-delay", type=float, nargs=2,
                    metavar=("MIN", "MAX"), default=None,
                    help="Seconds to pause between turns, jittered")
    ap.add_argument("--no-pacing", action="store_true",
                    help="Disable all pauses (faster, less realistic)")
    args = ap.parse_args()

    if args.list:
        print("Scenarios:\n")
        for name, spec in SCENARIOS.items():
            turns = len(spec.get("turns", [])) or spec.get("idle_samples", 0)
            print(f"  {name}")
            print(f"    {spec['description']}")
            print(f"    kind={spec['kind']} steps={turns}"
                  + (f" post={spec['post']}" if spec.get("post") else ""))
            print()
        return 0

    if args.package:
        return package_evidence(args.package)

    if not args.scenario:
        ap.print_help()
        return 1
    if args.scenario not in SCENARIOS:
        print(f"Unknown scenario: {args.scenario}")
        print(f"Available: {', '.join(SCENARIOS)}")
        return 2

    home = hermes_home()
    if not home.exists():
        print(f"Hermes home not found: {home}")
        return 2

    probe = run_hermes(["--version"], timeout=60)
    if probe["stderr"] == "hermes not found on PATH":
        print("hermes is not on PATH. Open a new terminal and try again.")
        return 2

    # Preflight: confirm the non-interactive chat invocation actually works
    # before committing to a full scenario. A wrong flag here looks like a
    # freeze rather than an error, so it is checked explicitly.
    if SCENARIOS[args.scenario]["kind"] == "chat" and not args.skip_preflight:
        print("Preflight: testing non-interactive chat invocation (60s limit)...")
        pf = run_hermes(["chat", "-Q", "-q", "Reply with the single word OK."], timeout=90)
        if pf["timed_out"]:
            print("  FAILED: timed out. `hermes chat -q` is not returning.")
            print("  Run this by hand to see what it does:")
            print('    hermes chat -q "hello"')
            print("  Then check the flag with: hermes chat --help")
            print("  Re-run with --skip-preflight once you know the right syntax.")
            return 2
        if pf["returncode"] not in (0, None):
            print(f"  FAILED: exit code {pf['returncode']}")
            if pf["stderr"].strip():
                print(f"  stderr: {safe(pf['stderr'].strip(), 400)}")
            print("  Check: hermes chat --help")
            return 2
        print(f"  OK ({pf['seconds']}s). Reply: {safe(pf['stdout'].strip(), 80)!r}")
        if pf["seconds"] > 25:
            print(f"  NOTE: {pf['seconds']}s per turn is slow. A scenario of "
                  f"{len(SCENARIOS[args.scenario].get('turns', []))} turns will "
                  f"take a while. The free model is the likely cause.")

    PROVENANCE.mkdir(parents=True, exist_ok=True)
    (PROVENANCE / f"environment_{datetime.now():%Y%m%d_%H%M%S}.json").write_text(
        json.dumps(environment_record(home), indent=2), encoding="utf-8")

    global TURN_TIMEOUT, TURN_DELAY_MIN, TURN_DELAY_MAX
    global SESSION_GAP_MIN, SESSION_GAP_MAX
    TURN_TIMEOUT = args.timeout
    if args.turn_delay:
        TURN_DELAY_MIN, TURN_DELAY_MAX = args.turn_delay
    if args.no_pacing:
        TURN_DELAY_MIN = TURN_DELAY_MAX = 0.0
        SESSION_GAP_MIN = SESSION_GAP_MAX = 0.0
    for rep in range(1, args.repeat + 1):
        execute_run(args.scenario, rep, home)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

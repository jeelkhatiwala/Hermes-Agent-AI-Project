r"""
Collection runner: unattended execution of the full study plan.

What this does
--------------
Runs many scenario repetitions back to back, resetting Hermes to a known
clean state between runs, so that each run's deltas are attributable to that
run rather than to accumulated history from earlier ones.

Without reset, run 5 starts with four runs' worth of sessions, memory and
skills already on disk. Differential attribution breaks down, and the
nondeterminism measurement becomes meaningless because the starting state
differs every time.

Commands
--------
  $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

  & $py collect.py snapshot            # capture the clean state ONCE
  & $py collect.py status              # what is done, what remains
  & $py collect.py run                 # execute the plan, resumable
  & $py collect.py run --plan pilot    # short plan, ~1 hour
  & $py collect.py reset               # manually restore clean state

Reset semantics
---------------
Reset restores the study-relevant state directories from a snapshot taken
before any session existed. Credentials and configuration are preserved
because they are part of that snapshot. Application code (bin, git,
hermes-agent, node_modules) is never touched.

Restoring rather than deleting matters: deleting state.db leaves Hermes to
recreate it, and a freshly created database has different page layout from a
restored one, which would confound deletion-recovery measurements.

Resumability
------------
Every completed run is recorded. Re-running `collect.py run` skips what is
already done, so an interrupted overnight collection can be resumed without
duplicating work or corrupting the corpus.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional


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
SNAPSHOT = ROOT / "captures" / "baseline" / "clean_state"
LEDGER = ROOT / "provenance" / "collection_ledger.json"
CAPTURES = ROOT / "captures"
GROUNDTRUTH = ROOT / "groundtruth"

# Directories under HERMES_HOME that are application code, never reset.
NEVER_TOUCH = {"hermes-agent", "bin", "git", "node_modules", ".git"}

# Study state that gets reset between runs. Everything else in the home
# directory (config.yaml, .env, auth.json, SOUL.md) is preserved as-is.
RESET_PATHS = [
    "state.db", "state.db-wal", "state.db-shm", "state.db-journal",
    "kanban.db", "kanban.db-wal", "kanban.db-shm", "kanban.db-journal",
    "memories", "sessions", "logs", "cron", "skills",
    "state-snapshots", "backups",
    # `pastes` holds verbatim user input written out as separate text files
    # when a multi-line paste is entered interactively. It was missing from
    # this list, so a paste directory created in one session would survive
    # every subsequent reset and contaminate later runs. Found during the
    # scripted-versus-interactive validity check.
    "pastes",
    # Written by the skills curator. Present in interactive captures and
    # absent from scripted ones, so it varies independently of the activity
    # under test.
    "shared", "pairing", "sandboxes",
]

# ─────────────────────────────────────────────────────────────────────
# Collection plans
# ─────────────────────────────────────────────────────────────────────
# Each entry is (scenario, repetitions). Order matters: the idle baseline
# runs first because every later diff is measured against that noise floor.

PLANS: Dict[str, List] = {
    "pilot": [
        ("baseline_idle", 1),
        ("plain_conversation", 2),
        ("deletion_recovery", 2),
        ("tool_invocation", 1),
    ],
    "coverage": [
        ("tool_coverage", 3),
        ("memory_lifecycle", 3),
        ("complex_task_skill", 3),
        ("long_session_compaction", 3),
        ("delegation", 3),
    ],
    "controls": [
        ("natural_conversation", 5),
        ("aged_database_deletion", 5),
        ("delayed_seizure", 3),
        ("deletion_route_prune", 3),
    ],
    "main": [
        ("baseline_idle", 1),
        ("plain_conversation", 5),
        ("deletion_recovery", 10),
        ("memory_formation", 5),
        ("tool_invocation", 5),
        ("nondeterminism", 10),
        ("tool_coverage", 3),
        ("memory_lifecycle", 3),
        ("complex_task_skill", 3),
        ("long_session_compaction", 3),
        ("delegation", 3),
        ("natural_conversation", 5),
        ("aged_database_deletion", 5),
        ("delayed_seizure", 3),
        ("deletion_route_prune", 3),
    ],
    "deletion_deep": [
        ("deletion_recovery", 25),
    ],
    "nondeterminism_deep": [
        ("nondeterminism", 30),
    ],
}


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


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def free_space(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def load_ledger() -> Dict:
    if LEDGER.exists():
        try:
            return json.loads(LEDGER.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"created_utc": utc_now(), "runs": []}


def save_ledger(led: Dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(led, indent=2), encoding="utf-8")


AGENT_LOCK = Path("logs") / ".__agent.lock"


def agent_lock_present(home: Path) -> bool:
    """Hermes writes logs/.__agent.lock while an agent is alive.

    This is far more reliable than process-name matching: the harness runs
    hermes as a child process, so a name-based check cannot distinguish our
    own turn from a stray interactive session left open in another terminal.
    """
    return (home / AGENT_LOCK).exists()


def locked_state_files(home: Path) -> List[str]:
    """Which state files another process currently holds open.

    Windows refuses to rename a file that is open without FILE_SHARE_DELETE.
    Renaming to the same name is a no-op that still exercises the check, so
    this detects locks without modifying anything.
    """
    locked = []
    for name in ("state.db", "state.db-wal", "state.db-shm", "kanban.db"):
        p = home / name
        if not p.exists():
            continue
        try:
            os.rename(p, p)
        except OSError:
            locked.append(name)
    return locked


def clear_stale_agent_lock(home: Path) -> Optional[str]:
    """Remove an agent lock that no live process is holding.

    A crashed run leaves the lock behind. Treating that as a running agent
    blocks the reset that would have cleaned it up, so collection deadlocks
    on its own wreckage.

    The reliable signal is whether any state file is actually held open: a
    live agent has state.db open, a stale lock does not. If nothing is
    locked, the lock is stale and is cleared, with the fact recorded.
    """
    lock = home / AGENT_LOCK
    if not lock.exists():
        return None
    if locked_state_files(home):
        return None
    age = time.time() - lock.stat().st_mtime
    try:
        lock.unlink()
    except OSError:
        return None
    return f"{AGENT_LOCK} (stale, {age:.0f}s old)"


def blocking_processes(home: Path) -> Dict:
    """Everything that would make a reset unreliable."""
    return {
        "agent_lock": agent_lock_present(home),
        "locked_files": locked_state_files(home),
    }


def report_blockers(home: Path) -> bool:
    """Print why collection cannot proceed. Returns True if blocked."""
    stale = clear_stale_agent_lock(home)
    if stale:
        print(f"  cleared {stale}")
    b = blocking_processes(home)
    if not b["agent_lock"] and not b["locked_files"]:
        return False

    print("\n  BLOCKED: a Hermes process is still running.")
    if b["agent_lock"]:
        print(f"    agent lock present: {home / AGENT_LOCK}")
    if b["locked_files"]:
        print(f"    files held open   : {', '.join(b['locked_files'])}")
    print("\n  Reset cannot restore a clean state while files are locked, and")
    print("  captures taken now would mix a background agent's writes into")
    print("  every diff. Close it first:")
    print()
    print("    Get-Process python* | Where-Object { $_.Path -like '*hermes*' } |")
    print("        Select-Object Id, Path")
    print()
    print("    Get-Process python* | Where-Object { $_.Path -like '*hermes*' } |")
    print("        Stop-Process -Force")
    print()
    print("  Then confirm the lock is gone:")
    print(f"    Test-Path \"{home / AGENT_LOCK}\"")
    return True


def hermes_running(home: Optional[Path] = None) -> bool:
    if home is None:
        home = hermes_home()
    b = blocking_processes(home)
    return b["agent_lock"] or bool(b["locked_files"])


# ─────────────────────────────────────────────────────────────────────
# Snapshot and reset
# ─────────────────────────────────────────────────────────────────────

def make_snapshot(home: Path, force: bool = False) -> int:
    """Capture the clean state that every run will be reset to."""
    if report_blockers(home):
        print("\n  Snapshot aborted. A snapshot taken now would bake a running")
        print("  agent's state into the reset point used by every run.")
        return 2
    if SNAPSHOT.exists() and not force:
        print(f"Snapshot already exists: {SNAPSHOT}")
        print(f"  {human(dir_size(SNAPSHOT))}")
        print("Use --force to overwrite. Overwriting after sessions exist means")
        print("the 'clean' state is no longer clean, so be sure.")
        return 1

    if SNAPSHOT.exists():
        shutil.rmtree(SNAPSHOT)
    SNAPSHOT.mkdir(parents=True, exist_ok=True)

    copied, total = [], 0
    for entry in sorted(home.iterdir()):
        if entry.name in NEVER_TOUCH:
            continue
        dest = SNAPSHOT / entry.name
        if entry.is_dir():
            shutil.copytree(entry, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(entry, dest)
        size = dir_size(dest) if dest.is_dir() else dest.stat().st_size
        total += size
        copied.append({"name": entry.name, "is_dir": entry.is_dir(),
                       "bytes": size})

    manifest = {
        "created_utc": utc_now(),
        "hermes_home": str(home),
        "total_bytes": total,
        "entries": copied,
        "state_db_present": (home / "state.db").exists(),
        "note": ("If state_db_present is true, sessions already existed when "
                 "this snapshot was taken. The snapshot is a valid reset point "
                 "but is not a pristine install."),
    }
    (SNAPSHOT / "_snapshot_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"Snapshot written: {SNAPSHOT}")
    print(f"  entries: {len(copied)}   size: {human(total)}")
    for c in copied:
        print(f"    {'dir ' if c['is_dir'] else 'file'} {c['name']:<24} {human(c['bytes'])}")
    if manifest["state_db_present"]:
        print("\n  WARNING: state.db exists, so this is not a pristine install.")
        print("  Every run will reset to THIS state, which is fine and")
        print("  reproducible, but record it as the study's starting condition.")
    return 0


def reset_state(home: Path, verbose: bool = True) -> Dict:
    """Restore study state from the snapshot."""
    if not SNAPSHOT.exists():
        raise RuntimeError(f"No snapshot at {SNAPSHOT}. Run: collect.py snapshot")
    # Clear stale locks BEFORE deciding whether anything is blocking.
    # A lock left by a crashed or shut-down run is not a running agent, and
    # treating it as one deadlocks collection on its own wreckage. The
    # reliable signal is whether state files are actually held open.
    stale = clear_stale_agent_lock(home)
    if stale and verbose:
        print(f"    cleared {stale}")

    b = blocking_processes(home)
    if b["agent_lock"] or b["locked_files"]:
        raise RuntimeError(
            "Hermes is running: "
            + ("agent lock present. " if b["agent_lock"] else "")
            + (f"files locked: {', '.join(b['locked_files'])}. " if b["locked_files"] else "")
            + "Close it before resetting."
        )

    removed, restored, locks = [], [], []

    # Lock files left by a crashed run block the next reset. A lock whose
    # owning process is gone is stale by definition, so clear it and record
    # that it was cleared rather than failing.
    # Recursive: Hermes puts its agent lock at logs/.__agent.lock, not in
    # the home root, so a root-only glob misses it.
    candidates = [p for p in home.rglob("*")
                  if p.is_file() and p.name.endswith(".lock")
                  and (not p.relative_to(home).parts
                       or p.relative_to(home).parts[0] not in NEVER_TOUCH)]
    for lock in candidates:
        if lock.name == "auth.lock":
            continue
        try:
            lock.unlink()
            locks.append(lock.name)
        except OSError:
            pass
    if locks:
        if verbose:
            print(f"    cleared stale lock(s): {', '.join(locks)}")

    for name in RESET_PATHS:
        target = home / name
        if not target.exists():
            continue
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            removed.append(name)
        except OSError as exc:
            if verbose:
                print(f"    could not remove {name}: {exc}")

    for entry in sorted(SNAPSHOT.iterdir()):
        if entry.name == "_snapshot_manifest.json":
            continue
        if entry.name in NEVER_TOUCH:
            continue
        dest = home / entry.name
        try:
            if entry.is_dir():
                shutil.copytree(entry, dest, dirs_exist_ok=True)
            else:
                if not dest.exists():
                    shutil.copy2(entry, dest)
            restored.append(entry.name)
        except OSError as exc:
            if verbose:
                print(f"    could not restore {entry.name}: {exc}")

    result = {"utc": utc_now(), "removed": removed,
              "restored": restored, "locks_cleared": locks}
    if verbose:
        print(f"    reset: removed {len(removed)}, restored {len(restored)}")
    return result


# ─────────────────────────────────────────────────────────────────────
# Execution
# ─────────────────────────────────────────────────────────────────────

def run_id_exists(scenario: str, rep: int, led: Dict) -> bool:
    return any(r["scenario"] == scenario and r["repetition"] == rep
               and r["status"] == "ok" for r in led["runs"])


# Pause between runs. Each run is a separate "user session" and back-to-back
# execution produces a write history no real machine would have. Also gives
# the provider's rate limiter room, which matters over a long unattended run.
RUN_GAP_MIN = 20.0
RUN_GAP_MAX = 90.0


def execute_plan(plan_name: str, home: Path, no_reset: bool,
                 timeout: int, stop_free_gb: float,
                 run_gap: bool = True) -> int:
    if plan_name not in PLANS:
        print(f"Unknown plan: {plan_name}. Available: {', '.join(PLANS)}")
        return 2
    if not SNAPSHOT.exists() and not no_reset:
        print(f"No snapshot at {SNAPSHOT}")
        print("Run this first:  collect.py snapshot")
        return 2

    if report_blockers(home):
        return 2

    plan = PLANS[plan_name]
    led = load_ledger()
    total_runs = sum(reps for _, reps in plan)
    done_before = sum(1 for s, reps in plan for r in range(1, reps + 1)
                      if run_id_exists(s, r, led))

    print(f"Plan: {plan_name}")
    print(f"  runs total    : {total_runs}")
    print(f"  already done  : {done_before}")
    print(f"  remaining     : {total_runs - done_before}")
    print(f"  reset between : {'no' if no_reset else 'yes'}")
    print(f"  free space    : {human(free_space(ROOT))}")
    print()

    completed, failed = 0, 0
    started_all = time.time()

    for scenario, reps in plan:
        for rep in range(1, reps + 1):
            if run_id_exists(scenario, rep, led):
                print(f"[skip] {scenario} rep {rep} already done")
                continue

            free = free_space(ROOT)
            if free < stop_free_gb * 1024 ** 3:
                print(f"\nSTOPPING: free space {human(free)} below "
                      f"{stop_free_gb} GB floor.")
                print("Move the archive to an external drive and resume.")
                save_ledger(led)
                return 1

            print(f"\n[{completed + failed + 1}] {scenario} rep {rep}")

            if not no_reset:
                try:
                    reset_state(home)
                except RuntimeError as exc:
                    print(f"    reset failed: {exc}")
                    print("\n  Stopping. Every subsequent run would inherit a")
                    print("  contaminated state, so continuing would waste the")
                    print("  whole collection rather than just this run.")
                    save_ledger(led)
                    return 2

            t0 = time.time()
            # Stream the harness output live rather than capturing it silently.
            # A 30-minute idle baseline behind capture_output looks identical
            # to a hang, and the main plan runs for hours.
            proc_p = subprocess.Popen(
                [sys.executable, "-u", "harness.py", "--scenario", scenario,
                 "--repeat", "1", "--timeout", str(timeout),
                 "--skip-preflight"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
            )
            captured = []
            try:
                for line in proc_p.stdout:
                    line = line.rstrip("\n")
                    captured.append(line)
                    print(f"    | {line}", flush=True)
            finally:
                proc_p.wait()

            class _R:
                pass
            proc = _R()
            proc.returncode = proc_p.returncode
            proc.stdout = "\n".join(captured)
            proc.stderr = ""

            elapsed = round(time.time() - t0, 1)

            out = proc.stdout
            # A clean exit is not success. A run whose canaries did not
            # verify captured nothing usable, and marking it "ok" means
            # resume skips it forever. This exact failure wasted a full
            # collection when the model provider ran out of quota.
            ok = proc.returncode == 0 and "canaries" in out
            canary_ok = True
            for line in out.splitlines():
                if "canaries" in line and "/" in line:
                    frac = line.split(":")[-1].strip().split()[0]
                    if "/" in frac:
                        got, want = frac.split("/")[0], frac.split("/")[1]
                        try:
                            if int(want) > 0 and int(got) == 0:
                                canary_ok = False
                        except ValueError:
                            pass
            if not canary_ok:
                ok = False
            verified = None
            for line in out.splitlines():
                if "canaries" in line and "/" in line:
                    verified = line.strip()
                if line.strip().startswith("ground truth"):
                    gt_path = line.split(":", 1)[1].strip()
                    break
            else:
                gt_path = None

            status = "ok" if ok else "failed"
            if not ok:
                failed += 1
                reason = ("no canaries verified: the agent wrote nothing. "
                          "Check the model provider." if not canary_ok
                          else f"exit {proc.returncode}")
                print(f"    FAILED after {elapsed}s ({reason})")
                print("    Continuing. Failed runs are retried on the next "
                      "`collect.py run`.")
                tail = (proc.stdout + proc.stderr).strip().splitlines()[-6:]
                for l in tail:
                    print(f"      {safe(l, 200)}")
            else:
                completed += 1
                print(f"    done in {elapsed}s   {safe(verified or '')}")

            led["runs"].append({
                "scenario": scenario, "repetition": rep, "status": status,
                "canaries_verified": canary_ok,
                "started_utc": datetime.fromtimestamp(t0, timezone.utc).isoformat(),
                "elapsed_seconds": elapsed,
                "returncode": proc.returncode,
                "ground_truth": gt_path,
                "verification_line": verified,
                "stdout_tail": (proc.stdout or "")[-2000:],
                "stderr_tail": (proc.stderr or "")[-2000:],
            })
            save_ledger(led)

    total_elapsed = round(time.time() - started_all)
    print(f"\n{'=' * 58}")
    print(f"Plan '{plan_name}' finished in {total_elapsed // 60}m {total_elapsed % 60}s")
    print(f"  completed : {completed}")
    print(f"  failed    : {failed}")
    print(f"  corpus    : {human(dir_size(CAPTURES))}")
    print(f"  free      : {human(free_space(ROOT))}")
    if failed:
        print("\n  Failed runs stay in the ledger with their output. Re-running")
        print("  `collect.py run` will retry them.")
    return 0 if failed == 0 else 1


def show_status() -> int:
    led = load_ledger()
    runs = led["runs"]
    ok = [r for r in runs if r["status"] == "ok"]
    bad = [r for r in runs if r["status"] != "ok"]

    print(f"Runs recorded : {len(runs)}")
    print(f"  ok          : {len(ok)}")
    print(f"  failed      : {len(bad)}")
    print(f"Corpus size   : {human(dir_size(CAPTURES))}")
    print(f"Ground truth  : {len(list(GROUNDTRUTH.glob('*.json'))) if GROUNDTRUTH.exists() else 0} files")
    print(f"Free space    : {human(free_space(ROOT))}")
    print(f"Snapshot      : {'present' if SNAPSHOT.exists() else 'MISSING'}"
          + (f" ({human(dir_size(SNAPSHOT))})" if SNAPSHOT.exists() else ""))

    if ok:
        by_scenario: Dict[str, int] = {}
        times: Dict[str, List[float]] = {}
        for r in ok:
            by_scenario[r["scenario"]] = by_scenario.get(r["scenario"], 0) + 1
            times.setdefault(r["scenario"], []).append(r["elapsed_seconds"])
        print("\nCompleted by scenario:")
        for s in sorted(by_scenario):
            avg = sum(times[s]) / len(times[s])
            print(f"  {s:<24} {by_scenario[s]:>3}  avg {avg:.0f}s")

    if bad:
        print("\nFailed:")
        for r in bad[-10:]:
            print(f"  {r['scenario']} rep {r['repetition']} "
                  f"(exit {r['returncode']})")

    print("\nPlans available:")
    for name, plan in PLANS.items():
        n = sum(reps for _, reps in plan)
        remaining = sum(1 for s, reps in plan for i in range(1, reps + 1)
                        if not run_id_exists(s, i, led))
        print(f"  {name:<22} {n:>3} runs, {remaining:>3} remaining")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Study collection runner")
    sub = ap.add_subparsers(dest="cmd")

    p_snap = sub.add_parser("snapshot", help="Capture the clean reset state")
    p_snap.add_argument("--force", action="store_true")

    sub.add_parser("status", help="Show progress")
    sub.add_parser("reset", help="Restore clean state now")

    p_run = sub.add_parser("run", help="Execute a collection plan")
    p_run.add_argument("--plan", default="main", choices=list(PLANS))
    p_run.add_argument("--no-reset", action="store_true",
                       help="Do not reset between runs (contaminates the corpus)")
    p_run.add_argument("--timeout", type=int, default=300,
                       help="Per-turn timeout in seconds")
    p_run.add_argument("--stop-free-gb", type=float, default=5.0,
                       help="Halt if free space drops below this")
    p_run.add_argument("--no-gap", action="store_true",
                       help="No pause between runs (faster, less realistic)")

    args = ap.parse_args()
    home = hermes_home()

    if not home.exists():
        print(f"Hermes home not found: {home}")
        return 2

    if args.cmd == "snapshot":
        return make_snapshot(home, args.force)
    if args.cmd == "status":
        return show_status()
    if args.cmd == "reset":
        if report_blockers(home):
            return 1
        try:
            reset_state(home)
        except RuntimeError as exc:
            print(exc)
            return 2
        print("Clean state restored.")
        return 0
    if args.cmd == "run":
        return execute_plan(args.plan, home, args.no_reset,
                            args.timeout, args.stop_free_gb,
                            run_gap=not args.no_gap)

    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

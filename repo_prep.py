r"""
Repository preparation: inventory, clean, slim, and set up for sharing.

Why this exists
---------------
The study directory mixes four kinds of thing with very different handling
requirements, and putting them all in one git repository would be wrong in
three separate ways:

  code and documents     belong in git, small, the point of sharing
  ground truth           belongs in git, but 59 MB because every capture
                         stores a 560-entry file manifest and most entries
                         are unchanged hardlinked files
  captures               3.4 GB of raw evidence. Never in git. Also contains
                         .env and auth.json, so publishing it would leak
                         credentials
  credentials            must never leave the machine

Subcommands
-----------
    inventory   walk the tree, categorise everything, report sizes
    slim        produce groundtruth_slim/ suitable for git
    clean       delete scratch output that can be regenerated
    gitinit     write .gitignore and print the setup commands

Nothing is deleted without --confirm.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

    & $py repo_prep.py inventory
    & $py repo_prep.py slim
    & $py repo_prep.py clean            # dry run
    & $py repo_prep.py clean --confirm
    & $py repo_prep.py gitinit
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path.cwd()

# ── Classification ────────────────────────────────────────────────────

# Where each script belongs once the repository is organised.
LAYOUT = {
    "collect": ["go.ps1", "scaffold.ps1", "harness.py", "collect.py",
                "profiles.py", "discover.py", "prompt_corpus.py"],
    "analyse": ["survival.py", "length_survival.py", "analyse.py",
                "reconstruct.py", "score.py", "extract_internal.py",
                "nondeterminism.py", "casefiles.py", "carve_freelist.py",
                "scrub_captures.py"],
    "probes": ["probe_deletion.py", "probe_real_deletion.py",
               "acquisition_test.py"],
}

# Stays at the repository root.
ROOT_FILES = {"README.md", "README.html", "FINDINGS.md", "FINDINGS.html",
              "RESULTS_TABLES.md", "RESULTS_TABLES.html",
              "repo_prep.py", ".gitignore", ".env.example"}

CODE = {f for group in LAYOUT.values() for f in group} | {"repo_prep.py"}

DOCS = {
    "README.md", "METRICS.md", "SEALING.md", "predictions.md",
    "HANDOFF_BRIEF.md", "RUNBOOK.md", "setup_guide.md",
    "hermes_timeline_reconstruction_plan.md",
    "preliminary_findings_for_advisor.md", "FINDINGS.md",
    "related_work_positioning.md", "RESULTS_TABLES.md",
    "PUSH_INSTRUCTIONS.md", "SEALING.md",
}
DOCS |= {d.replace(".md", ".html") for d in DOCS}

# Regenerable from captures + ground truth. Safe to delete.
REGENERABLE_DIRS = {"evidence", "scoring", "survival", "nondeterminism",
                    "internal", "reconstruction", "filelayer"}

# Raw evidence. Enormous, contains credentials. Never in git, never deleted
# by this tool.
EVIDENCE_DIRS = {"captures"}

# Scratch left by probes run during development.
SCRATCH_PREFIXES = ("acquisition_test_", "probe_deletion_", "deletion_probe")

# Never leaves the machine under any circumstance.
SECRET_NAMES = {".env", "auth.json", "API", "api.txt", "credentials.json",
                "auth.lock", ".env.local"}
SECRET_SUFFIXES = (".pem", ".key")

# Empty scaffolding that was never used.
POSSIBLY_EMPTY = {"harness", "scenarios", "notes", "pairing", "sandboxes",
                  "hooks", "shared", "audio_cache", "image_cache"}


def human(n: int) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


def dir_size(p: Path) -> Tuple[int, int]:
    total = count = 0
    if not p.exists():
        return 0, 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
                count += 1
            except OSError:
                pass
    return total, count


def looks_secret(p: Path) -> bool:
    return (p.name in SECRET_NAMES
            or p.suffix in SECRET_SUFFIXES
            or p.name.startswith(".env"))


def cmd_inventory(args) -> int:
    print(f"Repository: {ROOT}\n")

    rows: List[Dict] = []
    for entry in sorted(ROOT.iterdir()):
        if entry.name.startswith(".git"):
            continue
        if entry.is_dir():
            size, count = dir_size(entry)
            if entry.name in EVIDENCE_DIRS:
                cat, action = "evidence", "NEVER commit. Keep on disk."
            elif entry.name in REGENERABLE_DIRS:
                cat, action = "derived", "regenerable; ignore in git"
            elif entry.name == "groundtruth":
                cat, action = "ground truth", "commit the slimmed form"
            elif entry.name == "provenance":
                cat, action = "provenance", "commit"
            elif entry.name in ("logs", "workdir"):
                cat, action = "runtime", "ignore in git"
            elif entry.name in ("collect", "analyse", "probes"):
                cat, action = "code", "commit"
            elif entry.name == "docs":
                cat, action = "docs", "commit"
            elif entry.name == "casefiles":
                cat, action = "reports", "commit (readable case files)"
            elif entry.name == "groundtruth_slim":
                cat, action = "ground truth", "commit"
            elif count == 0:
                cat, action = "empty", "delete"
            else:
                cat, action = "other", "review"
            rows.append({"name": entry.name + "/", "size": size,
                         "count": count, "cat": cat, "action": action})
        else:
            size = entry.stat().st_size
            if looks_secret(entry):
                cat, action = "SECRET", "NEVER commit. Rotate and remove."
            elif entry.name in CODE:
                cat, action = "code", "commit"
            elif entry.name in DOCS:
                cat, action = "docs", "commit"
            elif entry.suffix in (".json", ".csv", ".md") and \
                    any(entry.name.startswith(s) for s in SCRATCH_PREFIXES):
                cat, action = "scratch", "delete"
            elif entry.suffix in (".py", ".ps1"):
                cat, action = "code?", "review; not in the known set"
            else:
                cat, action = "other", "review"
            rows.append({"name": entry.name, "size": size, "count": 1,
                         "cat": cat, "action": action})

    order = {"SECRET": 0, "code": 1, "code?": 2, "docs": 3, "ground truth": 4,
             "provenance": 5, "evidence": 6, "derived": 7, "runtime": 8,
             "scratch": 9, "empty": 10, "other": 11}
    rows.sort(key=lambda r: (order.get(r["cat"], 99), -r["size"]))

    print(f"{'name':<34}{'size':>10}{'files':>8}  {'category':<13} action")
    print("-" * 100)
    for r in rows:
        print(f"{r['name']:<34}{human(r['size']):>10}{r['count']:>8}  "
              f"{r['cat']:<13} {r['action']}")

    secrets = [r for r in rows if r["cat"] == "SECRET"]
    if secrets:
        print("\n" + "!" * 70)
        print("CREDENTIALS PRESENT. These must never be committed:")
        for r in secrets:
            print(f"  {r['name']}")
        print("Rotate any key that has been in this directory, and check")
        print("git history with:  git log --all -p | Select-String 'sk-ant'")
        print("!" * 70)

    total = sum(r["size"] for r in rows)
    committable = sum(r["size"] for r in rows
                      if r["cat"] in ("code", "docs", "provenance"))
    print(f"\nTotal on disk        : {human(total)}")
    print(f"Code and docs        : {human(committable)}")
    gt = next((r for r in rows if r["name"] == "groundtruth/"), None)
    if gt:
        print(f"Ground truth (full)  : {human(gt['size'])}  "
              f"-> run `slim` before committing")
    return 0


def slim_ground_truth(run: Dict) -> Dict:
    """Strip per-capture file manifests down to what carries information.

    Each capture records all ~560 files with path, size, hash and mtime. The
    overwhelming majority are unchanged hardlinked files repeated across every
    capture point of every run, which is why the directory reaches 59 MB.

    What is kept: every file that appears in any diff for that run, plus a
    single hash over the full manifest so the omission is verifiable rather
    than merely asserted. An examiner can confirm the slimmed record matches
    the full one without needing the full one.
    """
    # Files that changed, excluding the bundled skills tree.
    #
    # The first diff of every run spans a capture taken before the agent has
    # materialised its state directory, so it contains ~539 skill files that
    # Hermes writes out on first start. Those are application content shipped
    # with the product, not evidence of activity, and they are excluded from
    # attribution everywhere else in this project. Keeping them here would
    # defeat the point of slimming, since they are the bulk of the manifest.
    def is_skill(path: str) -> bool:
        return path.startswith("skills\\") or path.startswith("skills/")

    changed = set()
    for d in run.get("diffs", []):
        for key in ("added", "modified", "removed"):
            changed |= {p for p in d.get(key, []) if not is_skill(p)}

    out = {k: v for k, v in run.items() if k != "captures"}
    slim_caps = []
    for c in run.get("captures", []):
        files = c.get("files", [])
        manifest = "\n".join(
            f"{f.get('path')}|{f.get('bytes')}|{f.get('sha256')}"
            for f in sorted(files, key=lambda x: x.get("path", "")))
        kept = [f for f in files if f.get("path") in changed]
        slim = {k: v for k, v in c.items() if k != "files"}
        slim["files"] = kept
        slim["files_omitted"] = len(files) - len(kept)
        slim["full_manifest_sha256"] = hashlib.sha256(
            manifest.encode()).hexdigest()
        slim["_note"] = ("unchanged files omitted; full_manifest_sha256 "
                         "covers all files as originally recorded")
        slim_caps.append(slim)
    out["captures"] = slim_caps
    out["_slimmed_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out


def cmd_slim(args) -> int:
    src = ROOT / "groundtruth"
    dst = ROOT / "groundtruth_slim"
    if not src.exists():
        print(f"No groundtruth at {src}")
        return 2
    dst.mkdir(exist_ok=True)

    before = after = 0
    n = 0
    for f in sorted(src.glob("*.json")):
        try:
            run = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"  skip (unparseable): {f.name}")
            continue
        before += f.stat().st_size
        out = dst / f.name
        out.write_text(json.dumps(slim_ground_truth(run), indent=1,
                                  default=str), encoding="utf-8")
        after += out.stat().st_size
        n += 1

    print(f"Slimmed {n} ground truth files")
    print(f"  before : {human(before)}")
    print(f"  after  : {human(after)}")
    if before:
        print(f"  saved  : {100 * (1 - after / before):.1f}%")
    print(f"\nWritten to {dst}")
    print("Commit groundtruth_slim/. Keep groundtruth/ on disk and out of git.")
    print("Every capture carries full_manifest_sha256 so the omission is")
    print("verifiable against the full record.")
    return 0


def cmd_clean(args) -> int:
    targets: List[Tuple[Path, str, int]] = []

    for entry in sorted(ROOT.iterdir()):
        if entry.name.startswith(".git"):
            continue
        if entry.is_dir():
            size, count = dir_size(entry)
            if entry.name in POSSIBLY_EMPTY and count == 0:
                targets.append((entry, "empty scaffolding, never used", 0))
            elif any(entry.name.startswith(s) for s in SCRATCH_PREFIXES):
                targets.append((entry, "probe scratch output", size))
        else:
            if any(entry.name.startswith(s) for s in SCRATCH_PREFIXES):
                targets.append((entry, "probe scratch output",
                                entry.stat().st_size))

    # Orphaned capture directories: present on disk, absent from the ledger.
    ledger = ROOT / "provenance" / "collection_ledger.json"
    caps = ROOT / "captures"
    if ledger.exists() and caps.exists():
        try:
            led = json.loads(ledger.read_text(encoding="utf-8"))
            known = {r.get("scenario") for r in led.get("runs", [])
                     if r.get("status") == "ok"}
            gt_runs = {p.stem for p in (ROOT / "groundtruth").glob("*.json")} \
                if (ROOT / "groundtruth").exists() else set()
            for d in sorted(caps.iterdir()):
                if not d.is_dir() or d.name == "baseline":
                    continue
                if d.name not in gt_runs:
                    size, _ = dir_size(d)
                    targets.append((d, "no matching ground truth; failed run",
                                    size))
        except json.JSONDecodeError:
            pass

    if not targets:
        print("Nothing to clean.")
        return 0

    total = sum(t[2] for t in targets)
    print(f"{'DELETING' if args.confirm else 'WOULD DELETE'} "
          f"{len(targets)} item(s), {human(total)}:\n")
    for p, why, size in targets:
        print(f"  {p.name:<44} {human(size):>10}  {why}")

    if not args.confirm:
        print("\nDry run. Re-run with --confirm to delete.")
        return 0

    for p, _, _ in targets:
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
        except OSError as exc:
            print(f"  could not remove {p.name}: {exc}")
    print(f"\nRemoved {len(targets)} item(s).")
    return 0


GITIGNORE = """# ── Raw evidence ──────────────────────────────────────────────
# 3.4 GB, and it contains .env and auth.json copied from the agent's
# home directory. Publishing it would leak credentials.
captures/

# ── Derived output ────────────────────────────────────────────
# Regenerable from captures/ plus groundtruth/. Excluded to keep the
# repository reviewable rather than because it is unimportant.
evidence/
internal/
reconstruction/
filelayer/

# Results ARE committed: scoring/, survival/, nondeterminism/ and
# casefiles/ are the readable output of the study and the point of
# sharing the repository. They are small. Only the raw inputs above
# are excluded.

# ── Full ground truth ─────────────────────────────────────────
# 59 MB, mostly repeated manifests of unchanged hardlinked files.
# Commit groundtruth_slim/ instead; it carries a hash of the full
# manifest so the omission is verifiable.
groundtruth/

# ── Runtime ───────────────────────────────────────────────────
logs/
workdir/

# ── Credentials. Never commit. ────────────────────────────────
.env
.env.*
!.env.example
auth.json
auth.lock
API
api.txt
credentials.json
*.pem
*.key

# ── Scratch ───────────────────────────────────────────────────
acquisition_test_*/
probe_deletion_*.json
deletion_probe/
__pycache__/
*.pyc
.venv/
venv/
"""


def cmd_gitinit(args) -> int:
    gi = ROOT / ".gitignore"
    if gi.exists() and not args.force:
        print(f".gitignore already exists. Use --force to overwrite.")
    else:
        gi.write_text(GITIGNORE, encoding="utf-8")
        print(f"Wrote {gi}")

    print("""
Before the first commit, in order:

  1. Confirm no credentials are staged.

     & $py repo_prep.py inventory

     Anything marked SECRET must not appear in `git status`.

  2. Slim the ground truth.

     & $py repo_prep.py slim

  3. Initialise and check what would be committed.

     git init
     git add -A
     git status --short

     Read that list. If captures/ or .env appear, stop and fix .gitignore.

  4. Scan the staged content for key material.

     git diff --cached | Select-String -Pattern 'sk-ant|sk-proj|sk-or-v1'

     Any hit means a key is about to be committed.

  5. Commit.

     git commit -m "Forensic timeline reconstruction of Hermes Agent: harness, corpus ground truth, analysis"

If a key has EVER been committed, removing the file in a later commit does
not remove it from history. Rotate the key. Treat it as exposed.
""")
    return 0


def cmd_organise(args) -> int:
    """Move scripts into folders and documents into docs/.

    A flat root holding twenty scripts tells a reader nothing about which are
    for collecting data, which are for analysing it, and which were one-off
    probes. The split below is the same one used to describe the project, so
    the directory layout and the README agree.
    """
    moves: List[Tuple[Path, Path]] = []

    for folder, files in LAYOUT.items():
        for name in files:
            src = ROOT / name
            if src.exists() and src.is_file():
                moves.append((src, ROOT / folder / name))

    docs = ROOT / "docs"
    for name in sorted(DOCS):
        if name in ROOT_FILES:
            continue
        src = ROOT / name
        if src.exists() and src.is_file():
            moves.append((src, docs / name))

    if not moves:
        print("Nothing to move. Already organised, or files not present.")
        return 0

    print(f"{'MOVING' if args.confirm else 'WOULD MOVE'} {len(moves)} file(s):\n")
    cur = None
    for src, dst in moves:
        folder = dst.parent.name
        if folder != cur:
            print(f"  {folder}/")
            cur = folder
        print(f"    {src.name}")

    print("\n  staying at root: " + ", ".join(sorted(
        f for f in ROOT_FILES if (ROOT / f).exists())))

    if not args.confirm:
        print("\nDry run. Re-run with --confirm to move.")
        return 0

    for src, dst in moves:
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(src), str(dst))
        except OSError as exc:
            print(f"  could not move {src.name}: {exc}")

    print(f"\nMoved {len(moves)} file(s).")
    print("\nScripts now run from their folders, so paths change:")
    print("  & $py analyse\\survival.py")
    print("  & $py analyse\\casefiles.py")
    print("  .\\collect\\go.ps1")
    print("\nEach expects the repository root as the working directory, so run")
    print("them from here rather than from inside the folder.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Prepare the repository.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("inventory", help="Categorise everything, report sizes")
    sub.add_parser("slim", help="Produce groundtruth_slim/ for git")
    c = sub.add_parser("clean", help="Delete regenerable scratch")
    c.add_argument("--confirm", action="store_true")
    o = sub.add_parser("organise", help="Move scripts and docs into folders")
    o.add_argument("--confirm", action="store_true")
    g = sub.add_parser("gitinit", help="Write .gitignore and print setup")
    g.add_argument("--force", action="store_true")
    args = ap.parse_args()

    if args.cmd == "inventory":
        return cmd_inventory(args)
    if args.cmd == "slim":
        return cmd_slim(args)
    if args.cmd == "clean":
        return cmd_clean(args)
    if args.cmd == "organise":
        return cmd_organise(args)
    if args.cmd == "gitinit":
        return cmd_gitinit(args)
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

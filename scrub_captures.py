r"""
Scrub credentials from the capture corpus before publication.

The problem
-----------
Every capture point copies the agent's entire home directory, and that
includes `.env`, `auth.json` and `auth.lock`. With 67 runs at up to 13
capture points each, the API key is duplicated several hundred times across
`captures/`. Publishing the corpus as-is would leak it once per copy.

What this does
--------------
Replaces the contents of credential files with a fixed redaction marker,
leaving the file present so the directory structure and file inventory stay
intact. Also scans every other captured file for key-shaped strings and
reports them, because a key can end up in a log or a config backup as well as
in the file that is supposed to hold it.

What this deliberately does not do
----------------------------------
It does not delete the files, because their presence is itself a forensic
fact: a real examiner seizing this machine would find them. Redacting the
contents while preserving the entry is the honest middle: the artifact is
documented, the secret is not published.

It does not touch `captures/` in place unless told to. The default is to work
on a copy, because the original corpus is the only irreplaceable thing in the
repository and a scrubbing bug should not be able to damage it.

Hashes will change
------------------
Redaction changes the bytes, so the SHA-256 recorded in the ground truth
manifests will no longer match the scrubbed copies for those files. That is
unavoidable and must be documented rather than hidden. The manifest is written
to `scrub_manifest.json`, listing every file altered and its original hash, so
the change is auditable and the unmodified corpus remains verifiable offline.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

    & $py scrub_captures.py --scan                    # report only, no writes
    & $py scrub_captures.py --out captures_public     # scrub into a copy
    & $py scrub_captures.py --in-place --confirm      # scrub the original
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path.cwd()
CAPTURES = ROOT / "captures"

# Files whose entire contents are credentials.
SECRET_FILES = {".env", "auth.json", "auth.lock", ".env.local"}

REDACTION = (
    "# REDACTED FOR PUBLICATION\n"
    "#\n"
    "# This file held credentials and was present at this capture point.\n"
    "# Its contents have been replaced; its existence and path are preserved\n"
    "# because they are forensically meaningful. See scrub_manifest.json for\n"
    "# the original SHA-256.\n"
)

# Key shapes worth catching anywhere, not only in the files above.
KEY_PATTERNS = [
    (re.compile(rb"sk-ant-api\d{2}-[A-Za-z0-9_\-]{20,}"), "anthropic"),
    (re.compile(rb"sk-proj-[A-Za-z0-9_\-]{20,}"), "openai_project"),
    (re.compile(rb"sk-or-v1-[A-Za-z0-9]{20,}"), "openrouter"),
    (re.compile(rb"gsk_[A-Za-z0-9]{30,}"), "groq"),
    (re.compile(rb"xai-[A-Za-z0-9]{30,}"), "xai"),
    (re.compile(rb"AIzaSy[A-Za-z0-9_\-]{30,}"), "google"),
    (re.compile(rb"ghp_[A-Za-z0-9]{30,}"), "github"),
    (re.compile(rb'"access_token"\s*:\s*"[^"]{20,}"'), "oauth_token"),
    (re.compile(rb'"refresh_token"\s*:\s*"[^"]{20,}"'), "oauth_refresh"),
]

# Reading every byte of a 3.4 GB corpus for pattern scanning is slow and
# pointless on binaries. Text-ish files only, plus a size ceiling.
SCAN_SUFFIXES = {".env", ".json", ".yaml", ".yml", ".log", ".txt", ".md",
                 ".ini", ".cfg", ".conf", ".bak", ""}
SCAN_MAX_BYTES = 8 * 1024 * 1024


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"


def is_secret_file(p: Path) -> bool:
    return p.name in SECRET_FILES or p.name.startswith(".env")


def scan_for_keys(p: Path) -> List[str]:
    if p.suffix.lower() not in SCAN_SUFFIXES:
        return []
    try:
        if p.stat().st_size > SCAN_MAX_BYTES:
            return []
        data = p.read_bytes()
    except OSError:
        return []
    hits = []
    for pat, label in KEY_PATTERNS:
        if pat.search(data):
            hits.append(label)
    return hits


def walk(root: Path) -> List[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


def main() -> int:
    ap = argparse.ArgumentParser(description="Scrub credentials from captures.")
    ap.add_argument("--source", type=Path, default=CAPTURES)
    ap.add_argument("--out", type=Path, default=None,
                    help="Write a scrubbed copy here (recommended)")
    ap.add_argument("--in-place", action="store_true",
                    help="Modify the source corpus directly")
    ap.add_argument("--confirm", action="store_true")
    ap.add_argument("--scan", action="store_true",
                    help="Report only; write nothing")
    args = ap.parse_args()

    src = args.source
    if not src.exists():
        print(f"Not found: {src}")
        return 2

    print(f"Scanning {src} ...")
    files = walk(src)
    print(f"  {len(files)} files\n")

    secret_files: List[Path] = []
    key_hits: List[Tuple[Path, List[str]]] = []
    for p in files:
        if is_secret_file(p):
            secret_files.append(p)
            continue
        hits = scan_for_keys(p)
        if hits:
            key_hits.append((p, hits))

    by_name: Dict[str, int] = {}
    for p in secret_files:
        by_name[p.name] = by_name.get(p.name, 0) + 1

    print("Credential files found:")
    for n, c in sorted(by_name.items(), key=lambda x: -x[1]):
        print(f"  {n:<16} {c:>5} copies")
    total_secret = len(secret_files)
    print(f"  {'total':<16} {total_secret:>5}\n")

    if key_hits:
        print(f"Key-shaped strings found in {len(key_hits)} other file(s):")
        agg: Dict[str, int] = {}
        for p, labels in key_hits:
            for l in labels:
                agg[l] = agg.get(l, 0) + 1
        for l, c in sorted(agg.items(), key=lambda x: -x[1]):
            print(f"  {l:<18} {c:>5} file(s)")
        print("\n  Examples:")
        for p, labels in key_hits[:6]:
            print(f"    {p.relative_to(src)}  ({', '.join(labels)})")
        print("\n  These are NOT redacted automatically. A key inside a log or "
              "a\n  config backup needs a decision: redact the line, or drop "
              "the file.")
        print()
    else:
        print("No key-shaped strings outside the known credential files.\n")

    if args.scan:
        print("Scan only. Nothing written.")
        print("\nRotate any key that has been in this corpus regardless of "
              "whether\nit is published. It has been copied hundreds of times "
              "across the\ncaptures and exists in every backup of them.")
        return 0

    if not args.out and not args.in_place:
        print("Give either --out <dir> to scrub a copy, or --in-place.")
        print("A copy is safer: the corpus is the only irreplaceable thing here.")
        return 1

    if args.in_place and not args.confirm:
        print("--in-place modifies the original corpus. Re-run with --confirm.")
        return 1

    if args.out:
        dest = args.out
        if dest.exists():
            print(f"{dest} already exists. Remove it or choose another path.")
            return 2
        print(f"Copying {src} -> {dest} ({human(sum(p.stat().st_size for p in files))})")
        print("  this takes a while for a corpus of this size")
        shutil.copytree(src, dest)
        target_root = dest
        targets = [dest / p.relative_to(src) for p in secret_files]
    else:
        target_root = src
        targets = secret_files

    manifest = {"tool": "scrub_captures", "version": "1.0",
                "scrubbed_utc": utc_now(),
                "source": str(src), "target": str(target_root),
                "redacted": []}

    for p in targets:
        if not p.exists():
            continue
        try:
            original = sha256(p)
            size = p.stat().st_size
            p.write_text(REDACTION, encoding="utf-8")
            manifest["redacted"].append({
                "path": str(p.relative_to(target_root)),
                "original_sha256": original,
                "original_bytes": size,
                "new_sha256": sha256(p),
            })
        except OSError as exc:
            print(f"  could not redact {p}: {exc}")

    mpath = target_root.parent / "scrub_manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"\nRedacted {len(manifest['redacted'])} file(s)")
    print(f"Manifest: {mpath}")
    print("""
Two things follow from this and both belong in the repository documentation.

1. Hashes recorded in groundtruth/ no longer match the scrubbed copies for
   these files. The manifest lists every original hash so the change is
   auditable, but the published corpus is no longer byte-identical to the
   one the ground truth describes. Say so plainly.

2. Rotate the key. It has been copied hundreds of times across the captures
   and exists in every backup of them. Redacting the published copy does not
   undo that.
""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

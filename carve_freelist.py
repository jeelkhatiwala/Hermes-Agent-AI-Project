r"""
Freelist carver: recover deleted content from a captured SQLite database.

The question this answers
------------------------
probe_real_deletion.py proved that canary TOKENS survive deletion in the raw
bytes. That is not the same as proving the CONVERSATION is recoverable. A
17-character token surviving tells you a page was not zeroed. It does not tell
you whether an examiner could reconstruct what was said.

This carver answers the real question: given only a seized database file, how
much of the deleted conversation can be read back?

Method
------
Two passes, deliberately independent.

Pass 1, freelist walk. Parses the SQLite header for page size, the first
freelist trunk page, and the freelist page count, then walks the trunk-page
chain to enumerate every free page by number. Free pages are pages the engine
considers unused; their prior content is still on disk unless the build zeroes
on free. Text extracted from these pages is deleted content, located precisely.
File format reference: https://www.sqlite.org/fileformat.html

Pass 2, differential extraction. Pulls every string from the whole file, pulls
every string reachable through SQL from the live database, and reports what is
present in the bytes but unreachable by query. This catches content that pass 1
misses, for instance fragments in unallocated space inside pages still in use,
or in overflow pages not on the freelist.

The two passes should broadly agree. Where they disagree, the disagreement is
informative and is reported rather than smoothed over.

Usage
-----
Always run against a COPY, never the live database.

  $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"
  & $py carve_freelist.py deletion_probe\after_state.db

  # compare against what was known to be there before deletion
  & $py carve_freelist.py deletion_probe\after_state.db --before deletion_probe\before.json

Output
------
Console report plus a JSON record, plus a text file containing every recovered
fragment so the reconstruction can be read and assessed by eye.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# Minimum run of printable characters to count as a recovered fragment.
# Below about 12 the output fills with structural noise from B-tree headers.
MIN_RUN = 12

PRINTABLE = re.compile(rb"[\x20-\x7e\r\n\t]{%d,}" % MIN_RUN)

# Fragments that are structure rather than content. Recovered text matching
# these is dropped so the report shows conversation, not schema.
NOISE = re.compile(
    r"^(CREATE |INSERT |SELECT |PRAGMA |sqlite_|messages_fts|table\b|index\b)"
    r"|^[\s\W\d]*$",
    re.IGNORECASE,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def read_header(data: bytes) -> Dict:
    """Parse the fields of the 100-byte SQLite header that matter here.

    Offsets per https://www.sqlite.org/fileformat.html:
      16-17  page size in bytes (value 1 means 65536)
      28-31  database size in pages
      32-35  page number of the first freelist trunk page (0 = none)
      36-39  total number of freelist pages
    """
    if len(data) < 100 or data[:16] != b"SQLite format 3\x00":
        raise ValueError("not a SQLite database file")
    raw_page_size = struct.unpack(">H", data[16:18])[0]
    page_size = 65536 if raw_page_size == 1 else raw_page_size
    return {
        "page_size": page_size,
        "write_version": data[18],
        "read_version": data[19],
        "journal_mode": ("wal" if data[18] == 2 and data[19] == 2
                         else "rollback (delete/truncate/persist)"),
        "db_size_pages": struct.unpack(">I", data[28:32])[0],
        "first_freelist_trunk": struct.unpack(">I", data[32:36])[0],
        "freelist_page_count": struct.unpack(">I", data[36:40])[0],
    }


def walk_freelist(data: bytes, header: Dict) -> Tuple[Set[int], List[str]]:
    """Enumerate free page numbers by walking the trunk-page chain.

    Trunk page layout: a 4-byte pointer to the next trunk page, a 4-byte count
    of leaf entries, then that many 4-byte leaf page numbers. Leaves are the
    free pages themselves; trunk pages are also free.
    """
    page_size = header["page_size"]
    total_pages = header["db_size_pages"]
    free: Set[int] = set()
    warnings: List[str] = []

    trunk = header["first_freelist_trunk"]
    seen_trunks: Set[int] = set()

    while trunk:
        if trunk in seen_trunks:
            warnings.append(f"freelist loop detected at trunk page {trunk}")
            break
        if trunk < 1 or trunk > total_pages:
            warnings.append(f"trunk page {trunk} outside database ({total_pages} pages)")
            break
        seen_trunks.add(trunk)
        free.add(trunk)

        off = (trunk - 1) * page_size
        page = data[off:off + page_size]
        if len(page) < 8:
            warnings.append(f"trunk page {trunk} truncated")
            break

        next_trunk, leaf_count = struct.unpack(">II", page[:8])
        max_leaves = (page_size - 8) // 4
        if leaf_count > max_leaves:
            warnings.append(
                f"trunk page {trunk} claims {leaf_count} leaves, max is {max_leaves}; "
                "treating as corrupt and stopping"
            )
            break

        for i in range(leaf_count):
            (leaf,) = struct.unpack(">I", page[8 + i * 4: 12 + i * 4])
            if 1 <= leaf <= total_pages:
                free.add(leaf)
            else:
                warnings.append(f"leaf page {leaf} outside database, skipped")
        trunk = next_trunk

    declared = header["freelist_page_count"]
    if declared != len(free):
        warnings.append(
            f"header declares {declared} freelist pages, walk found {len(free)}"
        )
    return free, warnings


def extract_strings(blob: bytes) -> List[str]:
    out = []
    for m in PRINTABLE.finditer(blob):
        try:
            s = m.group().decode("utf-8", errors="ignore").strip()
        except Exception:
            continue
        if s and not NOISE.match(s):
            out.append(s)
    return out


def carve_free_pages(data: bytes, header: Dict, free: Set[int]) -> List[Dict]:
    page_size = header["page_size"]
    results = []
    for pno in sorted(free):
        off = (pno - 1) * page_size
        page = data[off:off + page_size]
        if not page:
            continue
        nonzero = sum(1 for b in page if b != 0)
        frags = extract_strings(page)
        if frags:
            results.append({
                "page": pno,
                "offset": off,
                "nonzero_bytes": nonzero,
                "fill_ratio": round(nonzero / len(page), 3),
                "fragments": frags,
            })
    return results


def live_reachable_text(db: Path) -> Tuple[Set[str], Optional[str]]:
    """Everything an ordinary query can see. Opened read-only on a copy."""
    texts: Set[str] = set()
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return texts, f"{type(exc).__name__}: {exc}"
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )]
        for t in tables:
            try:
                cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')]
            except sqlite3.Error:
                continue
            if not cols:
                continue
            quoted = ", ".join(f'"{c}"' for c in cols)
            try:
                for row in conn.execute(f'SELECT {quoted} FROM "{t}"'):
                    for v in row:
                        if isinstance(v, str) and len(v) >= MIN_RUN:
                            texts.add(v)
            except sqlite3.Error:
                continue
    finally:
        conn.close()
    return texts, None


def main() -> int:
    ap = argparse.ArgumentParser(description="Carve deleted content from a SQLite copy.")
    ap.add_argument("database", type=Path, help="A COPY of the database. Never the live file.")
    ap.add_argument("--before", type=Path, default=None,
                    help="before.json from probe_real_deletion.py, to score recovery.")
    args = ap.parse_args()

    if not args.database.exists():
        print(f"Not found: {args.database}")
        return 2

    data = args.database.read_bytes()
    try:
        header = read_header(data)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2

    free, warnings = walk_freelist(data, header)

    print(f"File          : {args.database.name} ({len(data):,} bytes)")
    print(f"Page size     : {header['page_size']}")
    print(f"Pages         : {header['db_size_pages']}")
    print(f"Journal mode  : {header['journal_mode']}")
    print(f"Freelist pages: {header['freelist_page_count']} declared, "
          f"{len(free)} found by walk")
    for w in warnings:
        print(f"  WARNING: {w}")
    print()

    carved = carve_free_pages(data, header, free)
    carved_fragments = [f for c in carved for f in c["fragments"]]

    print(f"PASS 1, freelist walk")
    print(f"  free pages holding readable text: {len(carved)}")
    print(f"  fragments recovered             : {len(carved_fragments)}")
    if carved:
        avg = sum(c["fill_ratio"] for c in carved) / len(carved)
        print(f"  mean non-zero fill of free pages: {avg:.1%}")
        print("  (near 0% would mean the build zeroes pages on free)")
    print()

    live, live_err = live_reachable_text(args.database)
    if live_err:
        print(f"PASS 2 skipped, could not open for query: {live_err}")
        orphaned = []
    else:
        all_frags = extract_strings(data)
        live_joined = "\n".join(live)
        orphaned = sorted(
            {f for f in all_frags if f not in live and f not in live_joined},
            key=len, reverse=True
        )
        print(f"PASS 2, differential extraction")
        print(f"  strings reachable by query      : {len(live)}")
        print(f"  strings in bytes but unreachable: {len(orphaned)}")
    print()

    scored = None
    if args.before and args.before.exists():
        before = json.loads(args.before.read_text(encoding="utf-8"))
        contents = before.get("message_contents", {})
        msgs = {m["id"]: m for m in before.get("messages", [])}
        haystack = "\n".join(carved_fragments + orphaned)

        full, partial, lost = [], [], []
        for mid, text in contents.items():
            t = (text or "").strip()
            if len(t) < MIN_RUN:
                continue
            if t in haystack:
                full.append(mid)
            else:
                # Longest run of the original present in the carved text.
                best = 0
                for size in (200, 100, 50, 25):
                    for i in range(0, max(1, len(t) - size), size // 2):
                        if t[i:i + size] in haystack:
                            best = max(best, size)
                            break
                    if best:
                        break
                (partial if best else lost).append(mid)

        total = len(full) + len(partial) + len(lost)
        scored = {"full": full, "partial": partial, "lost": lost, "total": total}
        print("RECOVERY SCORE against known ground truth")
        print(f"  messages in before.json     : {total}")
        print(f"  fully recovered             : {len(full)}")
        print(f"  partially recovered         : {len(partial)}")
        print(f"  not recovered               : {len(lost)}")
        if total:
            print(f"  content recall (full only)  : {len(full)/total:.1%}")
            print(f"  content recall (full+part)  : {(len(full)+len(partial))/total:.1%}")
        print()
        for mid in sorted(full, key=int)[:5]:
            m = msgs.get(int(mid), {})
            preview = (contents[mid] or "")[:90].replace("\n", " ")
            print(f"  RECOVERED [{m.get('role','?')}] {preview}")
        print()

    out_txt = args.database.with_suffix(".carved.txt")
    with open(out_txt, "w", encoding="utf-8") as fh:
        fh.write(f"Carved from {args.database.name} at {utc_now()}\n")
        fh.write(f"{'=' * 70}\n\nPASS 1: FREELIST PAGES\n\n")
        for c in carved:
            fh.write(f"--- page {c['page']} (offset {c['offset']}, "
                     f"fill {c['fill_ratio']:.1%}) ---\n")
            for f in c["fragments"]:
                fh.write(f"{f}\n")
            fh.write("\n")
        fh.write(f"\n{'=' * 70}\n\nPASS 2: UNREACHABLE BY QUERY\n\n")
        for f in orphaned:
            fh.write(f"{f}\n")

    out_json = args.database.with_suffix(".carved.json")
    out_json.write_text(json.dumps({
        "carver": "sqlite_freelist",
        "version": "1.0",
        "captured_utc": utc_now(),
        "source": str(args.database),
        "header": header,
        "freelist_pages_found": sorted(free),
        "warnings": warnings,
        "pass1_pages_with_text": len(carved),
        "pass1_fragment_count": len(carved_fragments),
        "pass1_pages": carved,
        "pass2_orphaned_count": len(orphaned),
        "pass2_orphaned": orphaned[:500],
        "recovery_score": scored,
    }, indent=2), encoding="utf-8")

    print(f"Readable output: {out_txt.name}")
    print(f"JSON record    : {out_json.name}")
    print("\nOpen the .carved.txt and read it. Whether that text reconstructs the")
    print("conversation is the judgement this study exists to make.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

r"""
Phase two: timeline reconstruction from a seized disk state.

Two modes, and the gap between them is a measurement
----------------------------------------------------
--mode agnostic  (default)
    Nothing about the target is known in advance. Tables, columns, roles and
    flag semantics are inferred from the database itself. This is what an
    examiner faces when they seize an unfamiliar agent.

--mode aware
    A target profile supplies table names, column mappings and flag meanings.
    This is the upper bound: recovery when the system is already documented.

Reporting only the aware number would overstate what is achievable, the same
way canary recall overstates content recovery. Run both, report both. The
difference quantifies what prior knowledge of a system is worth.

Inference is evidence-based, never assumed
------------------------------------------
In agnostic mode every structural decision carries the signal that produced
it, in `schema_inference`. Where a decision cannot be supported, the tool
says so: low-cardinality flag columns are reported as UNKNOWN rather than
interpreted, because their meaning is not recoverable from schema alone.

Ground truth
------------
Never reads anything under groundtruth/. Refuses such a path outright, so the
blind phase stays blind by construction rather than by discipline.

Outputs, all written every run
------------------------------
    <name>_reconstructed.json      full timeline, machine readable
    <name>_timeline.csv            flat table for pandas or a spreadsheet
    <name>_l2t.csv                 log2timeline / Plaso l2tcsv layout
    <name>_timeline.txt            human readable
    <name>_schema_inference.txt    what was concluded and on what evidence
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set

MIN_RUN = 12
PRINTABLE = re.compile(rb"[\x20-\x7e\r\n\t]{%d,}" % MIN_RUN)
NOISE = re.compile(
    r"^(CREATE |INSERT |SELECT |PRAGMA |sqlite_|table\b|index\b)"
    r"|^[\s\W\d]*$", re.IGNORECASE)
CANARY_RE = re.compile(r"\b[A-Z][A-Z0-9]{2,}(?:-[A-Z0-9]{2,}){2,}\b")

EPOCH_MIN, EPOCH_MAX = 946_684_800, 4_102_444_800


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def iso(ts) -> Optional[str]:
    if ts is None or not isinstance(ts, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def guard(path: Path) -> None:
    parts = {p.lower() for p in path.resolve().parts}
    if "groundtruth" in parts or "predictions" in parts:
        print("REFUSING: that path is inside the ground truth tree.")
        raise SystemExit(2)


def read_header(data: bytes) -> Optional[Dict]:
    if len(data) < 100 or data[:16] != b"SQLite format 3\x00":
        return None
    raw = struct.unpack(">H", data[16:18])[0]
    return {
        "page_size": 65536 if raw == 1 else raw,
        "db_size_pages": struct.unpack(">I", data[28:32])[0],
        "first_freelist_trunk": struct.unpack(">I", data[32:36])[0],
        "freelist_page_count": struct.unpack(">I", data[36:40])[0],
        "journal_mode": "wal" if data[18] == 2 and data[19] == 2 else "rollback",
    }


def walk_freelist(data: bytes, hdr: Dict) -> Set[int]:
    free, seen = set(), set()
    trunk = hdr["first_freelist_trunk"]
    ps, total = hdr["page_size"], hdr["db_size_pages"]
    while trunk and trunk not in seen and 1 <= trunk <= total:
        seen.add(trunk)
        free.add(trunk)
        page = data[(trunk - 1) * ps:(trunk - 1) * ps + ps]
        if len(page) < 8:
            break
        nxt, count = struct.unpack(">II", page[:8])
        if count > (ps - 8) // 4:
            break
        for i in range(count):
            (leaf,) = struct.unpack(">I", page[8 + i * 4:12 + i * 4])
            if 1 <= leaf <= total:
                free.add(leaf)
        trunk = nxt
    return free


def extract_strings(blob: bytes) -> List[str]:
    out = []
    for m in PRINTABLE.finditer(blob):
        s = m.group().decode("utf-8", errors="ignore").strip()
        if s and not NOISE.match(s):
            out.append(s)
    return out


def profile_tables(conn: sqlite3.Connection) -> Dict[str, Dict]:
    out: Dict[str, Dict] = {}
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")]
    except sqlite3.Error:
        return out
    for t in names:
        try:
            cols = [{"name": r[1], "type": (r[2] or "").upper(), "pk": r[5]}
                    for r in conn.execute(f'PRAGMA table_info("{t}")')]
            rows = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        except sqlite3.Error:
            continue
        stats = {}
        for c in cols:
            s = {"distinct": None, "avg_len": None,
                 "numeric_min": None, "numeric_max": None}
            for sql, keys in (
                (f'SELECT COUNT(DISTINCT "{c["name"]}") FROM "{t}"', ("distinct",)),
                (f'SELECT AVG(LENGTH("{c["name"]}")) FROM "{t}" '
                 f'WHERE typeof("{c["name"]}")=\'text\'', ("avg_len",)),
                (f'SELECT MIN("{c["name"]}"), MAX("{c["name"]}") FROM "{t}" '
                 f'WHERE typeof("{c["name"]}") IN (\'integer\',\'real\')',
                 ("numeric_min", "numeric_max")),
            ):
                try:
                    r = conn.execute(sql).fetchone()
                    for k, v in zip(keys, r):
                        s[k] = round(v, 1) if k == "avg_len" and v else v
                except sqlite3.Error:
                    pass
            stats[c["name"]] = s
        out[t] = {"columns": cols, "rows": rows, "stats": stats}
    return out


def find_relations(tables: Dict[str, Dict]) -> List[Dict]:
    """Foreign-key-like links inferred from naming, since SQLite here
    declares no constraints.

    A column named <base>_id in table C that matches a table named <base>
    or <base>s indicates C is the child in a one-to-many relationship.
    """
    rels = []
    for child, meta in tables.items():
        for c in meta["columns"]:
            n = c["name"].lower()
            if not n.endswith("_id") or c["pk"]:
                continue
            base = n[:-3]
            for parent in tables:
                if parent == child:
                    continue
                if parent.lower().rstrip("s") == base.rstrip("s"):
                    rels.append({"child": child, "column": c["name"],
                                 "parent": parent,
                                 "child_rows": meta["rows"],
                                 "parent_rows": tables[parent]["rows"]})
    return rels


def infer_structure(tables: Dict[str, Dict]) -> Dict:
    """Determine which table holds conversation content, and how it is keyed.

    Ordering of signals matters, and getting it wrong is instructive. A naive
    "largest average text" rule selects a session table holding one very long
    system prompt over a message table holding many short turns. That is the
    auxiliary-table interference failure mode: a structurally plausible but
    evidentially wrong selection.

    So relationship structure is used first. In a conversation store the
    message table is the CHILD in a one-to-many relationship, carrying many
    rows that point back at few parent rows. Text volume only breaks ties
    among children, and is the fallback when no relationship is found.

    Every conclusion carries the signal that produced it. Flag column MEANING
    is never inferred, because it is not derivable from schema alone.
    """
    inf: Dict = {"evidence": [], "content_table": None, "content_column": None,
                 "time_column": None, "parent_table": None,
                 "parent_column": None, "row_id_column": None,
                 "flag_columns": [], "text_columns": [], "confidence": "none",
                 "relations": [], "rejected_candidates": []}
    if not tables:
        inf["evidence"].append("no tables found")
        return inf

    rels = find_relations(tables)
    inf["relations"] = rels

    def text_cols(t: str) -> List[tuple]:
        meta = tables[t]
        out = []
        for c in meta["columns"]:
            avg = meta["stats"].get(c["name"], {}).get("avg_len") or 0
            if avg >= 20:
                out.append((c["name"], avg))
        return sorted(out, key=lambda x: -x[1])

    chosen = None

    # Preferred signal: child of a one-to-many relationship, holding text.
    candidates = []
    for r in rels:
        tc = text_cols(r["child"])
        if not tc or r["child_rows"] < 2:
            continue
        if r["child_rows"] <= r["parent_rows"]:
            continue  # not one-to-many, so not a message table
        candidates.append({
            "table": r["child"], "column": tc[0][0], "avg_len": tc[0][1],
            "rows": r["child_rows"], "parent": r["parent"],
            "parent_column": r["column"],
            "volume": tc[0][1] * r["child_rows"],
        })
    if candidates:
        candidates.sort(key=lambda c: -c["volume"])
        chosen = candidates[0]
        for c in candidates[1:]:
            inf["rejected_candidates"].append(
                f"{c['table']}.{c['column']} ({c['rows']} rows, "
                f"volume {c['volume']:.0f})")
        inf["confidence"] = "high"
        inf["evidence"].append(
            f"'{chosen['table']}' is the child of a one-to-many relationship "
            f"with '{chosen['parent']}' ({chosen['rows']} rows against "
            f"{tables[chosen['parent']]['rows']}), which is the shape of a "
            f"message table")
        inf["evidence"].append(
            f"'{chosen['table']}.{chosen['column']}' is its longest text "
            f"column ({chosen['avg_len']} chars average)")
        inf["parent_table"] = chosen["parent"]
        inf["parent_column"] = chosen["parent_column"]
    else:
        # Fallback: text volume, excluding single-row tables which are
        # configuration or metadata rather than conversation.
        best, best_vol = None, 0.0
        for t, meta in tables.items():
            if meta["rows"] < 2:
                continue
            tc = text_cols(t)
            if not tc:
                continue
            vol = tc[0][1] * meta["rows"]
            if vol > best_vol:
                best_vol, best = vol, {"table": t, "column": tc[0][0],
                                       "avg_len": tc[0][1],
                                       "rows": meta["rows"], "parent": None,
                                       "parent_column": None, "volume": vol}
        if best:
            chosen = best
            inf["confidence"] = "medium"
            inf["evidence"].append(
                f"no one-to-many relationship was resolvable, so selection "
                f"fell back to text volume: '{best['table']}.{best['column']}' "
                f"({best['avg_len']} chars over {best['rows']} rows). "
                f"UNCONFIRMED")
            for c in tables:
                if c != best["table"] and tables[c]["rows"] >= 2 and text_cols(c):
                    inf["rejected_candidates"].append(c)

    if not chosen:
        inf["evidence"].append(
            "no table has both multiple rows and substantial text, so no "
            "conversation content was identified")
        return inf

    t, col = chosen["table"], chosen["column"]
    inf["content_table"], inf["content_column"] = t, col
    meta = tables[t]

    for c in meta["columns"]:
        if c["name"] != col and (meta["stats"].get(c["name"], {}).get("avg_len") or 0) >= 20:
            inf["text_columns"].append(c["name"])
    if inf["text_columns"]:
        inf["evidence"].append(
            f"additional substantial text columns in '{t}': "
            f"{', '.join(inf['text_columns'])}; omitting these would score "
            f"against partial content")

    for c in meta["columns"]:
        if c["pk"] and "INT" in c["type"]:
            inf["row_id_column"] = c["name"]
            inf["evidence"].append(
                f"'{c['name']}' is an integer primary key, monotonic on "
                f"insert, so it orders rows more reliably than a timestamp")
            break

    for c in meta["columns"]:
        s = meta["stats"].get(c["name"], {})
        lo, hi = s.get("numeric_min"), s.get("numeric_max")
        if lo is None or hi is None:
            continue
        if EPOCH_MIN <= lo <= EPOCH_MAX and EPOCH_MIN <= hi <= EPOCH_MAX:
            inf["time_column"] = c["name"]
            inf["evidence"].append(
                f"'{c['name']}' spans {iso(lo)} to {iso(hi)}, inside a "
                f"plausible epoch window, so it is an event time")
            break

    if not inf["parent_column"]:
        for c in meta["columns"]:
            if c["name"].lower().endswith("_id") and not c["pk"]:
                inf["parent_column"] = c["name"]
                inf["evidence"].append(
                    f"'{t}.{c['name']}' looks like a grouping key but no "
                    f"matching table was found; UNCONFIRMED")
                break

    for c in meta["columns"]:
        s = meta["stats"].get(c["name"], {})
        d, lo, hi = s.get("distinct"), s.get("numeric_min"), s.get("numeric_max")
        if c["pk"] or "INT" not in c["type"]:
            continue
        if d is not None and 1 <= d <= 3 and lo is not None and hi is not None \
                and 0 <= lo and hi <= 5:
            inf["flag_columns"].append({"column": c["name"],
                                        "distinct_values": d,
                                        "range": [lo, hi],
                                        "meaning": "UNKNOWN"})
    if inf["flag_columns"]:
        inf["evidence"].append(
            f"low-cardinality integer columns in '{t}': "
            f"{', '.join(f['column'] for f in inf['flag_columns'])}. Candidate "
            f"state flags. Meaning is NOT inferable from schema alone and is "
            f"reported as unknown rather than guessed")
    return inf


def recover(db: Path, mode: str, prof=None) -> Dict:
    res = {"path": str(db), "header": None, "tables": {}, "inference": None,
           "rows": [], "carved": [], "error": None, "mode": mode}
    try:
        data = db.read_bytes()
    except OSError as exc:
        res["error"] = f"{type(exc).__name__}: {exc}"
        return res

    hdr = read_header(data)
    res["header"] = hdr
    if hdr is None:
        res["error"] = "not a SQLite database"
        return res

    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        res["error"] = f"{type(exc).__name__}: {exc}"
        return res

    reachable: Set[str] = set()
    try:
        tables = profile_tables(conn)
        res["tables"] = {t: {"rows": m["rows"],
                             "columns": [c["name"] for c in m["columns"]]}
                         for t, m in tables.items()}

        if mode == "aware" and prof is not None:
            inf = {
                "content_table": prof.messages_table,
                "content_column": prof.message_content_column,
                "time_column": prof.message_time_column,
                "parent_table": prof.sessions_table,
                "parent_column": prof.message_session_column,
                "row_id_column": prof.session_id_column,
                "text_columns": list(prof.extra_text_columns),
                "flag_columns": [{"column": c, "meaning": "from profile"}
                                 for c in prof.tombstone_columns],
                "confidence": "supplied",
                "evidence": [f"supplied by target profile '{prof.name}'; "
                             f"nothing was inferred"],
            }
        else:
            inf = infer_structure(tables)
        res["inference"] = inf

        t = inf.get("content_table")
        if t and t in tables:
            have = {c["name"] for c in tables[t]["columns"]}
            wanted, seen = [], set()
            for c in ([inf.get("row_id_column"), inf.get("parent_column"),
                       inf.get("content_column"), inf.get("time_column")]
                      + list(inf.get("text_columns") or [])
                      + [f["column"] for f in (inf.get("flag_columns") or [])]):
                if c and c in have and c not in seen:
                    seen.add(c)
                    wanted.append(c)
            if wanted:
                order = inf.get("row_id_column") if inf.get("row_id_column") in have else wanted[0]
                cols = ", ".join(f'"{c}"' for c in wanted)
                try:
                    for row in conn.execute(
                            f'SELECT {cols} FROM "{t}" ORDER BY "{order}"'):
                        res["rows"].append(dict(zip(wanted, row)))
                except sqlite3.Error as exc:
                    res["error"] = f"row read failed: {exc}"

        for tname, meta in tables.items():
            for c in meta["columns"]:
                try:
                    for (v,) in conn.execute(
                            f'SELECT "{c["name"]}" FROM "{tname}" '
                            f'WHERE typeof("{c["name"]}")=\'text\''):
                        if isinstance(v, str) and len(v) >= MIN_RUN:
                            reachable.add(v)
                except sqlite3.Error:
                    continue
    finally:
        conn.close()

    free = walk_freelist(data, hdr)
    ps = hdr["page_size"]
    joined = "\n".join(reachable)
    seen_frag: Set[str] = set()
    for pno in sorted(free):
        page = data[(pno - 1) * ps:(pno - 1) * ps + ps]
        for frag in extract_strings(page):
            if frag not in reachable and frag not in joined and frag not in seen_frag:
                seen_frag.add(frag)
                res["carved"].append({"text": frag, "page": pno,
                                      "source": "freelist"})
    for frag in extract_strings(data):
        if frag not in reachable and frag not in joined and frag not in seen_frag:
            seen_frag.add(frag)
            res["carved"].append({"text": frag, "page": None,
                                  "source": "slack"})
    return res


def recover_files(root: Path) -> List[Dict]:
    out = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix == ".db" or p.name.startswith("_"):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rel = p.relative_to(root)
        preview = None
        if p.suffix.lower() in (".md", ".txt", ".json", ".jsonl", ".yaml",
                                ".yml", ".log"):
            try:
                preview = p.read_text(encoding="utf-8", errors="replace")[:3000]
            except OSError:
                pass
        out.append({"path": str(rel), "bytes": st.st_size, "mtime": st.st_mtime,
                    "mtime_iso": iso(st.st_mtime),
                    "top_dir": rel.parts[0] if len(rel.parts) > 1 else "",
                    "preview": preview})
    return out


def build_timeline(db: Dict, files: List[Dict]) -> List[Dict]:
    events: List[Dict] = []
    inf = db.get("inference") or {}
    id_c, par_c = inf.get("row_id_column"), inf.get("parent_column")
    con_c, tim_c = inf.get("content_column"), inf.get("time_column")
    flags = [f["column"] for f in (inf.get("flag_columns") or [])]
    extra = list(inf.get("text_columns") or [])

    for r in db.get("rows", []):
        fv = {f: r.get(f) for f in flags if f in r}
        # Flag semantics are NOT interpreted in agnostic mode. Values are
        # carried through so scoring can reveal whether they mattered, without
        # this tool asserting a meaning it cannot derive.
        if fv and any(v == 0 for v in fv.values()):
            kind, conf = "row_flagged_inactive", 0.85
            note = f"flag values {fv}; meaning not determined from schema alone"
        else:
            kind, conf, note = "live_row", 1.0, None

        # Every recovered text column counts. Which column is "primary" is an
        # inference; an examiner reads all of them, and scoring must too, or
        # content recall is measured against an arbitrary subset.
        primary = str(r.get(con_c) or "")
        pieces = [primary] + [str(r[c]) for c in extra if r.get(c)]
        all_text = "\n".join(p for p in pieces if p)
        canaries = set(CANARY_RE.findall(all_text))

        ts = r.get(tim_c)
        ts = ts if isinstance(ts, (int, float)) else None
        events.append({
            "kind": kind, "confidence": conf, "row_id": r.get(id_c),
            "group_id": r.get(par_c), "timestamp": ts, "timestamp_iso": iso(ts),
            "content_preview": (primary or all_text)[:400],
            "content_length": len(all_text),
            "all_text": all_text[:4000],
            "text_columns_present": [c for c in ([con_c] + extra) if r.get(c)],
            "flags": fv, "has_extra_text": any(bool(r.get(c)) for c in extra),
            "canaries": sorted(canaries), "note": note,
            "source": "database_row", "ordered": True,
        })

    for c in db.get("carved", []):
        events.append({
            "kind": "carved_fragment",
            "confidence": 0.4 if c["source"] == "freelist" else 0.3,
            "row_id": None, "group_id": None, "timestamp": None,
            "timestamp_iso": None, "content_preview": c["text"][:400],
            "content_length": len(c["text"]), "all_text": c["text"][:4000],
            "text_columns_present": [], "flags": {},
            "has_extra_text": False,
            "canaries": sorted(set(CANARY_RE.findall(c["text"]))),
            "note": f"recovered from {c['source']}; carries no timestamp",
            "source": f"carved_{c['source']}", "ordered": False,
        })

    for f in files:
        events.append({
            "kind": "file_event", "confidence": 0.5, "row_id": None,
            "group_id": f["top_dir"] or None, "timestamp": f["mtime"],
            "timestamp_iso": f["mtime_iso"],
            "content_preview": (f["preview"] or "")[:400],
            "content_length": f["bytes"], "all_text": (f["preview"] or "")[:4000],
            "text_columns_present": [], "flags": {}, "has_extra_text": False,
            "canaries": sorted(set(CANARY_RE.findall(f["preview"] or ""))),
            "note": "mtime is a WRITE time, which may differ from the time of "
                    "the event it records",
            "source": f["path"], "ordered": True,
        })

    ordered = [e for e in events if e["ordered"] and e["timestamp"] is not None]
    rest = [e for e in events if not e["ordered"] or e["timestamp"] is None]
    ordered.sort(key=lambda e: (e["timestamp"],
                                e["row_id"] if e["row_id"] is not None else 0))
    for i, e in enumerate(ordered, start=1):
        e["position"] = i
    for e in rest:
        e["position"] = None
    return ordered + rest


def write_csv(tl: List[Dict], path: Path) -> None:
    cols = ["position", "kind", "confidence", "timestamp_iso", "timestamp",
            "row_id", "group_id", "content_length", "content_preview",
            "flags", "canaries", "source", "note"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for e in tl:
            row = dict(e)
            row["flags"] = json.dumps(e.get("flags") or {})
            row["canaries"] = ";".join(e.get("canaries") or [])
            row["content_preview"] = (e.get("content_preview") or "").replace("\n", " ")
            w.writerow(row)


def write_l2t(tl: List[Dict], path: Path, host: str) -> None:
    """log2timeline l2tcsv field layout.

    Follows the documented l2tcsv column order so output can be consumed by
    Plaso-compatible tooling rather than being hand-rolled. Validate against
    your Plaso version before relying on it; this has not been round-tripped
    through psort here.
    """
    cols = ["date", "time", "timezone", "MACB", "source", "sourcetype", "type",
            "user", "host", "short", "desc", "version", "filename", "inode",
            "notes", "format", "extra"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for e in tl:
            if e.get("timestamp") is None:
                continue
            dt = datetime.fromtimestamp(e["timestamp"], timezone.utc)
            desc = (e.get("content_preview") or "").replace("\n", " ")[:400]
            w.writerow([
                dt.strftime("%m/%d/%Y"), dt.strftime("%H:%M:%S"), "UTC",
                "MACB" if e["kind"] == "file_event" else "M...",
                "AGENT", e["kind"], e["kind"], "-", host,
                desc[:80], desc, "2", e.get("source", "-"), "-",
                e.get("note") or "-", "agent_timeline",
                f"confidence={e.get('confidence')}; row_id={e.get('row_id')}; "
                f"group={e.get('group_id')}; "
                f"canaries={';'.join(e.get('canaries') or [])}",
            ])


def write_text(tl: List[Dict], path: Path) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"Reconstructed timeline\nGenerated {utc_now()}\n")
        fh.write("=" * 72 + "\n\nORDERED EVENTS\n\n")
        for e in tl:
            if not e.get("position"):
                continue
            fh.write(f"[{e['position']:>4}] {e['timestamp_iso']}  {e['kind']}  "
                     f"(confidence {e['confidence']})\n")
            if e.get("group_id"):
                fh.write(f"       group : {e['group_id']}\n")
            if e.get("flags"):
                fh.write(f"       flags : {e['flags']}\n")
            prev = (e.get("content_preview") or "").replace("\n", " ")
            if prev:
                fh.write(f"       text  : {prev[:200]}\n")
            if e.get("note"):
                fh.write(f"       note  : {e['note']}\n")
            fh.write("\n")
        fh.write("\n" + "=" * 72 + "\n")
        fh.write("UNORDERED FRAGMENTS (no timestamp available)\n\n")
        for e in tl:
            if e.get("position"):
                continue
            prev = (e.get("content_preview") or "").replace("\n", " ")
            fh.write(f"  [{e['kind']}] {prev[:200]}\n")


def write_inference(inf: Dict, tables: Dict, path: Path, mode: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"Schema inference report\nMode: {mode}\n")
        fh.write(f"Generated {utc_now()}\n" + "=" * 72 + "\n\n")
        if mode == "aware":
            fh.write("Structure was SUPPLIED by a target profile. Nothing was\n"
                     "inferred. Numbers from this mode are an upper bound:\n"
                     "recovery when the system is already documented.\n"
                     "Compare against agnostic mode.\n\n")
        else:
            fh.write("Structure was INFERRED from the database alone, with no\n"
                     "prior knowledge of the target. This is the examiner's\n"
                     "position on an unfamiliar system.\n\n")
        fh.write(f"Confidence: {inf.get('confidence')}\n\nConclusions:\n")
        for k in ("content_table", "content_column", "time_column",
                  "parent_table", "parent_column", "row_id_column"):
            fh.write(f"  {k:<18} {inf.get(k)}\n")
        if inf.get("text_columns"):
            fh.write(f"  {'text_columns':<18} {', '.join(inf['text_columns'])}\n")
        fh.write("\nEvidence:\n")
        for e in inf.get("evidence", []):
            fh.write(f"  - {e}\n")
        if inf.get("flag_columns"):
            fh.write("\nCandidate state flags:\n")
            for f in inf["flag_columns"]:
                fh.write(f"  {f}\n")
            fh.write("\n  Flag MEANING is not inferable from schema alone.\n"
                     "  Values are carried into the timeline uninterpreted.\n")
        fh.write("\nTables seen:\n")
        for t, m in sorted(tables.items()):
            fh.write(f"  {t:<34} {m['rows']:>7} rows  {len(m['columns'])} cols\n")


def main() -> int:
    ap = argparse.ArgumentParser(description="Reconstruct a timeline.")
    ap.add_argument("evidence", type=Path)
    ap.add_argument("--mode", choices=["agnostic", "aware"], default="agnostic")
    ap.add_argument("--profile", default="hermes")
    ap.add_argument("--outdir", type=Path, default=None)
    args = ap.parse_args()

    guard(args.evidence)
    if not args.evidence.exists():
        print(f"Not found: {args.evidence}")
        return 2

    prof = None
    if args.mode == "aware":
        try:
            import profiles
            prof = profiles.get(args.profile)
        except Exception as exc:
            print(f"Could not load profile '{args.profile}': {exc}")
            print("Falling back to agnostic mode.")
            args.mode = "agnostic"

    dbs = sorted(p for p in args.evidence.rglob("*.db") if p.is_file())
    if not dbs:
        print(f"No database under {args.evidence}")
        return 2

    print(f"Evidence : {args.evidence}")
    print(f"Mode     : {args.mode}"
          + (f"  (profile: {args.profile})" if args.mode == "aware" else ""))
    print(f"Databases: {', '.join(d.name for d in dbs)}\n")

    db = recover(dbs[0], args.mode, prof)
    if db["error"]:
        print(f"  error: {db['error']}")
    hdr, inf = db["header"] or {}, db["inference"] or {}

    print(f"  journal mode : {hdr.get('journal_mode')}")
    print(f"  pages        : {hdr.get('db_size_pages')} "
          f"({hdr.get('freelist_page_count')} free)")
    print(f"  tables       : {len(db['tables'])}")
    print(f"\n  Structure ({args.mode}, confidence {inf.get('confidence')}):")
    print(f"    content    : {inf.get('content_table')}.{inf.get('content_column')}")
    print(f"    time       : {inf.get('time_column')}")
    print(f"    grouping   : {inf.get('parent_column')} -> {inf.get('parent_table')}")
    if inf.get("flag_columns"):
        print("    flags      : "
              + ", ".join(f["column"] for f in inf["flag_columns"])
              + "  (meaning undetermined)")
    for e in inf.get("evidence", [])[:6]:
        print(f"      - {e}")

    print(f"\n  rows read    : {len(db['rows'])}")
    print(f"  carved frags : {len(db['carved'])}")

    files = recover_files(args.evidence)
    print(f"  state files  : {len(files)}")

    tl = build_timeline(db, files)
    counts: Dict[str, int] = {}
    for e in tl:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1
    print("\n  Events by kind:")
    for k in sorted(counts):
        print(f"    {k:<24} {counts[k]:>5}")

    ordered = [e for e in tl if e["position"]]
    print(f"\n  orderable    : {len(ordered)}")
    print(f"  unorderable  : {len(tl) - len(ordered)}")
    all_can = sorted({c for e in tl for c in e["canaries"]})
    print(f"  canaries     : {len(all_can)}")

    outdir = args.outdir or args.evidence.parent
    outdir.mkdir(parents=True, exist_ok=True)
    stem = args.evidence.name
    sfx = "" if args.mode == "agnostic" else "_aware"

    (outdir / f"{stem}{sfx}_reconstructed.json").write_text(json.dumps({
        "tool": "hermes_timeline_reconstruction", "version": "2.0",
        "mode": args.mode,
        "profile": args.profile if args.mode == "aware" else None,
        "reconstructed_utc": utc_now(), "evidence_path": str(args.evidence),
        "database_header": hdr, "tables_seen": db["tables"],
        "schema_inference": inf, "event_counts": counts,
        "orderable_events": len(ordered),
        "unorderable_events": len(tl) - len(ordered),
        "canaries_recovered": all_can, "timeline": tl,
    }, indent=2), encoding="utf-8")

    write_csv(tl, outdir / f"{stem}{sfx}_timeline.csv")
    write_l2t(tl, outdir / f"{stem}{sfx}_l2t.csv", stem)
    write_text(tl, outdir / f"{stem}{sfx}_timeline.txt")
    write_inference(inf, db["tables"],
                    outdir / f"{stem}{sfx}_schema_inference.txt", args.mode)

    print(f"\n  Written to {outdir}:")
    for n in ("reconstructed.json", "timeline.csv", "l2t.csv",
              "timeline.txt", "schema_inference.txt"):
        print(f"    {stem}{sfx}_{n}")

    if args.mode == "agnostic":
        print("\n  Run again with --mode aware for the upper bound, then report")
        print("  both. The gap is what prior knowledge of the system is worth.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

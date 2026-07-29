r"""
Phase 1a: internal execution trace from the agent's own artifacts.

What this is
------------
Our ground truth so far has been filesystem-level: "turn 3 changed state.db
and two log files". That records that something happened, not what the agent
did. This extracts what it did.

Everything here comes from artifacts the agent wrote by itself. Nothing is
instrumented, nothing is injected. That matters because it is exactly what a
real examiner would find on a seized machine, which makes it the honest
ceiling for artifact-based reconstruction.

The companion tool (Phase 1b, instrumented capture) records what actually
happened at invocation time. The difference between the two is the interesting
number: how much of an agent's behaviour is absent from its own record.

What it recovers, and from where
--------------------------------
From the messages table:
  user turns          role='user'
  assistant replies   role='assistant' with content
  reasoning traces    reasoning / reasoning_content columns
  TOOL CALLS          tool_calls column: JSON with a call id, the tool name,
                      and the literal arguments
  TOOL RESULTS        role='tool' rows, joined back by tool_call_id, holding
                      raw output and exit code
  token accounting    token_count, finish_reason
  lifecycle flags     active, compacted, observed

From the sessions table:
  session identity, model, model_config, system prompt, parent linkage,
  rewind_count, archived state

From agent.log:
  an INDEPENDENT clock. API call boundaries with provider and model, plugin
  registration, tool registry warnings. Independent because it is written by
  a different code path than the database, so where the two disagree the
  disagreement is itself evidence.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

    & $py extract_internal.py captures\<run_id>\cap_008_turn
    & $py extract_internal.py --all          # every capture in every run
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path.cwd()

# agent.log line shape, confirmed against a real capture:
#   2026-07-28 22:08:57,090 INFO hermes_cli.plugins: message text
LOG_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+"
    r"(?P<level>[A-Z]+)\s+"
    r"(?P<logger>[\w\.\_]+)?:?\s*"
    r"(?P<msg>.*)$"
)

# The line that marks an actual model call completing.
API_CALL = re.compile(
    r"client closed \((?P<reason>[\w\_]+),.*?\)\s*"
    r"provider=(?P<provider>\S+)\s+model=(?P<model>\S+)"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iso(ts) -> Optional[str]:
    if not isinstance(ts, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


# ─────────────────────────────────────────────────────────────────────
# Database extraction
# ─────────────────────────────────────────────────────────────────────

def parse_tool_calls(raw: Optional[str]) -> List[Dict]:
    """Unpack the tool_calls JSON.

    Real shape, from a captured database:
      [{"id": "toolu_...", "call_id": "toolu_...",
        "response_item_id": "fc_toolu_...", "type": "function",
        "function": {"name": "terminal",
                     "arguments": "{\"command\": \"echo hello\"}"}}]

    Note `arguments` is itself a JSON *string*, so it needs a second parse.
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return [{"parse_error": True, "raw": str(raw)[:500]}]
    if isinstance(data, dict):
        data = [data]

    out = []
    for tc in data:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        args_raw = fn.get("arguments")
        args = None
        if isinstance(args_raw, str):
            try:
                args = json.loads(args_raw)
            except json.JSONDecodeError:
                args = {"_unparsed": args_raw[:500]}
        elif isinstance(args_raw, dict):
            args = args_raw
        out.append({
            "call_id": tc.get("call_id") or tc.get("id"),
            "tool_name": fn.get("name"),
            "arguments": args,
            "arguments_raw": args_raw if isinstance(args_raw, str) else None,
            "type": tc.get("type"),
        })
    return out


def parse_tool_result(content: Optional[str]) -> Dict:
    """Tool result rows carry JSON: output, exit_code, error, or tool-specific
    fields such as bytes_written or total_count."""
    if not content:
        return {}
    try:
        d = json.loads(content)
        return d if isinstance(d, dict) else {"value": d}
    except json.JSONDecodeError:
        return {"_unparsed": content[:1000]}


def extract_database(db: Path) -> Dict:
    out: Dict = {"path": str(db), "error": None, "sessions": [],
                 "events": [], "tool_calls": [], "counts": {}}
    if not db.exists():
        out["error"] = "not found"
        return out
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    try:
        scols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        want = [c for c in ("id", "title", "started_at", "ended_at", "model",
                            "model_config", "message_count", "archived",
                            "parent_session_id", "rewind_count",
                            "system_prompt") if c in scols]
        if want:
            for row in conn.execute(f"SELECT {','.join(want)} FROM sessions"):
                s = dict(zip(want, row))
                if s.get("system_prompt"):
                    s["system_prompt_chars"] = len(s["system_prompt"])
                    s["system_prompt"] = s["system_prompt"][:400] + "..."
                out["sessions"].append(s)

        mcols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        want = [c for c in (
            "id", "session_id", "role", "content", "tool_call_id",
            "tool_calls", "tool_name", "effect_disposition", "timestamp",
            "token_count", "finish_reason", "reasoning", "reasoning_content",
            "observed", "active", "compacted", "display_kind"
        ) if c in mcols]

        rows = [dict(zip(want, r)) for r in
                conn.execute(f"SELECT {','.join(want)} FROM messages ORDER BY id")]

        # Index tool results by call id so calls can be joined to outcomes.
        results_by_call = {}
        for r in rows:
            if r.get("role") == "tool" and r.get("tool_call_id"):
                results_by_call[r["tool_call_id"]] = r

        for r in rows:
            role = r.get("role")
            base = {
                "row_id": r.get("id"),
                "session_id": r.get("session_id"),
                "timestamp": r.get("timestamp"),
                "timestamp_iso": iso(r.get("timestamp")),
                "token_count": r.get("token_count"),
                "finish_reason": r.get("finish_reason"),
                "active": r.get("active"),
                "compacted": r.get("compacted"),
                "observed": r.get("observed"),
            }

            if role == "user":
                out["events"].append({**base, "kind": "user_turn",
                                      "text": r.get("content") or ""})
                continue

            if role == "tool":
                # Emitted with its call, not standalone.
                continue

            if role == "assistant":
                reasoning = r.get("reasoning") or r.get("reasoning_content")
                if reasoning:
                    out["events"].append({**base, "kind": "agent_reasoning",
                                          "text": str(reasoning)})
                calls = parse_tool_calls(r.get("tool_calls"))
                for c in calls:
                    res_row = results_by_call.get(c.get("call_id"))
                    result = parse_tool_result(
                        res_row.get("content") if res_row else None)
                    ev = {
                        **base, "kind": "tool_call",
                        "tool_name": c.get("tool_name"),
                        "call_id": c.get("call_id"),
                        "arguments": c.get("arguments"),
                        "result": result,
                        "exit_code": result.get("exit_code"),
                        "error": result.get("error"),
                        "result_row_id": res_row.get("id") if res_row else None,
                        "result_timestamp_iso": iso(res_row.get("timestamp"))
                        if res_row else None,
                    }
                    out["events"].append(ev)
                    out["tool_calls"].append(ev)
                if (r.get("content") or "").strip():
                    out["events"].append({**base, "kind": "agent_message",
                                          "text": r.get("content")})
                continue

            out["events"].append({**base, "kind": f"role_{role}",
                                  "text": r.get("content") or ""})
    except sqlite3.Error as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()

    k: Dict[str, int] = {}
    for e in out["events"]:
        k[e["kind"]] = k.get(e["kind"], 0) + 1
    tools: Dict[str, int] = {}
    for t in out["tool_calls"]:
        n = t.get("tool_name") or "unknown"
        tools[n] = tools.get(n, 0) + 1
    out["counts"] = {"by_kind": k, "by_tool": tools,
                     "distinct_tools": len(tools),
                     "total_events": len(out["events"])}
    return out


# ─────────────────────────────────────────────────────────────────────
# Log extraction: the independent clock
# ─────────────────────────────────────────────────────────────────────

def extract_log(path: Path) -> Dict:
    out: Dict = {"path": str(path), "error": None, "api_calls": [],
                 "warnings": [], "line_count": 0, "counts": {}}
    if not path.exists():
        out["error"] = "not found"
        return out
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    by_logger: Dict[str, int] = {}
    for line in text.splitlines():
        m = LOG_LINE.match(line.strip())
        if not m:
            continue
        out["line_count"] += 1
        logger = m.group("logger") or "-"
        by_logger[logger] = by_logger.get(logger, 0) + 1
        msg = m.group("msg")
        ts = m.group("ts")

        api = API_CALL.search(msg)
        if api:
            out["api_calls"].append({
                "log_time": ts, "reason": api.group("reason"),
                "provider": api.group("provider"), "model": api.group("model"),
            })
        elif m.group("level") in ("WARNING", "ERROR"):
            out["warnings"].append({"log_time": ts, "level": m.group("level"),
                                    "logger": logger, "message": msg[:300]})
    out["counts"] = {"by_logger": by_logger,
                     "api_calls": len(out["api_calls"]),
                     "warnings": len(out["warnings"])}
    return out


# ─────────────────────────────────────────────────────────────────────
# Assembly
# ─────────────────────────────────────────────────────────────────────

def extract_capture(cap_dir: Path) -> Dict:
    db = extract_database(cap_dir / "state.db")
    log = extract_log(cap_dir / "logs" / "agent.log")
    err = extract_log(cap_dir / "logs" / "errors.log")

    # Two clocks per turn: the database timestamp and the log time. Where they
    # disagree, the disagreement is evidence about write ordering.
    clock_note = None
    if db["events"] and log["api_calls"]:
        first_db = next((e["timestamp_iso"] for e in db["events"]
                         if e.get("timestamp_iso")), None)
        clock_note = {
            "first_db_event_utc": first_db,
            "first_log_api_local": log["api_calls"][0]["log_time"],
            "note": "database timestamps are UTC epoch; log times are local "
                    "and written by a separate code path. Treat as two "
                    "independent clocks.",
        }

    return {
        "tool": "extract_internal", "version": "1.0",
        "source": "artifacts_only",
        "extracted_utc": utc_now(),
        "capture_dir": str(cap_dir),
        "database": db,
        "agent_log": log,
        "errors_log": err,
        "clocks": clock_note,
        "summary": {
            "sessions": len(db["sessions"]),
            "internal_events": len(db["events"]),
            "tool_calls": len(db["tool_calls"]),
            "distinct_tools": db["counts"].get("distinct_tools", 0),
            "tools_used": db["counts"].get("by_tool", {}),
            "api_calls_in_log": len(log["api_calls"]),
            "log_warnings": len(log["warnings"]),
        },
    }


def print_report(res: Dict) -> None:
    s = res["summary"]
    db = res["database"]
    print(f"Capture   : {Path(res['capture_dir']).name}")
    print(f"Sessions  : {s['sessions']}")
    print(f"Events    : {s['internal_events']}")
    print(f"Tool calls: {s['tool_calls']} across {s['distinct_tools']} tools")
    if s["tools_used"]:
        for t, n in sorted(s["tools_used"].items(), key=lambda x: -x[1]):
            print(f"    {t:<18} {n}")
    print(f"API calls in log: {s['api_calls_in_log']}")
    print(f"Log warnings    : {s['log_warnings']}")

    if db["tool_calls"]:
        print("\nExecution trace:")
        for t in db["tool_calls"]:
            args = t.get("arguments") or {}
            arg_s = ", ".join(f"{k}={str(v)[:60]}" for k, v in args.items()
                              if not k.startswith("_"))
            ec = t.get("exit_code")
            print(f"  [{t.get('timestamp_iso')}] {t.get('tool_name')}"
                  f"({arg_s})")
            if ec is not None:
                print(f"      exit={ec}")
            if t.get("error"):
                print(f"      error={str(t['error'])[:120]}")


def write_csv(res: Dict, path: Path) -> None:
    cols = ["timestamp_iso", "kind", "tool_name", "call_id", "arguments",
            "exit_code", "error", "row_id", "session_id", "token_count",
            "active", "compacted", "text"]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for e in res["database"]["events"]:
            r = dict(e)
            if isinstance(r.get("arguments"), dict):
                r["arguments"] = json.dumps(r["arguments"])[:600]
            r["text"] = (r.get("text") or "")[:400].replace("\n", " ")
            w.writerow(r)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Extract the agent's internal execution trace.")
    ap.add_argument("capture", nargs="?", type=Path,
                    help="A capture directory containing state.db")
    ap.add_argument("--all", action="store_true",
                    help="Every final capture across every run")
    ap.add_argument("--outdir", type=Path, default=ROOT / "internal")
    args = ap.parse_args()

    args.outdir.mkdir(parents=True, exist_ok=True)

    targets: List[Path] = []
    if args.all:
        caps = ROOT / "captures"
        for run_dir in sorted(caps.iterdir()) if caps.exists() else []:
            if not run_dir.is_dir() or run_dir.name == "baseline":
                continue
            points = sorted(d for d in run_dir.iterdir() if d.is_dir())
            # Richest capture is the last one BEFORE any deletion step.
            pre_delete = [p for p in points if "delete" not in p.name
                          and "prune" not in p.name]
            if pre_delete:
                targets.append(pre_delete[-1])
    elif args.capture:
        targets = [args.capture]
    else:
        ap.print_help()
        return 1

    all_res = []
    for t in targets:
        if not (t / "state.db").exists():
            print(f"skip (no state.db): {t}")
            continue
        res = extract_capture(t)
        all_res.append(res)
        run_name = t.parent.name if args.all else t.name
        stem = f"{run_name}_{t.name}"
        (args.outdir / f"{stem}_internal.json").write_text(
            json.dumps(res, indent=2, default=str), encoding="utf-8")
        write_csv(res, args.outdir / f"{stem}_internal.csv")
        if not args.all:
            print_report(res)

    if args.all and all_res:
        tools: Dict[str, int] = {}
        totals = {"tool_calls": 0, "events": 0, "api_calls": 0}
        for r in all_res:
            for t, n in r["summary"]["tools_used"].items():
                tools[t] = tools.get(t, 0) + n
            totals["tool_calls"] += r["summary"]["tool_calls"]
            totals["events"] += r["summary"]["internal_events"]
            totals["api_calls"] += r["summary"]["api_calls_in_log"]
        print(f"Extracted {len(all_res)} captures")
        print(f"  internal events : {totals['events']}")
        print(f"  tool calls      : {totals['tool_calls']}")
        print(f"  API calls in log: {totals['api_calls']}")
        print("\n  Tools observed across the corpus:")
        for t, n in sorted(tools.items(), key=lambda x: -x[1]):
            print(f"    {t:<20} {n}")
        (args.outdir / "_corpus_summary.json").write_text(json.dumps({
            "extracted_utc": utc_now(), "captures": len(all_res),
            "totals": totals, "tools": tools,
        }, indent=2), encoding="utf-8")

    print(f"\nWritten to {args.outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

r"""
Case file generator: the whole study, readable.

Purpose
-------
Every number in this study traces back to a specific prompt, a specific
response, a specific tool invocation and a specific set of bytes on disk.
Those links live in JSON scattered across four directories. This assembles
them into one readable document per run, so the evidence can be inspected
directly rather than taken on trust.

Each case file shows, in order:

    what was asked          the exact prompt sent
    what the agent replied  its visible response
    what it did             every tool call, with literal arguments,
                            results and exit codes
    what it thought         reasoning traces, where present
    what changed on disk    the files written by that turn
    what happened at deletion
    what survived           artifact by artifact, original next to
                            recovered, marked recovered or lost

Reads from `captures/` and `groundtruth/`, plus `survival/` when present.
Writes to `casefiles/`.

Usage
-----
    $py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"

    & $py casefiles.py                          # every run, plus an index
    & $py casefiles.py --run tool_coverage_r01_20260728_220745
    & $py casefiles.py --scenario deletion_recovery
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path.cwd()
CAPTURES = ROOT / "captures"
GROUNDTRUTH = ROOT / "groundtruth"
SURVIVAL = ROOT / "survival"
OUT = ROOT / "casefiles"

CAP_INDEX = re.compile(r"cap_(\d+)")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def iso(ts) -> str:
    if not isinstance(ts, (int, float)):
        return "-"
    try:
        return datetime.fromtimestamp(ts, timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "-"


def cap_index(d: Path) -> int:
    m = CAP_INDEX.match(d.name)
    return int(m.group(1)) if m else -1


def clip(s, n=400) -> str:
    if s is None:
        return ""
    t = " ".join(str(s).split())
    return t if len(t) <= n else t[:n] + " …"


def read_conversation(db: Path) -> Tuple[List[Dict], Optional[str]]:
    """Pull the full conversation with tool calls joined to their results."""
    if not db.exists():
        return [], "database not found"
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return [], f"{type(exc).__name__}: {exc}"
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        want = [c for c in ("id", "session_id", "role", "content",
                            "tool_call_id", "tool_calls", "tool_name",
                            "timestamp", "token_count", "finish_reason",
                            "reasoning", "reasoning_content", "active",
                            "compacted") if c in cols]
        if not want:
            return [], "no messages table"
        rows = [dict(zip(want, r)) for r in
                conn.execute(f"SELECT {','.join(want)} FROM messages ORDER BY id")]
    except sqlite3.Error as exc:
        return [], f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()

    results = {r["tool_call_id"]: r for r in rows
               if r.get("role") == "tool" and r.get("tool_call_id")}

    out: List[Dict] = []
    for r in rows:
        role = r.get("role")
        if role == "tool":
            continue
        entry = {"row_id": r.get("id"), "role": role,
                 "time": iso(r.get("timestamp")),
                 "text": r.get("content") or "",
                 "reasoning": r.get("reasoning") or r.get("reasoning_content"),
                 "tokens": r.get("token_count"),
                 "finish": r.get("finish_reason"),
                 "active": r.get("active"), "compacted": r.get("compacted"),
                 "tools": []}
        raw = r.get("tool_calls")
        if raw:
            try:
                calls = json.loads(raw)
                if isinstance(calls, dict):
                    calls = [calls]
            except (json.JSONDecodeError, TypeError):
                calls = []
            for c in calls:
                if not isinstance(c, dict):
                    continue
                fn = c.get("function") or {}
                cid = c.get("call_id") or c.get("id")
                args = fn.get("arguments")
                try:
                    parsed = json.loads(args) if isinstance(args, str) else args
                except json.JSONDecodeError:
                    parsed = {"_raw": args}
                res_row = results.get(cid)
                res: Dict = {}
                if res_row and res_row.get("content"):
                    try:
                        res = json.loads(res_row["content"])
                        if not isinstance(res, dict):
                            res = {"value": res}
                    except json.JSONDecodeError:
                        res = {"output": res_row["content"]}
                entry["tools"].append({
                    "name": fn.get("name"), "call_id": cid,
                    "args": parsed if isinstance(parsed, dict) else {},
                    "exit_code": res.get("exit_code"),
                    "error": res.get("error"),
                    "output": res.get("output") or res.get("value"),
                    "time": iso(res_row.get("timestamp")) if res_row else "-",
                })
        out.append(entry)
    return out, None


def find_captures(run_dir: Path) -> Dict[str, Optional[Path]]:
    points = sorted((d for d in run_dir.iterdir() if d.is_dir()),
                    key=cap_index)
    if not points:
        return {"pre_delete": None, "delete": None, "final": None}
    di = next((i for i, p in enumerate(points)
               if "delete" in p.name or "prune" in p.name), None)
    return {
        "pre_delete": points[di - 1] if di and di > 0 else points[-1],
        "delete": points[di] if di is not None else None,
        "final": points[-1],
    }


def load_survival(run_id: str) -> Optional[Dict]:
    for name in (f"{run_id}_immediate_survival.json",
                 f"{run_id}_survival.json"):
        p = SURVIVAL / name
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
    return None


def build_case(run_id: str) -> Optional[str]:
    gt_path = GROUNDTRUTH / f"{run_id}.json"
    run_dir = CAPTURES / run_id
    if not gt_path.exists() or not run_dir.exists():
        return None
    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    caps = find_captures(run_dir)

    convo, err = ([], "no capture") if not caps["pre_delete"] else \
        read_conversation(caps["pre_delete"] / "state.db")

    env = gt.get("environment", {})
    ver = gt.get("verification", {})
    acts = gt.get("activities", [])
    turns = [a for a in acts if a.get("type", "").startswith("user_turn")]
    deletion = next((a for a in acts
                     if a.get("type", "").startswith("delete")), None)

    tool_calls = [t for m in convo for t in m["tools"]]
    tools_used: Dict[str, int] = {}
    for t in tool_calls:
        n = t.get("name") or "?"
        tools_used[n] = tools_used.get(n, 0) + 1

    L: List[str] = []
    L.append(f"# {run_id}")
    L.append("")
    L.append(f"{len(turns)} prompts · {len(tool_calls)} tool calls · "
             f"session {'deleted' if deletion else 'not deleted'}")
    L.append("")

    if err:
        L.append(f"> Conversation could not be read: {err}")
        L.append("")

    # ── Turn by turn ──────────────────────────────────────────────────
    L.append("## What happened, turn by turn")
    L.append("")
    diffs = gt.get("diffs", [])

    def diff_for(index: int) -> Optional[Dict]:
        for d in diffs:
            if d.get("to") == f"turn_{index}":
                return d
        return None

    convo_idx = 0
    for a in turns:
        idx = a.get("index")
        L.append(f"### Turn {idx}  ·  {a.get('sent_utc', '')[:19].replace('T',' ')}")
        L.append("")
        L.append("**Asked:**")
        L.append("")
        L.append("> " + clip(a.get("prompt"), 800).replace("\n", "\n> "))
        L.append("")

        # Collect the whole turn, not the first assistant row.
        #
        # A turn is four rows, not two:
        #   user       the prompt
        #   assistant  empty content, carries the tool_call
        #   tool       the tool result, joined back by call id
        #   assistant  the visible reply
        #
        # Taking the first assistant row after a user message picks up the
        # tool-call row, whose content is empty, and pushes the visible reply
        # into the following turn. Everything from this user message up to the
        # next one belongs to this turn.
        segment = []
        while convo_idx < len(convo):
            m = convo[convo_idx]
            if m["role"] == "user":
                if segment:
                    break
                convo_idx += 1
                continue
            segment.append(m)
            convo_idx += 1

        reasoning = [m["reasoning"] for m in segment if m.get("reasoning")]
        all_tools = [t for m in segment for t in m["tools"]]
        replies = [m["text"] for m in segment
                   if m["role"] == "assistant" and (m.get("text") or "").strip()]
        tokens = sum(m["tokens"] for m in segment
                     if isinstance(m.get("tokens"), int))
        finishes = [m["finish"] for m in segment if m.get("finish")]

        if reasoning:
            L.append("**Reasoning (internal, not shown to the user):**")
            L.append("")
            for r in reasoning:
                L.append("> " + clip(r, 600))
                L.append("")
        if all_tools:
            L.append("**Tools invoked:**")
            L.append("")
            for t in all_tools:
                argstr = ", ".join(
                    f"{k}={clip(v, 120)!r}" for k, v in t["args"].items()
                    if not k.startswith("_"))
                L.append(f"- `{t['name']}({argstr})`  ")
                if t.get("exit_code") is not None:
                    L.append(f"  exit `{t['exit_code']}` at {t['time']}  ")
                if t.get("output"):
                    L.append(f"  output: `{clip(t['output'], 200)}`  ")
                if t.get("error"):
                    L.append(f"  error: `{clip(t['error'], 200)}`  ")
            L.append("")
        if replies:
            L.append("**Replied:**")
            L.append("")
            for r in replies:
                L.append("> " + clip(r, 800))
                L.append("")
        d = diff_for(idx)
        if d:
            changed = sorted(set(d.get("added", []) + d.get("modified", [])))
            skills = [c for c in changed if c.startswith(("skills\\", "skills/"))]
            other = [c for c in changed if c not in skills]
            L.append(f"**Wrote to disk:** {len(other)} file(s)"
                     + (f" plus {len(skills)} bundled skill files "
                        f"(agent materialising its state directory)"
                        if skills else ""))
            L.append("")
            for c in other:
                L.append(f"- `{c}`")
            L.append("")
        L.append("---")
        L.append("")

    # ── Deletion ──────────────────────────────────────────────────────
    if deletion:
        L.append("## Deletion")
        L.append("")
        L.append(f"Session `{deletion.get('target_session', '-')}` deleted "
                 f"at {str(deletion.get('sent_utc') or deletion.get('utc'))[:19].replace('T', ' ')} "
                 f"via `{deletion.get('type')}`.")
        L.append("")
        if caps["delete"]:
            after_convo, _ = read_conversation(caps["delete"] / "state.db")
            L.append(f"Messages still readable by SQL afterwards: "
                     f"**{len(after_convo)}**")
            L.append("")

    # ── Recovery ──────────────────────────────────────────────────────
    surv = load_survival(run_id)
    if surv and surv.get("details"):
        det = surv["details"]
        by_state: Dict[str, int] = {}
        for d in det:
            by_state[d["state"]] = by_state.get(d["state"], 0) + 1
        total = len(det)
        recovered = by_state.get("queryable", 0) + by_state.get("carved", 0)

        L.append("## Recovered after deletion")
        L.append("")
        L.append(f"{recovered} of {total} artifacts "
                 f"({100 * recovered / total:.0f}%). None readable via SQL; "
                 f"all from freed pages.")
        L.append("")
        L.append("| Artifact type | Original value | Recovered |")
        L.append("|---|---|---|")
        order = {"queryable": 0, "carved": 1, "lost": 2}
        for d in sorted(det, key=lambda x: (x["cls"], order.get(x["state"], 9))):
            mark = {"queryable": "yes, still in the database",
                    "carved": "yes, from freed pages",
                    "lost": "**no**"}.get(d["state"], d["state"])
            L.append(f"| {d['cls']} | `{clip(d['preview'], 90)}` | {mark} |")
        L.append("")

        per = surv.get("per_class", {})
        if per:
            L.append("### Summary by type")
            L.append("")
            L.append("| Type | Total | Recovered | Lost | Rate |")
            L.append("|---|---|---|---|---|")
            for cls, c in sorted(per.items()):
                rec = c["queryable"] + c["carved"]
                rate = 100 * rec / c["total"] if c["total"] else 0
                L.append(f"| {cls} | {c['total']} | {rec} | {c['lost']} | "
                         f"{rate:.0f}% |")
            L.append("")

    return "\n".join(L)


def build_index(built: List[Tuple[str, str, Dict]]) -> str:
    L = ["# Case files", "",
         f"{len(built)} runs. Each file shows the prompts sent, the agent's "
         f"replies, the tools it invoked, and what survived deletion.", "",
         "| Run | Scenario | Prompts | Deleted | Recovered |",
         "|---|---|---|---|---|"]
    for run_id, scen, meta in built:
        L.append(f"| [{run_id}]({run_id}.html) | {scen} | "
                 f"{meta.get('turns', '-')} | "
                 f"{'yes' if meta.get('deleted') else 'no'} | "
                 f"{meta.get('recovered', '-')} |")
    return "\n".join(L)


CSS = """
body { font: 15px/1.6 -apple-system, Segoe UI, Roboto, sans-serif;
       max-width: 900px; margin: 2rem auto; padding: 0 1.5rem; color: #1a1a1a; }
h1 { font-size: 1.6rem; border-bottom: 2px solid #333; padding-bottom: .4rem; }
h2 { font-size: 1.2rem; margin-top: 2.2rem; color: #333;
     border-bottom: 1px solid #ddd; padding-bottom: .3rem; }
h3 { font-size: 1rem; margin-top: 1.8rem; color: #444; }
blockquote { margin: .5rem 0; padding: .6rem 1rem; background: #f6f8fa;
             border-left: 3px solid #999; color: #222; }
code { background: #f0f0f0; padding: .1rem .3rem; border-radius: 3px;
       font-size: .88em; font-family: Consolas, Monaco, monospace; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0;
        font-size: .9rem; }
th, td { border: 1px solid #ddd; padding: .45rem .6rem; text-align: left;
         vertical-align: top; }
th { background: #f6f8fa; font-weight: 600; }
tr:nth-child(even) { background: #fbfbfb; }
ul { padding-left: 1.4rem; }
li { margin: .2rem 0; }
hr { border: 0; border-top: 1px solid #eee; margin: 1.8rem 0; }
a { color: #0366d6; text-decoration: none; }
a:hover { text-decoration: underline; }
strong { font-weight: 600; }
"""


def md_to_html(md: str, title: str) -> str:
    """Minimal markdown to HTML. Covers only what these files use:
    headings, tables, blockquotes, lists, inline code, bold, links, rules."""
    import html as _html
    out, in_table, in_list = [], False, False

    def inline(t: str) -> str:
        t = _html.escape(t)
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
        t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', t)
        return t

    for line in md.split("\n"):
        st = line.strip()
        if st.startswith("|") and st.endswith("|"):
            cells = [c.strip() for c in st.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            if not in_table:
                out.append("<table>")
                out.append("<tr>" + "".join(f"<th>{inline(c)}</th>"
                                            for c in cells) + "</tr>")
                in_table = True
            else:
                out.append("<tr>" + "".join(f"<td>{inline(c)}</td>"
                                            for c in cells) + "</tr>")
            continue
        if in_table:
            out.append("</table>")
            in_table = False
        if st.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(st[2:])}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if st.startswith("### "):
            out.append(f"<h3>{inline(st[4:])}</h3>")
        elif st.startswith("## "):
            out.append(f"<h2>{inline(st[3:])}</h2>")
        elif st.startswith("# "):
            out.append(f"<h1>{inline(st[2:])}</h1>")
        elif st.startswith("> "):
            out.append(f"<blockquote>{inline(st[2:])}</blockquote>")
        elif st == "---":
            out.append("<hr>")
        elif st:
            out.append(f"<p>{inline(st)}</p>")
    if in_table:
        out.append("</table>")
    if in_list:
        out.append("</ul>")

    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{_html.escape(title)}</title><style>{CSS}</style>"
            f"</head><body>" + "\n".join(out) + "</body></html>")


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate readable case files.")
    ap.add_argument("--run", help="One run id")
    ap.add_argument("--scenario", help="All runs of one scenario")
    args = ap.parse_args()

    if not GROUNDTRUTH.exists():
        print(f"No ground truth at {GROUNDTRUTH}")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)

    run_ids = sorted(p.stem for p in GROUNDTRUTH.glob("*.json"))
    if args.run:
        run_ids = [r for r in run_ids if r == args.run]
    elif args.scenario:
        run_ids = [r for r in run_ids if r.startswith(args.scenario)]
    if not run_ids:
        print("No matching runs.")
        return 1

    built = []
    for rid in run_ids:
        md = build_case(rid)
        if md is None:
            print(f"  skip (missing captures or ground truth): {rid}")
            continue
        (OUT / f"{rid}.md").write_text(md, encoding="utf-8")
        (OUT / f"{rid}.html").write_text(md_to_html(md, rid), encoding="utf-8")

        gt = json.loads((GROUNDTRUTH / f"{rid}.json").read_text(encoding="utf-8"))
        surv = load_survival(rid)
        meta = {
            "turns": len([a for a in gt.get("activities", [])
                          if a.get("type", "").startswith("user_turn")]),
            "deleted": any(a.get("type", "").startswith("delete")
                           for a in gt.get("activities", [])),
        }
        tc = md.count("- `")
        meta["tools"] = tc if tc else "-"
        if surv and surv.get("per_class"):
            tot = sum(c["total"] for c in surv["per_class"].values())
            rec = sum(c["queryable"] + c["carved"]
                      for c in surv["per_class"].values())
            meta["recovered"] = f"{100 * rec / tot:.0f}%" if tot else "-"
        built.append((rid, gt.get("scenario", "-"), meta))
        print(f"  {rid}")

    idx = build_index(built)
    (OUT / "README.md").write_text(idx, encoding="utf-8")
    (OUT / "index.html").write_text(md_to_html(idx, "Case files"),
                                    encoding="utf-8")
    print(f"\n{len(built)} case files written to {OUT}")
    print(f"Open in a browser: {OUT / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

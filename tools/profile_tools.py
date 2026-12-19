#!/usr/bin/env python3
"""Time the MCP server's tools on real designs (SPEED.md).

Starts the REAL server (`athena_mcp.py serve`) over stdio, in a copy of each
`examples/` project, as a client does, and times `build`, `check`, `measure`
(each query; walls with no body), `render` (several views, a section) and
`simulate` (sweep / statics / print / mass) on it. With `AI_CAD_REQUEST_LOG`
the kernel logs every request it is sent, so each tool's wall time is split
into the time the kernel spent (FreeCAD) and the rest (our Python, the pipe,
the queue), and into how many requests, by kind.

  python3 tools/profile_tools.py                       # every example, default config
  python3 tools/profile_tools.py --label before --env AI_CAD_SPEEDUPS=0
  python3 tools/profile_tools.py --examples gearbox --json out.json
  python3 tools/profile_tools.py --parallel            # also a batch sent at once

`--summary PATH...` runs nothing: it reads timing logs
(`AI_CAD_REQUEST_LOG`, `timing.py`), Claude Code `transcript.jsonl` files, or
folders holding them (a benchmark's run folders, where `cwd/timing.jsonl`
beside a transcript gives the wait/work split), and says where the wall clock
went: our tools working, our tools waiting, or the model and everything else.

  AI_CAD_REQUEST_LOG=timing.jsonl python3 -m benchmark.experiment run ...
  python3 tools/profile_tools.py --summary /Users/Shared/athena-bench/<root>

What it does NOT do: profile inside the kernel process with cProfile (the
kernel is another program; its own time is read from the request log, and a
FreeCAD call is not split from the Python around it), and it times one run of
each call, so a figure is a sample, not a distribution. Compare configurations
within ONE invocation of the harness (`--compare`), never across invocations
on a busy machine.

`--compare` runs the same sequence under two configurations back to back and
checks that EVERY ANSWER IS IDENTICAL (the text of each reply, with timings and
file stamps masked): the rule of the speed-up work is the same answers, sooner.
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import statistics
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import timing  # noqa: E402

#: Steps, per example: (label, tool, arguments factory). `{design}` is filled in.
QUERIES = [
    ("measure walls (no body)", "measure", {"query": "wall_thickness", "args": {}}),
]


class Client:
    """The server as a subprocess, with calls in flight at the same time."""

    def __init__(self, cwd: Path, env: dict, workspace: Path):
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "athena_mcp.py"), "serve",
             "--workspace", str(workspace), "--tools", "all"], cwd=str(cwd),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env=env)
        self.n = 0
        self.replies: dict = {}
        self.cv = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "profile", "version": "0"}})

    def _read(self):
        for line in self.proc.stdout:
            message = json.loads(line)
            with self.cv:
                if "id" in message:
                    message["_at"] = time.monotonic()
                    self.replies[message["id"]] = message
                self.cv.notify_all()

    def send(self, method, params=None):
        self.n += 1
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}, "id": self.n}
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()
        return self.n

    def wait(self, msg_id, seconds=900):
        end = time.monotonic() + seconds
        with self.cv:
            while msg_id not in self.replies and time.monotonic() < end:
                self.cv.wait(0.1)
            return self.replies.get(msg_id)

    def rpc(self, method, params=None):
        return self.wait(self.send(method, params))

    def start(self, tool, **arguments):
        return self.send("tools/call", {"name": tool, "arguments": arguments})

    @staticmethod
    def text(reply) -> str:
        if reply is None:
            return "<no reply>"
        if "error" in reply:
            return reply["error"]["message"]
        return "\n".join(c.get("text", f"<{c.get('type')}>") for c in reply["result"]["content"])

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=120)
        except Exception:
            self.proc.kill()


def read_log(path: Path) -> list[dict]:
    rows = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def kernel_rows(path: Path) -> list[dict]:
    """The log's kernel requests only: the same file holds tool calls."""
    return [r for r in read_log(path) if r.get("type", "kernel") == "kernel"]


def requirements(project: Path) -> list[dict]:
    """The project's `[[requirement]]` tables as `accept` items."""
    try:
        data = tomllib.loads((project / "project.toml").read_text())
    except (OSError, ValueError):
        return []
    items = []
    for req in data.get("requirement", []):
        item = {k: v for k, v in req.items() if k not in ("design", "says")}
        items.append(item)
    return items


def mask(text: str) -> str:
    """An answer with what legitimately differs between two runs taken out:
    seconds, timestamps, hashes of times, temp folders."""
    text = re.sub(r"\d+(\.\d+)? ?s\b", "<s>", text)
    text = re.sub(r"\b20\d\d-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?\S*", "<time>", text)
    text = re.sub(r"/(?:private/)?(?:var|tmp)/[^\s,)\"']+", "<tmp>", text)
    text = re.sub(r"\(\d+ of \d+ item\(s\)[^)]*\)", "<reuse>", text)
    # which kernel had sampled a wall before (a per-process cache): provenance
    text = text.replace(', "kept": true', "")
    return text


def run_example(name: str, env_extra: dict, keep: bool, parallel: bool,
                log_root: Path) -> dict:
    src = ROOT / "examples" / name
    work = Path(tempfile.mkdtemp(prefix=f"profile-{name}-"))
    project = work / "project"
    shutil.copytree(src, project, ignore=shutil.ignore_patterns("picture.png"))
    workspace = work / "ws"
    log = log_root / f"{name}.requests.jsonl"
    log.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items()
           if k not in ("ATHENA_ARM", "AI_CAD_AUTHORING", "ATHENA_BRIEF")}
    env["AI_CAD_REQUEST_LOG"] = str(log)
    env.update(env_extra)
    designs = sorted((project / "parts").glob("*.py"))
    # the assembly or the main part: the largest file
    design = max(designs, key=lambda p: p.stat().st_size)
    rel = f"parts/{design.name}"
    client = Client(project, env, workspace)
    rows: list[dict] = []
    answers: dict = {}

    def timed(label, tool, **args):
        before = len(kernel_rows(log))
        t0 = time.monotonic()
        reply = client.wait(client.start(tool, design=rel, **args))
        seconds = time.monotonic() - t0
        reqs = kernel_rows(log)[before:]
        kernel = sum(r["s"] for r in reqs)
        kinds: dict = {}
        for r in reqs:
            key = r["kind"] + (f":{r['query']}" if r.get("query") else "")
            kinds[key] = round(kinds.get(key, 0) + r["s"], 2)
        text = client.text(reply)
        rows.append({"step": label, "tool": tool, "seconds": round(seconds, 2),
                     "kernel_seconds": round(kernel, 2), "requests": len(reqs),
                     "by_kind": kinds, "error": bool(reply and reply.get("result", {}).get("isError"))})
        answers[label] = mask(text)
        return text

    try:
        timed("build", "build")
        timed("build again (unchanged)", "build")
        items = requirements(project)
        if items:
            client.wait(client.start("accept", design=rel, items=items))
        timed("check", "check")
        timed("check again (nothing changed)", "check")
        timed("measure walls (no body)", "measure", query="wall_thickness", args={})
        timed("state", "state")
        for label, args in [("render iso", {}),
                            ("render 4 views", {"view": ["iso", "front", "top", "right"]}),
                            ("render section z", {"section": {"axis": "z"}})]:
            timed(label, "render", **args)
        timed("simulate mass", "simulate", query="mass", args={})
        timed("simulate sweep", "simulate", query="sweep", args={"time_limit_s": 120})
        timed("simulate print", "simulate", query="print", args={})
        timed("bom", "bom")
        if parallel:
            # what a model sends in one message: reads together
            before = len(kernel_rows(log))
            t0 = time.monotonic()
            ids = [client.start("measure", design=rel, query="wall_thickness", args={}),
                   client.start("render", design=rel, view=["iso", "front"]),
                   client.start("simulate", design=rel, query="mass", args={}),
                   client.start("state", design=rel),
                   client.start("check", design=rel)]
            done = [client.wait(i) for i in ids]
            rows.append({"step": "5 reads sent at once", "tool": "(batch)",
                         "seconds": round(time.monotonic() - t0, 2),
                         "kernel_seconds": round(sum(r["s"] for r in kernel_rows(log)[before:]), 2),
                         "requests": len(kernel_rows(log)) - before, "by_kind": {},
                         "error": any(d is None for d in done)})
            for label, d in zip(["batch measure", "batch render", "batch simulate",
                                 "batch state", "batch check"], done):
                answers[label] = mask(client.text(d))
        # a write followed by what is asked next, with the model's thinking time
        # in between: the case precompute is for
        text = (design).read_text()
        design.write_text(text + "\n# profile: a change\n")
        timed("build (changed file)", "build")
        time.sleep(float(env.get("PROFILE_THINK_S", "0")))
        timed("check after think", "check")
        timed("render after think", "render")
    finally:
        client.close()
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
    return {"example": name, "design": rel, "rows": rows, "answers": answers}


def table(results: list[dict], label: str) -> str:
    out = [f"### {label}", "",
           "| example | step | wall s | kernel s | requests | python+queue s |",
           "|---|---|---:|---:|---:|---:|"]
    for res in results:
        for r in res["rows"]:
            out.append(f"| {res['example']} | {r['step']} | {r['seconds']:.2f} | "
                       f"{r['kernel_seconds']:.2f} | {r['requests']} | "
                       f"{max(0.0, r['seconds'] - r['kernel_seconds']):.2f} |")
    return "\n".join(out)


# ── the summary: where the wall clock went ─────────────────────────────────

LOG_TYPES = ("call", "kernel", "start")
PREFIX = "mcp__athena__"


def _stamp(text: str) -> float:
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def _length(spans) -> float:
    return sum(b - a for a, b in spans)


def _session(name, wall, calls, background=0.0) -> dict:
    """Split one session's wall. *calls* have absolute `start`, `end` and
    `idle` (the waiting spans; None when the source cannot say)."""
    covered = timing.merge([(c["start"], c["end"]) for c in calls])
    timed = bool(calls) and all(c["idle"] is not None for c in calls)
    working = None
    if timed:
        working = _length(timing.merge(
            [span for c in calls for span in timing.subtract(
                [(c["start"], c["end"])], timing.merge(c["idle"]))]))
    tools = _length(covered)
    wall = max(wall, tools)
    return {"name": name, "wall": wall, "tools": tools, "working": working,
            "waiting": None if working is None else max(0.0, tools - working),
            "gap": wall - tools, "sum": sum(c["end"] - c["start"] for c in calls),
            "background": background, "calls": calls}


def log_sessions(path: Path, name: str, wall: float | None = None) -> list[dict]:
    """One session per server process in a timing log; with *wall* (the
    transcript's) the whole log is one session."""
    rows = [r for r in read_log(path) if r.get("type") in LOG_TYPES]
    groups: dict = {}
    for r in rows:
        groups.setdefault(0 if wall is not None else r["server"], []).append(r)
    out = []
    for n, (_, group) in enumerate(sorted(groups.items()), 1):
        calls = [{"tool": r["tool"], "query": r.get("query"), "start": r["t0"],
                  "end": r["t1"], "bytes": r.get("bytes", 0), "status": r["status"],
                  "images": r.get("images") or [], "cache": r.get("cache") or {},
                  "idle": [(r["t0"] + at, r["t0"] + at + s) for at, s in r.get("idle") or []]}
                 for r in group if r["type"] == "call"]
        if not calls:
            continue
        background = _length(timing.merge(
            [(r["t0"], r["t0"] + r["s"]) for r in group if r.get("background")]))
        own = wall if wall is not None else (max(c["end"] for c in calls)
                                             - min(c["start"] for c in calls))
        out.append(_session(name if len(groups) == 1 else f"{name}#{n}", own, calls,
                            background))
    return out


def transcript_session(path: Path, name: str) -> tuple[dict | None, float]:
    """`(session, wall)` from a Claude Code transcript; None when it called no
    tool of ours. A call runs from the message asking for it to the message
    carrying its result, so it includes the client's own handling."""
    pending: dict = {}
    calls: list = []
    stamps: list = []
    ours = False
    for event in read_log(path):
        if not event.get("timestamp"):
            continue
        at = _stamp(event["timestamp"])
        stamps.append(at)
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if event.get("type") == "assistant" and block.get("type") == "tool_use":
                ours = ours or block["name"].startswith(PREFIX)
                query = (block.get("input") or {}).get("query")
                pending[block["id"]] = (block["name"], query, at)
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                tool, query, start = pending.pop(block["tool_use_id"])
                tool = tool.removeprefix(PREFIX)
                calls.append({
                    "tool": tool, "start": start, "end": at, "idle": None, "images": [],
                    "query": (timing.query_name(query)
                              if tool in ("measure", "simulate") else None),
                    "bytes": len(json.dumps(block.get("content"))), "cache": {},
                    "status": "error" if block.get("is_error") else "ok"})
    wall = max(stamps) - min(stamps) if stamps else 0.0
    return (_session(name, wall, calls) if ours and calls else None), wall


def sessions(paths) -> list[dict]:
    out: list = []
    for root in map(Path, paths):
        files = [root] if root.is_file() else sorted(root.rglob("*.jsonl"))
        used: set = set()
        for path in files:
            if path.name != "transcript.jsonl":
                continue
            name = str(path.parent.relative_to(root)) if root.is_dir() else path.parent.name
            session, wall = transcript_session(path, name)
            logs = [p for p in (path.parent / "cwd" / "timing.jsonl",
                                path.parent / "timing.jsonl") if p.exists()]
            used.update([path, *logs])
            timed = log_sessions(logs[0], name, wall) if logs else []
            out += timed or ([session] if session else [])
        for path in files:
            if path not in used and any(r.get("type") in LOG_TYPES for r in read_log(path)[:20]):
                out += log_sessions(path, path.stem)
    return out


def _p95(values) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def summary(found: list[dict]) -> str:
    if not found:
        return "No tool calls of ours in those files."

    def share(value, wall):
        return "-" if value is None else f"{value:.1f} ({100 * value / wall:.0f}%)" if wall else "0"

    out = ["### Where the wall clock went (seconds, share of wall)", "",
           "| session | wall | tools working | tools waiting | model + client + person "
           "| calls | sum of calls | background |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    total = {k: sum(s[k] or 0 for s in found)
             for k in ("wall", "tools", "working", "waiting", "gap", "sum", "background")}
    timed = all(s["working"] is not None for s in found)

    def row(name, s, calls, split):
        working, waiting = (s["working"], s["waiting"]) if split else (None, None)
        return (f"| {name} | {s['wall']:.1f} | {share(working, s['wall'])} | "
                f"{share(waiting, s['wall'])} | {share(s['gap'], s['wall'])} | {calls} | "
                f"{s['sum']:.1f} | {s['background']:.1f} |")

    for s in found[:40]:
        out.append(row(s["name"], s, len(s["calls"]), s["working"] is not None))
    if len(found) > 40:
        out.append(f"| ({len(found) - 40} more, in the total) | | | | | | | |")
    calls = [c for s in found for c in s["calls"]]
    out.append(row(f"**all {len(found)}**", total, len(calls), timed))
    out += ["", f"At least one tool running: {share(total['tools'], total['wall'])} "
            f"(the union). Sum of call times: {total['sum']:.1f} s."]
    if len(found) > 1:
        shares = [100 * s["tools"] / s["wall"] for s in found if s["wall"]]
        out.append(f"Tools running, per session: {min(shares):.0f}% to {max(shares):.0f}%, "
                   f"median {statistics.median(shares):.0f}%.")
    if not timed:
        out.append("Working and waiting are not split where a session has no timing log.")

    groups: dict = {}
    for c in calls:
        groups.setdefault(c["tool"] + (f" {c['query']}" if c["query"] else ""), []).append(c)
    out += ["", "### By tool (seconds; waiting is summed over calls)", "",
            "| tool | calls | median | p95 | max | total | waiting | errors | KB returned "
            "| pictures |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, group in sorted(groups.items(),
                              key=lambda kv: -sum(c["end"] - c["start"] for c in kv[1])):
        times = [c["end"] - c["start"] for c in group]
        wait = ("-" if any(c["idle"] is None for c in group)
                else f"{sum(_length(c['idle']) for c in group):.1f}")
        out.append(f"| {name} | {len(group)} | {statistics.median(times):.2f} | "
                   f"{_p95(times):.2f} | {max(times):.2f} | {sum(times):.1f} | {wait} | "
                   f"{sum(c['status'] == 'error' for c in group)} | "
                   f"{sum(c['bytes'] for c in group) / 1000:.0f} | "
                   f"{sum(len(c['images']) for c in group)} |")
    out += ["", "### Five slowest calls", "", "| session | tool | seconds | waiting |",
            "|---|---|---:|---:|"]
    slow = sorted(((c["end"] - c["start"], s["name"], c) for s in found for c in s["calls"]),
                  key=lambda t: -t[0])[:5]
    for seconds, name, c in slow:
        wait = "-" if c["idle"] is None else f"{_length(c['idle']):.1f}"
        out.append(f"| {name} | {c['tool']} {c['query'] or ''} | {seconds:.1f} | {wait} |")
    answered: dict = {}
    for c in calls:
        for key, n in c["cache"].items():
            answered[key] = answered.get(key, 0) + n
    if answered:
        out += ["", "Answered without the design's own kernel doing it again: "
                + ", ".join(f"{k} {v}" for k, v in sorted(answered.items())) + "."]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--examples", nargs="*", default=["gearbox", "desk-robot-arm", "wall-bracket"])
    ap.add_argument("--label", default="run")
    ap.add_argument("--env", action="append", default=[], help="KEY=VALUE for the server")
    ap.add_argument("--think", type=float, default=0.0,
                    help="seconds of 'model thinking' between a write and the next call")
    ap.add_argument("--parallel", action="store_true", help="also send a batch of reads at once")
    ap.add_argument("--compare", metavar="KEY=VALUE", action="append", default=None,
                    help="run twice: as is, then with these env settings (the 'before')")
    ap.add_argument("--json", help="write the results here")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--summary", nargs="+", metavar="PATH",
                    help="run nothing: summarise timing logs, transcripts or run folders")
    args = ap.parse_args()
    if args.summary:
        print(summary(sessions(args.summary)))
        return 0
    log_root = Path(tempfile.mkdtemp(prefix="profile-logs-"))
    configs = [(args.label, dict(e.split("=", 1) for e in args.env))]
    if args.compare:
        configs = [("before", dict(e.split("=", 1) for e in args.compare)),
                   ("after", dict(e.split("=", 1) for e in args.env))]
    every = {}
    for label, extra in configs:
        extra = {**extra, "PROFILE_THINK_S": str(args.think)}
        every[label] = [run_example(name, extra, args.keep, args.parallel, log_root)
                        for name in args.examples]
        print(table(every[label], label), flush=True)
    if len(configs) == 2:
        bad = 0
        for a, b in zip(every["before"], every["after"]):
            for step in a["answers"]:
                if a["answers"][step] != b["answers"].get(step):
                    bad += 1
                    print(f"DIFFERENT ANSWER: {a['example']} / {step}")
        print(f"answers compared: {sum(len(r['answers']) for r in every['before'])}, "
              f"different: {bad}")
        if args.json:
            Path(args.json).write_text(json.dumps(every, indent=1))
        return 1 if bad else 0
    if args.json:
        Path(args.json).write_text(json.dumps(every, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Opt-in timing (`timing.py`), with no kernel.

`AI_CAD_REQUEST_LOG` unset: no file, the same replies. Set: exactly one line per
tool call (errors and calls sent at once included), waiting recorded apart from
work, only names, numbers and sizes in the file, and a summary
(`tools/profile_tools.py --summary`) whose three parts add up to the wall.
"""
import importlib.util
import json
import os
import re
import struct
import base64
import tempfile
import time
from pathlib import Path

from _harness import ROOT, check, report, section

import mcp_stdio
import timing

spec = importlib.util.spec_from_file_location("profile_tools", ROOT / "tools" / "profile_tools.py")
profile_tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile_tools)

TMP = Path(tempfile.mkdtemp(prefix="athena-timing-"))
SECRET = "Zebrafish_bracket"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR"
                       + struct.pack(">II", 640, 480) + b"\x08\x06\0\0\0").decode()


class Fake(mcp_stdio.StdioServer):
    def tool_list(self):
        return [{"name": n} for n in ("work", "boom", "bad", "picture", "simulate")]

    def lane_key(self, name, arguments):
        return arguments.get("lane")

    def call_tool(self, name, arguments):
        if name == "boom":
            raise RuntimeError(f"{SECRET} blew up")
        if name == "bad":
            return [mcp_stdio.text_block(SECRET)], True
        if name == "picture":
            return [{"type": "image", "data": PNG, "mimeType": "image/png"}], False
        time.sleep(arguments.get("seconds", 0.05))
        return [mcp_stdio.text_block(f"done {arguments.get('tag')}")], False


def run(calls, log):
    """Send *calls* at once through the real `serve`; the replies by id."""
    if log is None:
        os.environ.pop(timing.ENV, None)
    else:
        os.environ[timing.ENV] = str(log)
    lines = []
    for n, (name, arguments) in enumerate(calls, 1):
        lines.append(json.dumps({"jsonrpc": "2.0", "id": n, "method": "tools/call",
                                 "params": {"name": name, "arguments": arguments}}) + "\n")

    class Out:
        text = ""

        def write(self, s):
            self.text += s

        def flush(self):
            pass

    out = Out()
    Fake().serve(iter(lines), out)
    os.environ.pop(timing.ENV, None)
    return {m["id"]: m for m in map(json.loads, out.text.splitlines())}


def rows(log):
    return [json.loads(x) for x in Path(log).read_text().splitlines()]


CALLS = [
    ("work", {"lane": "a", "tag": 1, "seconds": 0.4, "program": SECRET}),
    ("work", {"lane": "a", "tag": 2, "design": f"parts/{SECRET}.py"}),
    ("work", {"lane": "b", "tag": 3}),
    ("boom", {}), ("bad", {}), ("picture", {}),
    (f"{SECRET}_tool", {}),
    ("simulate", {"query": "mass", "body": SECRET}),
    ("simulate", {"query": SECRET}),
]

section("off")
before = set(TMP.iterdir())
off = run(CALLS, None)
check("no file is written", set(TMP.iterdir()) == before)
check("no record is made", timing.begin("work") is None)

section("on")
log = TMP / "t.jsonl"
on = run(CALLS, log)
check("the replies are the same with timing on", on == off, (on, off))
got = rows(log)
check("one line per call, errors and calls at once included",
      len(got) == len(CALLS) and all(r["type"] == "call" for r in got), got)
check("each call has its own id", len({r["call"] for r in got}) == len(CALLS))
tools = sorted((r["tool"], r["status"], r["query"] or "") for r in got)
check("tool, status and query of each", tools == sorted([
    ("work", "ok", ""), ("work", "ok", ""), ("work", "ok", ""), ("boom", "error", ""),
    ("bad", "error", ""), ("picture", "ok", ""), ("unknown", "error", ""),
    ("simulate", "ok", "mass"), ("simulate", "ok", "other")]), tools)
waited = [r for r in got if r["waits"].get("lane", 0) > 0.2]
check("the call behind another in its lane says it waited", len(waited) == 1, got)
check("its waiting is apart from its work", waited and waited[0]["wait_s"] > 0.2
      and waited[0]["s"] - waited[0]["wait_s"] < 0.3, waited)
free = [r for r in got if r["tool"] == "picture"]
check("a picture's size", free[0]["images"] == [[640, 480]] and free[0]["bytes"] > 40, free)
text = log.read_text()
check("nothing a caller typed or a reply said is in the log",
      SECRET.lower() not in text.lower() and "parts/" not in text and "done " not in text, text)

section("kernel requests, designs and background work")
os.environ[timing.ENV] = str(TMP / "k.jsonl")
record = timing.begin("work")
with timing.within(record):
    now = time.monotonic()
    time.sleep(0.02)
    start = time.monotonic()
    timing.kernel_request(time.time(), start, now, kind="measure",
                          design=timing.design_number(f"mcp-1.{SECRET}"))
with timing.background("precompute"):
    timing.kernel_request(time.time(), time.monotonic(), time.monotonic(),
                          kind="measure", design=timing.design_number(f"mcp-1.{SECRET}"))
record.finish("ok", {})
os.environ.pop(timing.ENV)
a, b, c = rows(TMP / "k.jsonl")
check("a request is tied to its call, with its wait for the kernel",
      a["call"] == c["call"] and a["wait_s"] > 0.01 and c["waits"].get("kernel", 0) > 0.01, (a, c))
check("background work is labelled and belongs to no call",
      b["background"] == "precompute" and b["call"] is None and a["background"] is None, b)
check("a design is one opaque number", a["design"] == b["design"]
      and isinstance(a["design"], int) and SECRET not in (TMP / "k.jsonl").read_text())

section("the query names are the kernel's")
names = set()
for module in ("measure", "mechanics", "integrate"):
    source = (ROOT / "kernel" / "athena_kernel" / f"{module}.py").read_text()
    table = re.search(r"^QUERIES = \{(.*?)\}", source, re.S | re.M).group(1)
    names |= set(re.findall(r'"(\w+)":', table))
check("tables were read", len(names) > 25, names)
check("every kernel query may be named", names <= timing.QUERIES, names - timing.QUERIES)

section("the summary")


def call(tool, t0, t1, idle=(), server=1):
    return {"type": "call", "server": server, "call": 1, "tool": tool, "query": None,
            "t0": t0, "t1": t1, "s": t1 - t0, "idle": [list(i) for i in idle],
            "status": "ok", "bytes": 1000, "images": [], "cache": {}}


made = TMP / "made.jsonl"
made.write_text("".join(json.dumps(r) + "\n" for r in [
    call("build", 100.0, 110.0),
    call("check", 105.0, 120.0, [(0.0, 5.0)]),     # waits while build works
    call("render", 130.0, 140.0, [(0.0, 4.0)]),    # waits with nothing working
    {"type": "kernel", "server": 1, "t0": 141.0, "s": 2.0, "background": "precompute"},
]))
one = profile_tools.sessions([made])[0]
check("wall, the union and the plain sum", (one["wall"], one["tools"], one["sum"])
      == (40.0, 30.0, 35.0), one)
check("working, waiting and the rest add up to the wall",
      (one["working"], one["waiting"], one["gap"]) == (26.0, 4.0, 10.0), one)
check("background time is its own", one["background"] == 2.0, one)
table = profile_tools.summary([one])
check("the table names the gap and the slowest call",
      "model + client + person" in table and "| made | check  | 15.0 | 5.0 |" in table, table)

run_dir = TMP / "root" / "brief" / "r1"
(run_dir / "cwd").mkdir(parents=True)


def event(kind, second, block):
    return {"type": kind, "timestamp": f"2026-01-01T00:00:{second:02d}Z",
            "message": {"content": [block]}}


(run_dir / "transcript.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
    event("user", 0, {"type": "text", "text": "a box"}),
    event("assistant", 5, {"type": "tool_use", "id": "x", "name": "mcp__athena__measure",
                           "input": {"query": "section"}}),
    event("user", 15, {"type": "tool_result", "tool_use_id": "x", "content": "12 mm"}),
    event("assistant", 20, {"type": "text", "text": "done"}),
]))
(one,) = profile_tools.sessions([TMP / "root"])
check("a transcript alone: the union and the gap, no split", (one["wall"], one["tools"],
      one["gap"], one["working"]) == (20.0, 10.0, 10.0, None), one)
base = 1767225600.0                                  # 2026-01-01T00:00:00Z
(run_dir / "cwd" / "timing.jsonl").write_text(
    json.dumps(call("measure", base + 6, base + 14, [(0.0, 3.0)])) + "\n")
(one,) = profile_tools.sessions([TMP / "root"])
check("with its log: the transcript's wall, the log's split",
      (one["wall"], one["working"], one["waiting"], one["gap"]) == (20.0, 5.0, 3.0, 12.0), one)

raise SystemExit(report(min_checks=20))

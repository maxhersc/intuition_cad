"""Timing through the REAL server and kernel (`timing.py`).

The same calls with `AI_CAD_REQUEST_LOG` unset and set answer the same; the log
ties each kernel request to its call or labels it background, records calls
sent at once, and holds no design, body, path or program text.
SKIPS when no kernel is installed.
"""
import importlib.util
import os
import shutil
import tempfile
import time
from pathlib import Path

from _harness import ROOT, check, report, section

import kernel_client

if kernel_client.find_kernel() is None:
    print("SKIP  no CAD kernel installed — " + kernel_client.install_hint())
    raise SystemExit(0)

spec = importlib.util.spec_from_file_location("profile_tools", ROOT / "tools" / "profile_tools.py")
profile_tools = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile_tools)

TMP = Path(tempfile.mkdtemp(prefix="athena-timing-real-"))
PROGRAM = '''
P = {"zebrawidth": 30}
add_body("Zebrafish", Part.makeBox(P["zebrawidth"], 20, 5))
add_body("Quokka", Part.makeCylinder(3, 20, V(10, 10, 5)))
'''


def session(name, log):
    project = TMP / name / "project"
    (project / "parts").mkdir(parents=True)
    (project / "parts" / "okapi.py").write_text(PROGRAM)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("AI_CAD_") and k not in ("ATHENA_ARM", "ATHENA_BRIEF")}
    env["AI_CAD_PRECOMPUTE_DELAY_S"] = "0.1"
    if log:
        env["AI_CAD_REQUEST_LOG"] = str(log)
    client = profile_tools.Client(project, env, TMP / name / "ws")
    answers, sent = [], 0

    def call(tool, **args):
        return client.start(tool, design="parts/okapi.py", **args)

    try:
        answers.append(client.text(client.wait(call("build"))))
        time.sleep(4)                                   # a head start runs
        ids = [call("measure", query="wall_thickness", args={}), call("render"),
               call("state"), call("check"),
               call("measure", query="distance", args={"a": "Zebrafish", "b": "Quokka"}),
               call("simulate", query="mass", args={})]
        answers += [client.text(client.wait(i)) for i in ids]
        answers.append(client.text(client.wait(call("measure", query="Zebrafish"))))
        sent = 1 + len(ids) + 1
    finally:
        client.close()
    return [profile_tools.mask(a) for a in answers], sent


log = TMP / "on.jsonl"
off, _ = session("off", None)
on, sent = session("on", log)
section("same answers")
check("the replies are the same with timing on", off == on,
      [(a[:200], b[:200]) for a, b in zip(off, on) if a != b])
check("nothing was written with it off", not list((TMP / "off").rglob("*.jsonl"))
      or all("call" not in p.read_text() for p in (TMP / "off").rglob("timing*.jsonl")))

section("the log")
rows = profile_tools.read_log(log)
calls = [r for r in rows if r["type"] == "call"]
kernel = [r for r in rows if r["type"] == "kernel"]
check("one line per call", len(calls) == sent and len({r["call"] for r in calls}) == sent,
      [(r["tool"], r["call"]) for r in calls])
check("a picture's size is there", [r["images"] for r in calls if r["tool"] == "render"]
      [0][0][0] > 100)
ids = {r["call"] for r in calls}
check("every kernel request has a call or a background label",
      kernel and all((r["call"] in ids) != bool(r["background"]) for r in kernel),
      [r for r in kernel if (r["call"] in ids) == bool(r["background"])][:5])
check("the head start is background, not a call's",
      any(r["background"] == "precompute" for r in kernel), {r["background"] for r in kernel})
text = log.read_text().lower()
check("no design, body, parameter, path or program text",
      not any(w in text for w in ("zebra", "quokka", "okapi", "parts/", str(TMP).lower(),
                                  "makebox", "mcp-")), text[:2000])
found = profile_tools.sessions([log])
check("the summary splits it", len(found) == 1 and found[0]["working"] > 0, found)

shutil.rmtree(TMP, ignore_errors=True)
raise SystemExit(report(min_checks=8))

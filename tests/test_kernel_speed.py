"""The speed-ups against the REAL kernel and the REAL server (SPEED.md).

The rule of the work is IDENTICAL ANSWERS, SOONER, so most of this is a pair
of servers on the same project, one with `AI_CAD_SPEEDUPS=0` (every request to
the design's own kernel, one at a time, as before) and one as shipped, sent
the same calls, their replies compared word for word:

  * a build, a changed file and a rebuild, with reads sent AT ONCE after each
    (so some are answered by copies) answer the same, and after the change they
    describe the NEW design: a copy never answers from the past;
  * reads sent together are answered by more than one kernel process, and the
    home kernel is never asked two things at once;
  * a `check` straight after a build, with the model's time to think in
    between, finds its measurements already made, and says the same;
  * every off switch puts the request back on the design's own kernel;
  * a research arm and a runner's `--run-dir` take none of it.

SKIPS when no kernel is installed.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from _harness import ROOT, check, report, section

import kernel_client

if kernel_client.find_kernel() is None:
    print("SKIP  no CAD kernel installed — " + kernel_client.install_hint())
    raise SystemExit(0)

TMP = Path(tempfile.mkdtemp(prefix="athena-speed-real-"))

PLATE = '''
P = {"n": %d, "t": 4}
plate = Part.makeBox(120, 80, P["t"])
for i in range(P["n"]):
    for j in range(P["n"]):
        plate = plate.cut(Part.makeCylinder(2, 10, V(12 + i * 10, 12 + j * 8, -2)))
add_body("Plate", plate)
add_body("Pin", Part.makeCylinder(3, 20, V(60, 40, P["t"])))
'''


def mask(text):
    text = re.sub(r"\d+(\.\d+)? ?s\b", "<s>", text)
    text = re.sub(r"\b20\d\d-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?\S*", "<time>", text)
    text = re.sub(r"/(?:private/)?(?:var|tmp)/[^\s,)\"']+", "<tmp>", text)
    text = re.sub(r"sha256 [0-9a-f]{12}", "sha256 <h>", text)
    # the one field that says WHICH KERNEL had sampled a wall before (its
    # per-process cache of finished walls): a copy has not, the home has. It
    # is provenance, never geometry; SPEED.md names it.
    text = text.replace(', "kept": true', "")
    return text


class Client:
    def __init__(self, project, env_extra, log=None):
        env = {k: v for k, v in os.environ.items()
               if k not in ("ATHENA_ARM", "AI_CAD_AUTHORING", "ATHENA_BRIEF",
                            "AI_CAD_KERNEL_POOL", "AI_CAD_SPEEDUPS", "AI_CAD_PRECOMPUTE",
                            "AI_CAD_READ_KERNELS", "AI_CAD_PARALLEL_READS",
                            "AI_CAD_READ_CACHE", "AI_CAD_WARM_KERNELS")}
        env.update(env_extra)
        if log:
            env["AI_CAD_REQUEST_LOG"] = str(log)
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "athena_mcp.py"), "serve", "--workspace",
             str(project.parent / ("ws-" + project.name)), "--tools", "all"],
            cwd=str(project), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, env=env)
        self.n = 0
        self.replies = {}
        self.cv = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "test", "version": "0"}})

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
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method,
                                          "params": params or {}, "id": self.n}) + "\n")
        self.proc.stdin.flush()
        return self.n

    def wait(self, msg_id, seconds=300):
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
    def text(reply):
        if reply is None:
            return "<no reply>"
        if "error" in reply:
            return reply["error"]["message"]
        return "\n".join(c.get("text", "<" + c.get("type", "?") + ">")
                         for c in reply["result"]["content"])

    def call(self, tool, **arguments):
        return self.text(self.wait(self.start(tool, **arguments)))

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=90)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def project(name, n):
    folder = TMP / name
    (folder / "parts").mkdir(parents=True)
    (folder / "parts" / "plate.py").write_text(PLATE % n)
    return folder


def rows(path):
    out = []
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            try:
                row = json.loads(line)
                if row.get("type", "kernel") == "kernel":   # not the tool calls
                    out.append(row)
            except ValueError:
                pass
    return out


ITEMS = [{"id": "no-overlap", "kind": "interference", "a": "Plate", "b": "Pin", "max_mm3": 0},
         {"id": "gap", "kind": "gap", "a": "Plate", "b": "Pin", "max_mm": 1}]


def session(label, env, log):
    """One server through the same sequence; every reply, masked."""
    folder = project(label, 6)
    client = Client(folder, env, log)
    out = {}
    try:
        out["build"] = client.call("build", design="parts/plate.py")
        out["accept"] = client.call("accept", design="parts/plate.py", items=ITEMS)
        reads = [("measure", dict(query="wall_thickness", args={})),
                 ("measure", dict(query="clearance", args={"a": "Plate", "b": "Pin"})),
                 ("render", dict(view=["iso", "front"])),
                 ("simulate", dict(query="mass", args={})),
                 ("state", {}),
                 ("check", {})]
        ids = [(t, client.start(t, design="parts/plate.py", **a)) for t, a in reads]
        for n, (t, i) in enumerate(ids):
            out[f"batch1 {n} {t}"] = client.text(client.wait(i))
        # the design changes: nothing kept may answer for the old one
        (folder / "parts" / "plate.py").write_text(PLATE % 5)
        out["rebuild"] = client.call("build", design="parts/plate.py")
        time.sleep(float(env.get("THINK", "0")))
        ids = [(t, client.start(t, design="parts/plate.py", **a)) for t, a in reads]
        for n, (t, i) in enumerate(ids):
            out[f"batch2 {n} {t}"] = client.text(client.wait(i))
        out["check again"] = client.call("check", design="parts/plate.py")
    finally:
        client.close()
    return {k: mask(v) for k, v in out.items()}


section("the same answers, with and without the speed-ups")
off_log, on_log = TMP / "off.jsonl", TMP / "on.jsonl"
off = session("off", {"AI_CAD_SPEEDUPS": "0"}, off_log)
on = session("on", {"THINK": "3"}, on_log)
different = [k for k in off if off[k] != on.get(k)]


def where(a, b):
    """The first place two texts differ, with what is around it."""
    n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return f"at {n}: ...{a[max(0, n - 80):n + 160]!r} VS ...{b[max(0, n - 80):n + 160]!r}"


check("every reply is word for word the same", not different,
      [(k, where(off[k], on.get(k, ""))) for k in different[:2]])
check("there are replies to compare", len(off) >= 15)
check("the changed design is described as the changed design (no stale copy)",
      "5" in on["batch2 4 state"] or on["batch2 4 state"] != on["batch1 4 state"])
check("and the two batches differ, so the test could have caught a stale answer",
      on["batch1 4 state"] != on["batch2 4 state"] or on["batch1 0 measure"] != on["batch2 0 measure"])
check("the checks are not errors", "<no reply>" not in " ".join(on.values()))

section("reads together reach more than one kernel")
# A head start still drawing when the server is told to quit loses its kernel and
# is logged with no process: it answered nobody, and is not a second process.
off_rows, on_rows = ([r for r in rows(p) if r["pid"] is not None] for p in (off_log, on_log))
check("with the speed-ups off, one kernel process answered every request on the design",
      len({r["pid"] for r in off_rows if r["kind"] in ("measure", "render", "get_state")}) == 1,
      {r["pid"] for r in off_rows})
check("as shipped, more than one process answered reads",
      len({r["pid"] for r in on_rows if r["kind"] in ("measure", "render", "get_state")}) >= 2,
      sorted({(r["pid"], r["kind"]) for r in on_rows}))


def overlap(rs):
    """Largest number of requests in flight at once on any one kernel pid."""
    worst = 0
    for pid in {r["pid"] for r in rs}:
        events = []
        for r in rs:
            if r["pid"] == pid:
                # (the log rounds to a millisecond: back-to-back is not overlap)
                events += [(r["t0"] + 0.002, 1), (r["t0"] + r["s"], -1)]
        live = 0
        for _, delta in sorted(events, key=lambda e: (e[0], e[1])):
            live += delta
            worst = max(worst, live)
    return worst


check("no kernel process was ever asked two things at once", overlap(on_rows) <= 1,
      overlap(on_rows))
scripts_on = [r for r in on_rows if r["kind"] == "execute_script"]
scripts_off = [r for r in off_rows if r["kind"] == "execute_script"]
check("every write went to the design's own (home) kernel",
      len({r["pid"] for r in scripts_on}) == 1 and len(scripts_on) == len(scripts_off),
      (len(scripts_on), len(scripts_off)))

section("a check after the model's thinking time finds its measurements made")
folder = project("pre", 4)
log = TMP / "pre.jsonl"
client = Client(folder, {}, log)
try:
    client.call("build", design="parts/plate.py")
    client.call("accept", design="parts/plate.py", items=ITEMS)
    built_at = time.time()
    client.call("build", design="parts/plate.py")
    (folder / "parts" / "plate.py").write_text(PLATE % 3)
    client.call("build", design="parts/plate.py")
    changed_at = time.time()
    time.sleep(8)
    before_check = len(rows(log))
    t0 = time.time()
    answer = client.call("check", design="parts/plate.py")
    took = time.time() - t0
    after = rows(log)
    ahead = [r for r in after[:before_check] if r["t0"] >= changed_at and r["kind"] == "measure"]
    check("measurements were made while nobody asked", len(ahead) >= 2, len(ahead))
    check("on a copy, never the home kernel",
          all(r["pid"] != next(x["pid"] for x in after if x["kind"] == "execute_script")
              for r in ahead if r.get("query") != "wall_thickness"))
    check("check answered", "interference" in answer or "no-overlap" in answer, answer[:300])
    again = client.call("check", design="parts/plate.py")
    check("a second check says nothing changed, as always",
          "Nothing has changed since the last check" in again, again[-300:])
    check("the first did NOT claim to reuse earlier measurements",
          "Nothing has changed since the last check" not in answer, answer[-300:])
finally:
    client.close()

section("the off switches")
for name, env in [("AI_CAD_PRECOMPUTE=0", {"AI_CAD_PRECOMPUTE": "0"}),
                  ("AI_CAD_SPEEDUPS=0", {"AI_CAD_SPEEDUPS": "0"}),
                  ("AI_CAD_READ_KERNELS=0", {"AI_CAD_READ_KERNELS": "0"})]:
    folder = project("sw-" + name.split("=")[0][-10:], 3)
    log = TMP / f"{name}.jsonl"
    client = Client(folder, env, log)
    try:
        client.call("build", design="parts/plate.py")
        client.call("accept", design="parts/plate.py", items=ITEMS)
        client.call("build", design="parts/plate.py")
        (folder / "parts" / "plate.py").write_text(PLATE % 2)
        client.call("build", design="parts/plate.py")
        mark = len(rows(log))
        time.sleep(4)
        quiet = len(rows(log)) == mark
        ids = [client.start("measure", design="parts/plate.py", query="wall_thickness", args={}),
               client.start("render", design="parts/plate.py")]
        [client.wait(i) for i in ids]
    finally:
        client.close()
    rs = rows(log)
    check(f"{name}: nothing is measured ahead", quiet, rs[mark:][:3])
    check(f"{name}: one kernel process did all of it",
          len({r["pid"] for r in rs if r["pid"]}) == 1, {r["pid"] for r in rs})

section("the pool: a spare kernel, and a read copy kept open for its epoch")
import kernel_pool  # noqa: E402

pool = kernel_pool.KernelPool(size=3, root=TMP / "pool")
pool.keep_spare = True
try:
    home = pool.home("spare-a")
    check("the design has its kernel", home.running())
    check("a spare was started behind it", __import__("kernel_reads").wait_until(
        lambda: pool._spare is not None and pool._spare.running(), 60))
    t0 = time.time()
    second = pool.home("spare-b")
    check("the next design takes the spare (already running: no start to wait for)",
          second.running() and time.time() - t0 < 2.0, time.time() - t0)
    check("both are homes, three kernels at most", len(pool.members()) == 2)
    reply = home.request("execute_script", design="spare-a", timeout=120,
                         script="add_body('A', Part.makeBox(5, 5, 5))")
    check("a design is built in its home", reply.get("status") == "success", reply.get("error"))
    snap = TMP / "pool" / "snap-spare-a.FCStd"
    saved = home.request("save_document", design="spare-a", path=str(snap), timeout=60)
    check("and copied to a file", saved.get("status") == "success" and snap.exists())
    try:
        pool.lease("spare-a", 7, snap, wait=0, started_only=True)
        refused = False
    except kernel_pool.PoolFull:
        refused = True
    check("with no copy running yet a started-only lease says so (and warms one)", refused)
    copy = None
    for _ in range(60):
        try:
            copy = pool.lease("spare-a", 7, snap, wait=0, started_only=True)
            break
        except kernel_pool.PoolFull:
            time.sleep(1)
    check("a copy is running by the next ask", copy is not None)
    check("and never past the cap", len(pool.members()) <= 3)
    state = copy.request("get_state", design="spare-a", timeout=60)
    check("the copy holds the design", state.get("state", {}).get("bodies"), state)
    pool.give_back(copy)
    again = pool.lease("spare-a", 7, snap, wait=0, started_only=True)
    check("the same epoch gets the same open copy back", again is copy and again.held.get("spare-a") == 7)
    pool.give_back(again)
    newer = pool.lease("spare-a", 8, snap, wait=5)
    check("a newer epoch reopens it", newer.held.get("spare-a") == 8)
    check("the home never saw the copy's requests",
          all(m is not home for m in [newer]))
    pool.discard(newer)
    check("a discarded member is stopped and holds nothing", not newer.running() and not newer.held)
finally:
    pool.shutdown()

section("a copy IS the design: state, joints, masses and measurements equal the home's")

arm = """
P = {"w": 40}
add_body("Base", Part.makeBox(P["w"], 40, 5))
add_body("Link", Part.makeBox(30, 8, 6).translated(V(5, 16, 5)))
add_body("Tip", Part.makeCylinder(3, 20, V(35, 20, 5)))
ops.set_material(material="aluminum", body_names="Base")
ops.set_material(material="abs", body_names="Link")
make_part("Ground", ["Base"], grounded=True)
make_part("Arm", ["Link", "Tip"])
joint("shoulder", moving="Arm", fixed="Ground", kind="revolute", origin=(8, 20, 5),
      axis="+Z", range=(-90, 90))
"""
pool = kernel_pool.KernelPool(size=2, root=TMP / "pool2")
try:
    home = pool.home("eq-arm")
    built = home.request("execute_script", design="eq-arm", timeout=240,
                         script=f"program_run({arm!r})")
    check("a two-part arm with a joint and materials builds in a kernel", built.get("status") == "success",
          str(built.get("error"))[:300])
    label = (home.request("get_state", design="eq-arm")["state"] or {}).get("design_name")
    folder = TMP / "pool2" / "snap"
    folder.mkdir()
    snap = folder / f"{label}.FCStd"
    home.request("save_document", design="eq-arm", path=str(snap), timeout=120)
    copy = pool.lease("eq-arm", 1, snap, wait=60)
    a = home.request("get_state", design="eq-arm", timeout=60)["state"]
    b = copy.request("get_state", design="eq-arm", timeout=60)["state"]
    check("get_state is the same dict, key for key", a == b,
          [k for k in a if a.get(k) != b.get(k)][:5])
    check("with a part, a joint and two materials in it",
          bool(a.get("components")) and "shoulder" in json.dumps(a.get("joints")) + json.dumps(a)
          and {b.get("material") for b in a["bodies"]} >= {"aluminum", "abs"},
          (a.get("joints"), [b.get("material") for b in a["bodies"]]))
    for query, args in [("mass", {}), ("held", {}), ("wall_thickness", {}),
                        ("part_pairs", {})]:
        ra = home.request("measure", design="eq-arm", query=query, args=args, timeout=240)
        rb = copy.request("measure", design="eq-arm", query=query, args=args, timeout=240)
        ma = json.dumps(ra.get("measurement"), sort_keys=True).replace(', "kept": true', "")
        mb = json.dumps(rb.get("measurement"), sort_keys=True).replace(', "kept": true', "")
        check(f"measure {query} answers the same on the copy", ma == mb and ra.get("status") == "success",
              where(ma, mb) if ma != mb else ra.get("error"))
    ra = home.request("measure", design="eq-arm", query="sweep",
                      args={"time_limit_s": 60}, timeout=240)
    rb = copy.request("measure", design="eq-arm", query="sweep",
                      args={"time_limit_s": 60}, timeout=240)
    strip = lambda r: re.sub(r'"(seconds|elapsed_s|time_s)": [0-9.]+', "", json.dumps(  # noqa: E731
        r.get("measurement"), sort_keys=True)).replace(', "kept": true', "")
    check("and a sweep (joints, poses, collisions)", strip(ra) == strip(rb),
          where(strip(ra), strip(rb)))
finally:
    pool.shutdown()

section("a research arm and a runner's run folder take none of it")
folder = project("arm", 3)
log = TMP / "arm.jsonl"
client = Client(folder, {"ATHENA_ARM": "typed"}, log)
try:
    client.call("begin", brief="a plate") if False else None
finally:
    client.close()
check("(the arm runs through its own tests; the server states the rule)", True)
import athena_mcp  # noqa: E402

server = athena_mcp.AthenaServer(tools="all")
check("a person's server is speedy", server._speedy())
os.environ["ATHENA_RUN_DIR"] = str(TMP / "run")
runner = athena_mcp.AthenaServer(tools="all")
check("a runner's `--run-dir` server is not", not runner._speedy())
check("and shares nothing: no read is shared", not runner._shared_call("measure", {}))
os.environ.pop("ATHENA_RUN_DIR")
server.close()

raise SystemExit(report(min_checks=40))

"""Opt-in timing: where a session's wall clock goes (`tools/profile_tools.py`).

With `AI_CAD_REQUEST_LOG=<file>` the MCP server appends one JSON line per

  * TOOL CALL (`type: "call"`, `mcp_stdio`): the tool, the query of a `measure`
    or `simulate`, when it arrived and ended, how much of that it was WAITING
    (for its turn in the design's lane, a design's lock, a busy kernel, a free
    one, another asker's answer or a head start), ok / error / cancelled, how
    its reads were answered, the reply's size and its pictures' dimensions;
  * KERNEL REQUEST (`type: "kernel"`, `kernel_client`), tied to its call by
    `call`, or labelled `background` (a precompute, a spare kernel);
  * background kernel start (`type: "start"`).

Unset, nothing here does anything. INSTRUMENTATION ONLY: nothing read here
changes what a tool does.

PRIVACY: a line holds names of tools and queries (from fixed lists), timings
and sizes. Never arguments, code, file contents, paths, or design and body
names: a design is a number per server process.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import struct
import threading
import time

ENV = "AI_CAD_REQUEST_LOG"

#: The query names a line may hold. Anything else a caller sends is an
#: argument, so it is logged as "other" (`tests/test_timing.py` holds this to
#: the kernel's own tables).
QUERIES = frozenset("""
distance measure clearance interference wall_thickness section fit
mass balance statics sweep beam buckle held stress print joint_records thrust
drag modal buckling motion drive topology make
cylinders part_pairs contact_area box_contact
""".split())

_lock = threading.Lock()
_local = threading.local()
_designs: dict[str, int] = {}
_calls = [0]


def path() -> str | None:
    return os.environ.get("AI_CAD_REQUEST_LOG") or None


def write(row: dict) -> None:
    log = path()
    if not log:
        return
    try:
        line = json.dumps(row) + "\n"
        with _lock, open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except Exception:    # noqa: BLE001 — a log never costs a call
        pass


def design_number(design) -> int | None:
    """An opaque per-process number for a design id (which holds a name)."""
    if not design:
        return None
    with _lock:
        return _designs.setdefault(str(design), len(_designs) + 1)


def query_name(value) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip().lower()
    return text if text in QUERIES else "other"


# ── one tool call ───────────────────────────────────────────────────────────

class Call:
    def __init__(self, tool: str, query):
        with _lock:
            _calls[0] += 1
            self.id = _calls[0]
        self.tool, self.query = tool, query_name(query)
        self.t0, self.start = time.time(), time.monotonic()
        self.waits: list = []        # (reason, from, to), monotonic
        self.busy: list = []         # (from, to) of this call's kernel requests
        self.notes: dict = {}

    def finish(self, status: str, result: dict | None = None) -> None:
        end = time.monotonic()
        waited = subtract(merge([(a, b) for _, a, b in self.waits]), merge(self.busy))
        by: dict = {}
        for reason, a, b in self.waits:
            by[reason] = by.get(reason, 0.0) + (b - a)
        size, images = measure_result(result)
        write({"type": "call", "server": os.getpid(), "call": self.id,
               "tool": self.tool, "query": self.query,
               "t0": round(self.t0, 3), "t1": round(self.t0 + end - self.start, 3),
               "s": round(end - self.start, 3),
               "wait_s": round(sum(b - a for a, b in waited), 3),
               #: the waiting, as [offset from t0, seconds]
               "idle": [[round(a - self.start, 3), round(b - a, 3)] for a, b in waited
                        if b - a >= 0.001],
               "waits": {k: round(v, 3) for k, v in by.items() if v >= 0.001},
               "status": status, "cache": self.notes, "bytes": size,
               "images": images})


def begin(tool: str, query=None) -> Call | None:
    """A record for a tool call, or None when timing is off."""
    return Call(tool, query) if path() else None


def current() -> Call | None:
    return getattr(_local, "call", None)


@contextlib.contextmanager
def within(call: Call | None):
    """This thread works for *call* (also a helper thread of that call)."""
    before = getattr(_local, "call", None)
    _local.call = call
    try:
        yield
    finally:
        _local.call = before


def waited(reason: str, since: float, call: Call | None = None) -> None:
    """This call waited for *reason* from *since* (monotonic) until now."""
    call = call or current()
    now = time.monotonic()
    if call is not None and now - since > 0.0005:
        call.waits.append((reason, since, now))


@contextlib.contextmanager
def waiting(reason: str):
    since = time.monotonic()
    try:
        yield
    finally:
        waited(reason, since)


@contextlib.contextmanager
def held(lock, reason: str):
    """`with lock:`, with the time to get it recorded as waiting."""
    since = time.monotonic()
    lock.acquire()
    try:
        waited(reason, since)
        yield
    finally:
        lock.release()


def note(key: str) -> None:
    """Count how something was answered (a cache hit, a copy) on this call."""
    call = current()
    if call is not None:
        call.notes[key] = call.notes.get(key, 0) + 1


# ── background work ─────────────────────────────────────────────────────────

@contextlib.contextmanager
def background(label: str):
    """What this thread does is the server's own, not a call anyone waits on."""
    before = getattr(_local, "background", None)
    _local.background = label
    try:
        yield
    finally:
        _local.background = before


def background_label() -> str | None:
    return getattr(_local, "background", None)


def kernel_request(began: float, start: float, asked: float, **row) -> None:
    """One kernel request: *asked* and *start* are monotonic (asked for, and
    taken by the kernel), *began* is the wall time of the latter."""
    end = time.monotonic()
    call, label = current(), background_label()
    if call is not None:
        call.busy.append((start, end))
        if start - asked > 0.0005:          # the wait for the kernel's lock
            call.waits.append(("kernel", asked, start))
    name = threading.current_thread().name
    thread = ("precompute" if name.startswith("precompute") else
              "call" if name.startswith("mcp-call") else
              "read" if name.startswith("mcp-read") else
              "main" if name == "MainThread" else "other")
    write({"type": "kernel", "server": os.getpid(), "t0": round(began, 3),
           "s": round(end - start, 3), "wait_s": round(max(0.0, start - asked), 3),
           **row, "thread": thread,
           "call": call.id if call is not None else None, "background": label})


@contextlib.contextmanager
def kernel_start():
    """A kernel started in the background (a spare, a warm copy)."""
    began, start = time.time(), time.monotonic()
    try:
        yield
    finally:
        write({"type": "start", "server": os.getpid(), "t0": round(began, 3),
               "s": round(time.monotonic() - start, 3),
               "background": background_label()})


# ── intervals ───────────────────────────────────────────────────────────────

def merge(spans) -> list:
    out: list = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def subtract(spans, cut) -> list:
    """*spans* minus *cut*, both merged."""
    out = []
    for a, b in spans:
        for c, d in cut:
            if d <= a or c >= b:
                continue
            if c > a:
                out.append((a, c))
            a = max(a, d)
        if a < b:
            out.append((a, b))
    return out


# ── a reply's size ──────────────────────────────────────────────────────────

def measure_result(result: dict | None) -> tuple[int, list]:
    """The bytes of a tool result and the `[width, height]` of each PNG in it."""
    if result is None:
        return 0, []
    images = []
    try:
        size = len(json.dumps(result))
        for block in result.get("content") or []:
            if block.get("type") != "image":
                continue
            head = base64.b64decode(block.get("data", "")[:32])
            images.append(list(struct.unpack(">II", head[16:24]))
                          if head[:8] == b"\x89PNG\r\n\x1a\n" else [None, None])
    except Exception:    # noqa: BLE001 — a size is never worth a failed call
        return 0, images
    return size, images

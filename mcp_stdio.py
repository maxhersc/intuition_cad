"""MCP over stdio, written against the protocol directly (no `mcp` package).

JSON-RPC 2.0, one message per line: `initialize`, `ping`, `tools/list` and
`tools/call` are all a tool server needs, and the official package would be a
new dependency for about a hundred lines. Shared by condition K's bare-kernel
server (`benchmark/kernel_mcp.py`) and Intuition CAD's own (`athena_mcp.py`).

A subclass supplies `SERVER` (name, version), `tool_list()` (the MCP tool
dicts: name, description, inputSchema, annotations) and
`call_tool(name, arguments)`, which returns `(content_blocks, is_error)`, and
may override `close()`.

CONCURRENCY (ENGINEERING_MCP.md section 6; measured in `research/mcp_probe/`):
Claude Code's subagents call one server at once on the shared connection, and
its own session's parallel calls overlap for tools that carry
`annotations.readOnlyHint`. So `serve` answers `tools/call` concurrently:

  * `initialize`, `ping` and `tools/list` are answered at once, in the reader.
  * each `tools/call` runs on a thread of its own, and its reply is written
    under ONE lock, so two replies can never interleave on the line.
  * a call has a LANE (`lane_key(name, arguments)`): calls in one lane run one
    at a time, in the order they ARRIVED (tickets are taken by the reader,
    not by whichever thread wakes first); calls in different lanes run at
    once. `None` is no lane: that call runs freely. The default lane is one
    for every call, so a subclass that says nothing is as serial as before.
  * `CONCURRENT = False` is the old behaviour exactly (one message at a time,
    in the reader): the bare-kernel server of condition K keeps it, because
    its handlers hold one kernel and a flag and are not written for threads.
  * `params._meta.progressToken` on a call lets the tool say how it is getting
    on: `progress(message, done=, total=)` sends `notifications/progress`
    (nothing is sent without a token, so a client that never asked sees none).
  * `notifications/cancelled` for a call that has not started: it never runs
    and gets no reply. For one that is running: its `cancelled()` flag is set,
    the tool stops WAITING at its next checkpoint (`athena_mcp` makes every
    wait on the CAD kernel one), and the reply is dropped. Work already handed
    to another process is NOT undone.

STDOUT BELONGS TO THE PROTOCOL; anything else goes to stderr (`main_stdio`
points fd 1 at stderr before anything can print).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

import timing

PROTOCOL_VERSION = "2025-06-18"

#: Seconds between two heartbeats of a call that is still waiting (`beat`).
HEARTBEAT_SECONDS = 2.0


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def error_reply(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


# ── what a running call can say about itself ────────────────────────────────

class CallContext:
    """One `tools/call` as its own thread sees it."""

    def __init__(self, msg_id, token=None, send=None):
        self.id = msg_id
        self.token = token
        self.cancelled = threading.Event()
        self._send = send
        self.started = time.monotonic()
        self._last = 0.0
        self._last_beat = self.started
        self.sent = 0

    def progress(self, message: str = "", done: float | None = None,
                 total: float | None = None) -> bool:
        """Send one `notifications/progress`; False when the client gave no
        token (nothing is sent). `progress` must rise, so a `done` that does
        not is replaced by the last value plus one."""
        if self.token is None or self._send is None:
            return False
        value = float(done) if done is not None and done > self._last else self._last + 1
        self._last = value
        params = {"progressToken": self.token, "progress": value}
        if total is not None and done is not None and total >= value:
            params["total"] = float(total)
        if message:
            params["message"] = str(message)
        self.sent += 1
        self._send({"jsonrpc": "2.0", "method": "notifications/progress",
                    "params": params})
        return True

    def beat(self, message: str = "") -> bool:
        """A heartbeat: `progress` at most once per HEARTBEAT_SECONDS, saying
        how long the call has been going. For a wait that has no steps to
        count (one request to the kernel that runs for a minute)."""
        now = time.monotonic()
        if self.token is None or now - self._last_beat < HEARTBEAT_SECONDS:
            return False
        self._last_beat = now
        seconds = now - self.started
        return self.progress(f"{message or 'working'} ({seconds:.0f} s)")


_local = threading.local()


def current() -> CallContext | None:
    """The call this thread is answering, or None outside one."""
    return getattr(_local, "ctx", None)


def progress(message: str = "", done: float | None = None,
             total: float | None = None) -> bool:
    """`CallContext.progress` for the call this thread is answering; a no-op
    (False) outside one or when the client sent no token."""
    ctx = current()
    return ctx.progress(message, done, total) if ctx is not None else False


def cancelled() -> bool:
    ctx = current()
    return bool(ctx is not None and ctx.cancelled.is_set())


class _Lane:
    """Calls that must not overlap, in arrival order. A call is EXCLUSIVE (it
    runs alone: after every call before it, before every call after it) or
    SHARED (it runs with the shared calls beside it, after any exclusive call
    before it, before any exclusive call after it). With no shared call it is
    the one-at-a-time queue it always was."""

    def __init__(self):
        self.cond = threading.Condition()
        self.issued = 0
        self.pending: dict[int, bool] = {}       # ticket -> shared, until released

    def ticket(self, shared: bool = False) -> int:
        with self.cond:
            n, self.issued = self.issued, self.issued + 1
            self.pending[n] = bool(shared)
            return n

    def wait(self, ticket: int) -> None:
        with self.cond:
            while not self._ready(ticket):
                self.cond.wait()

    def _ready(self, ticket: int) -> bool:
        shared = self.pending[ticket]
        for other, other_shared in self.pending.items():   # in ticket order
            if other >= ticket:
                return True
            if not (shared and other_shared):
                return False
        return True

    def release(self, ticket: int) -> None:
        with self.cond:
            self.pending.pop(ticket, None)
            self.cond.notify_all()


class StdioServer:
    SERVER = {"name": "athena", "version": "1"}
    #: Sent to the client at `initialize` when set (MCP's `instructions`).
    INSTRUCTIONS = ""
    #: Answer `tools/call` on threads (see the module docstring).
    CONCURRENT = True
    #: Longest `serve` waits for calls still running when the client's input
    #: ends, before it closes anyway.
    DRAIN_SECONDS = 600.0

    def tool_list(self) -> list[dict]:
        raise NotImplementedError

    def call_tool(self, name: str, arguments: dict) -> tuple[list[dict], bool]:
        raise NotImplementedError

    def tool_error(self, exc: Exception) -> list[dict] | None:
        """Content for an exception a tool raised, or None to use the default."""
        return None

    def lane_key(self, name: str, arguments: dict):
        """Which calls must not overlap this one: calls with an equal key run
        one at a time in arrival order; `None` runs freely. Called by the
        reader, so it must be quick and must not touch the CAD."""
        return "all"

    def lane_shared(self, name: str, arguments: dict) -> bool:
        """True when this call may run beside other shared calls in its lane
        (a read), still after every call before it that is not shared."""
        return False

    def cancelled_call(self, name: str, arguments: dict, started: bool) -> None:
        """A call was cancelled (*started*: it had begun). For a subclass to
        note what the abandoned call may have left behind."""

    def close(self) -> None:
        pass

    # ── one call ────────────────────────────────────────────────────────────

    def _call(self, params: dict) -> dict:
        name = params.get("name")
        content, is_error = self.call_tool(name, params.get("arguments") or {})
        return {"content": content, "isError": is_error}

    def _timed(self, name, arguments):
        """The timing record of one call (`timing.py`), or None when off. A
        name that is no tool's is what the caller typed, so it is not logged."""
        if not timing.path():
            return None
        try:
            known = self._known(name)
            query = (arguments or {}).get("query") if name in ("measure", "simulate") else None
            return timing.begin(name if known else "unknown", query)
        except Exception:    # noqa: BLE001 — a log never costs a call
            return None

    def _known(self, name) -> bool:
        return name in {t["name"] for t in self.tool_list()}

    def _error_result(self, exc: Exception) -> dict:
        content = self.tool_error(exc) or [
            text_block(f"{type(exc).__name__}: {exc}")]
        return {"content": content, "isError": True}

    def handle(self, message: dict) -> dict | None:
        """One JSON-RPC message in, its reply out (None for a notification).
        Synchronous: a `tools/call` runs on the caller's thread."""
        method = message.get("method")
        msg_id = message.get("id")
        if msg_id is None:                     # a notification: no reply
            return None
        params = message.get("params") or {}
        timed = (self._timed(params.get("name"), params.get("arguments"))
                 if method == "tools/call" else None)
        try:
            if method == "initialize":
                version = params.get("protocolVersion") or PROTOCOL_VERSION
                result = {"protocolVersion": version,
                          "capabilities": {"tools": {}},
                          "serverInfo": self.SERVER}
                if self.INSTRUCTIONS:
                    result["instructions"] = self.INSTRUCTIONS
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tool_list()}
            elif method == "tools/call":
                if not self._known(params.get("name")):
                    if timed is not None:
                        timed.finish("error")
                    return error_reply(msg_id, -32602,
                                       f"unknown tool {params.get('name')!r}")
                with timing.within(timed):
                    result = self._call(params)
            else:
                return error_reply(msg_id, -32601, f"method not found: {method}")
        except Exception as exc:   # noqa: BLE001 — a tool error is a reply
            result = self._error_result(exc)
        if timed is not None:
            timed.finish("error" if result.get("isError") else "ok", result)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    # ── the loop ────────────────────────────────────────────────────────────

    def serve(self, stdin=None, stdout=None) -> None:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        out_lock = threading.Lock()

        def write(obj: dict) -> None:
            line = json.dumps(obj) + "\n"
            with out_lock:                      # one line at a time, whole
                stdout.write(line)
                stdout.flush()

        lanes: dict = {}
        inflight: dict = {}                     # request id -> CallContext
        threads: list[threading.Thread] = []
        guard = threading.Lock()                # lanes, inflight

        def run_call(msg_id, params, ctx, lane, ticket, timed):
            name, arguments = params.get("name"), params.get("arguments") or {}
            began = False
            try:
                if lane is not None:
                    since = time.monotonic()
                    lane.wait(ticket)
                    timing.waited("lane", since, timed)
                if ctx.cancelled.is_set():
                    if timed is not None:
                        timed.finish("cancelled")
                    return                      # never started: no reply
                began = True
                _local.ctx = ctx
                try:
                    with timing.within(timed):
                        result = self._call(params)
                except Exception as exc:   # noqa: BLE001 — a tool error is a reply
                    result = self._error_result(exc)
                finally:
                    _local.ctx = None
                if timed is not None:
                    # before the reply: a client that has it can read the line
                    timed.finish("cancelled" if ctx.cancelled.is_set() else
                                 "error" if result.get("isError") else "ok", result)
                if ctx.cancelled.is_set():
                    return                      # the client gave up: drop it
                write({"jsonrpc": "2.0", "id": msg_id, "result": result})
            finally:
                if ctx.cancelled.is_set():
                    try:
                        self.cancelled_call(name, arguments, began)
                    except Exception:   # noqa: BLE001 — a note is never worth a crash
                        pass
                if lane is not None:
                    lane.release(ticket)
                with guard:
                    inflight.pop(msg_id, None)

        try:
            for line in stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    write(error_reply(None, -32700, "parse error"))
                    continue
                if not isinstance(message, dict):
                    write(error_reply(None, -32600, "invalid request"))
                    continue
                method = message.get("method")
                if method == "notifications/cancelled":
                    asked = (message.get("params") or {}).get("requestId")
                    with guard:
                        ctx = inflight.get(asked)
                    if ctx is not None:
                        ctx.cancelled.set()
                    continue
                if not (self.CONCURRENT and method == "tools/call"
                        and message.get("id") is not None):
                    reply = self.handle(message)
                    if reply is not None:
                        write(reply)
                    continue
                msg_id = message["id"]
                params = message.get("params") or {}
                name = params.get("name")
                if not self._known(name):
                    timed = self._timed(name, None)
                    if timed is not None:
                        timed.finish("error")
                    write(error_reply(msg_id, -32602, f"unknown tool {name!r}"))
                    continue
                timed = self._timed(name, params.get("arguments"))
                token = (params.get("_meta") or {}).get("progressToken")
                ctx = CallContext(msg_id, token, write)
                try:
                    key = self.lane_key(name, params.get("arguments") or {})
                except Exception:   # noqa: BLE001 — an odd call is one lane, not a crash
                    key = "all"
                with guard:
                    lane = lanes.setdefault(key, _Lane()) if key is not None else None
                    inflight[msg_id] = ctx
                try:
                    shared = lane is not None and bool(self.lane_shared(
                        name, params.get("arguments") or {}))
                except Exception:   # noqa: BLE001 — an odd call runs alone
                    shared = False
                ticket = lane.ticket(shared) if lane is not None else 0
                thread = threading.Thread(
                    target=run_call, args=(msg_id, params, ctx, lane, ticket, timed),
                    name=f"mcp-call-{msg_id}", daemon=True)
                threads.append(thread)
                thread.start()
                threads[:] = [t for t in threads if t.is_alive()]
        finally:
            # The client's input ended: calls still running are answered
            # (a script piping its requests in closes the pipe at once).
            deadline = time.monotonic() + self.DRAIN_SECONDS
            for thread in list(threads):
                thread.join(max(0.0, deadline - time.monotonic()))
            self.close()


def utf8_stdin(stream=None):
    """The process's stdin decoded as UTF-8. Python on Windows reads a pipe in
    the ANSI code page (cp1252, say) unless UTF-8 mode is on, which would turn
    a client's `\u00b0` or `\u00d8` into mojibake; MCP is UTF-8."""
    stream = stream or sys.stdin
    try:
        if (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass
    return stream


def main_stdio(server: StdioServer) -> int:
    # Nothing but protocol may reach stdout: point fd 1 at stderr for
    # anything a library prints, and keep a private copy for the replies.
    # newline="\n": a text stream on Windows would end every reply "\r\n".
    # stdin is read as UTF-8 whatever the console's code page (docs/WINDOWS.md).
    out = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    server.serve(utf8_stdin(), out)
    return 0

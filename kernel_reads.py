"""Reads that do not queue behind each other (SPEED.md).

ONE KERNEL PROCESS RUNS ONE REQUEST AT A TIME, so before this module every
call on a design waited for every other call on it: a `check` of 46 s held up a
`measure` the model had sent in the same message. This module sits between the
MCP server and the design's home kernel (`athena_mcp._KernelOf.request`) and
does three things, none of which changes an answer:

  * **The write counter.** Every request that is not a known read bumps the
    design's `epoch`. Anything derived from the design is tagged with the epoch
    it was derived at and is dropped by the next bump, so a copy, a cached answer
    or a precomputed one can never describe a design that has since changed.
  * **Reads on copies.** A read-only request (`measure`, `mesh`, `part_mesh`,
    `get_state`, `render`) goes to the home kernel when it is idle, else to a COPY
    of the design in another kernel: the design saved once per epoch (a
    snapshot) and opened in a pool member (`KernelPool.lease`). The copy is the
    same document, so it answers what the home would; the home is never asked
    to do two things at once.
  * **A cache of finished reads**, with the requests of one epoch that are
    identical answered once (a second asker waits for the first). `render`
    caches the pictures and writes them where the second asker wanted them.
  * **The state, once per epoch** (2026-12-18, `SPEED.md`, "The state"): a
    `get_state` answered by the home kernel is kept for its epoch, and a script
    that succeeded leaves the state its own reply carried as the next epoch's
    (the kernel builds both with the same `state.export()` on the same
    document). `state`, `accept`, `check` and `done` each refreshed the state
    and each paid for a fresh export (2.2 to 3.7 s on the gearbox) of a design
    that had not changed.

`precompute` threads (`athena_mcp`) use the same path with mode `copy`: they
never touch the home kernel, and a request that is not a read is refused there.

Off switches (each is read when a server starts a call): `AI_CAD_SPEEDUPS=0`
(everything), `AI_CAD_PARALLEL_READS=0` (no copies), `AI_CAD_READ_KERNELS=<n>`
(the copies' cap, default 2, 0 = none), `AI_CAD_READ_CACHE=0`,
`AI_CAD_PRECOMPUTE=0`, `AI_CAD_WARM_KERNELS=0`. With all of them off a request
goes to the home kernel exactly as before. No model, nothing about a design's
kind: only the order and place in which the kernel is asked.
"""
from __future__ import annotations

import collections
import contextlib
import json
import os
import shutil
import threading
import time
from pathlib import Path

import timing
from kernel_client import KernelError

#: Requests that read a design and may be answered by a copy of it.
ROUTED = frozenset({"measure", "mesh", "part_mesh", "get_state", "render"})
#: Requests whose answer is kept for the epoch (a mesh is large and cheap, and
#: is not worth keeping). A state is kept only when the HOME kernel gave it
#: (`_compute`), or a script's own reply did (`_seed_state`).
CACHED = frozenset({"measure", "render", "get_state"})
#: Writes whose successful reply carries the state of the design as they left
#: it, which is kept as the answer to the next `get_state` (`_seed_state`).
SEEDS_STATE = frozenset({"execute_script"})
#: Requests that change nothing in the design, so do not move the epoch. Every
#: other request (a script, a revert, an open or close, anything unknown) does.
READS = ROUTED | frozenset({"save_document", "export", "export_bodies",
                            "dynamics_export", "import_file", "designs",
                            "describe", "lookup"})

#: Measurements whose answer depends on what THIS kernel did before: a wall
#: sample is time-limited and keeps the walls it finished, so asking again
#: goes further (`measure.py`, `kept`). They are always asked of the design's
#: own kernel, never of a copy, never kept here, and never joined to another
#: asker's request: the home's own memory decides how far each call gets,
#: exactly as it did.
STATEFUL_QUERIES = frozenset({"wall_thickness"})

CACHE_ENTRIES = 256
#: How often a balanced read looks again for a free kernel (home or a copy)
WAIT_STEP_S = 0.05
DEFAULT_COPIES = 2


class Unavailable(KernelError):
    """The read could not be answered by a copy (no copy free, or the design
    moved on): the caller asks the home kernel, or gives up quietly."""


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip() not in ("0", "off", "false", "no")


def enabled() -> bool:
    return _flag("AI_CAD_SPEEDUPS")


def copies_cap() -> int:
    try:
        value = os.environ.get("AI_CAD_READ_KERNELS", "").strip()
        return max(0, int(value)) if value else DEFAULT_COPIES
    except ValueError:
        return DEFAULT_COPIES


def parallel_reads_on() -> bool:
    return enabled() and _flag("AI_CAD_PARALLEL_READS") and copies_cap() > 0


def cache_on() -> bool:
    return enabled() and _flag("AI_CAD_READ_CACHE")


def precompute_on() -> bool:
    return parallel_reads_on() and _flag("AI_CAD_PRECOMPUTE")


def warm_on() -> bool:
    return enabled() and _flag("AI_CAD_WARM_KERNELS")


def _cut_short(value) -> bool:
    """A time-limited measurement that stopped early says so; its answer is the
    caller's to get again, never a fact to keep."""
    if isinstance(value, dict):
        return bool(value.get("cut_short")) or any(
            _cut_short(v) for v in value.values())
    if isinstance(value, list):
        return any(_cut_short(v) for v in value)
    return False


class _Design:
    def __init__(self):
        self.epoch = 0
        self.cache: collections.OrderedDict = collections.OrderedDict()
        self.inflight: dict = {}
        self.snap: tuple | None = None        # (epoch, path)
        self.label: tuple | None = None       # (epoch, the design's label, from a get_state)
        self.snap_lock = threading.Lock()
        self.guard = threading.Lock()
        #: held by the balanced read that is asking the home kernel, so two of
        #: them never both see it idle and queue there one behind the other
        self.home_claim = threading.Lock()


class _Flight:
    def __init__(self):
        self.done = threading.Event()
        self.value = None


class Reads:
    """The routing for one server: one `Reads`, many designs."""

    def __init__(self, copies):
        """*copies*: a callable returning the `KernelPool` that holds the read
        copies (made on first use, so a server that never reads in parallel
        starts no extra process)."""
        self._copies = copies
        self._designs: dict[str, _Design] = {}
        self._lock = threading.Lock()
        self._local = threading.local()
        #: Counters for tests and `SPEED.md`: what was answered how.
        self.stats = collections.Counter()

    # ── the write counter ───────────────────────────────────────────────────

    def design(self, design: str) -> _Design:
        with self._lock:
            d = self._designs.get(design)
            if d is None:
                d = self._designs[design] = _Design()
            return d

    def epoch(self, design: str) -> int:
        return self.design(design).epoch

    def bump(self, design: str | None) -> None:
        """The design changed (or may have): everything derived from it is
        dropped. No design named: every design this server knows."""
        with self._lock:
            names = [design] if design else list(self._designs)
            for name in names:
                d = self._designs.setdefault(name, _Design())
                d.epoch += 1
                d.cache.clear()
                if d.snap is not None:
                    old, d.snap = d.snap[1], None
                    shutil.rmtree(Path(old).parent, ignore_errors=True)
        if design:
            self.stats["bumps"] += 1

    # ── the thread's mode ───────────────────────────────────────────────────

    @contextlib.contextmanager
    def mode(self, mode: str, design: str | None = None, epoch: int | None = None):
        """This thread's reads are answered `home` (the home kernel, cached),
        `balance` (home when idle, else a copy) or `copy` (copies only: a
        precompute's). *epoch* binds a precompute to the epoch it began at."""
        before = getattr(self._local, "state", None)
        bound = epoch if epoch is not None else (
            self.epoch(design) if design and mode == "copy" else None)
        self._local.state = (mode, bound)
        try:
            yield
        finally:
            self._local.state = before

    def current_mode(self) -> tuple:
        return getattr(self._local, "state", None) or ("home", None)

    def snapshot_mode(self):
        """What a worker thread needs to take on this thread's mode."""
        return self.current_mode()

    @contextlib.contextmanager
    def adopt(self, state):
        before = getattr(self._local, "state", None)
        self._local.state = state
        try:
            yield
        finally:
            self._local.state = before

    # ── the request ─────────────────────────────────────────────────────────

    def request(self, home, kind: str, *, timeout: float = 90.0, poll=None, **fields):
        """One request for a design whose home kernel is *home* (a callable
        returning it, so a call that never reaches the CAD starts no process)."""
        design = fields.get("design")
        mode, bound = self.current_mode()
        if (kind == "measure" and str(fields.get("query")).strip().lower() in STATEFUL_QUERIES):
            self.stats["stateful_home"] += 1
            return home().request(kind, timeout=timeout, poll=poll, **fields)
        routed = bool(design) and kind in ROUTED and enabled()
        if mode == "copy":
            if not routed or not parallel_reads_on():
                raise Unavailable(f"{kind} is not a read a copy can answer")
        elif not routed:
            after = None
            if kind not in READS:
                self.bump(design)
                if design and kind in SEEDS_STATE:
                    after = self.epoch(design)
            reply = home().request(kind, timeout=timeout, poll=poll, **fields)
            if kind == "get_state" and design:
                self._note_label(design, reply)
            if after is not None:
                self._seed_state(design, after, reply)
            return reply
        d = self.design(design)
        epoch = bound if bound is not None else d.epoch
        use_cache = kind in CACHED and cache_on()
        key = self._key(kind, fields) if use_cache else None
        if use_cache:
            hit = self._lookup(d, key, epoch, fields)
            if hit is not None:
                self.stats["cache_hit"] += 1
                timing.note("cache_hit")
                return hit
            flight = self._join(d, key, epoch, poll)
            if flight is not None:
                if isinstance(flight, dict):
                    self.stats["flight_joined"] += 1
                    timing.note("flight_joined")
                    return self._rehome(kind, flight, fields)
            # else: this thread computes it (it owns the flight)
        self._local.on_copy = False
        try:
            reply = self._compute(home, d, mode, kind, fields, timeout, poll, epoch)
        except BaseException:
            if use_cache:
                self._finish(d, key, epoch, None)
            raise
        if use_cache:
            # a state a copy gave is used and not kept: the copy is the same
            # document, but the one kept is the home's own, byte for byte
            keep = not (kind == "get_state" and self._local.on_copy)
            self._finish(d, key, epoch, reply if keep else None, kind, fields)
        return reply

    def _note_label(self, design: str, reply) -> None:
        name = ((reply or {}).get("state") or {}).get("design_name") \
            if isinstance(reply, dict) else None
        if name:
            d = self.design(design)
            d.label = (d.epoch, str(name))

    # ── where a read runs ───────────────────────────────────────────────────

    def _compute(self, home, d, mode, kind, fields, timeout, poll, epoch):
        if mode == "copy":
            return self._on_copy(home, d, kind, fields, timeout, poll, epoch, wait=10.0)
        if mode == "balance" and parallel_reads_on():
            kernel = home()
            claimed = False
            try:
                while True:
                    if not kernel.busy() and d.home_claim.acquire(blocking=False):
                        claimed = True
                        break
                    try:
                        return self._on_copy(home, d, kind, fields, timeout, poll, epoch,
                                             wait=0.0)
                    except Unavailable:
                        pass
                    if not self._snapped(d, epoch):
                        # no copy can be made without a snapshot, which waits for
                        # the home kernel anyway: wait for it, as before
                        break
                    # Home and every copy are busy: wait for whichever is free
                    # first, rather than queue behind the home kernel's request
                    # (a 20 s wall sample) while a copy finishes in one second.
                    if poll is not None:
                        poll()
                    with timing.waiting("free_kernel"):
                        time.sleep(WAIT_STEP_S)
                self.stats["home"] += 1
                reply = kernel.request(kind, timeout=timeout, poll=poll, **fields)
            finally:
                if claimed:
                    d.home_claim.release()
        else:
            self.stats["home"] += 1
            reply = home().request(kind, timeout=timeout, poll=poll, **fields)
        if kind == "get_state":
            self._note_label(fields["design"], reply)
        return reply

    @staticmethod
    def _snapped(d, epoch: int) -> bool:
        snap = d.snap
        return snap is not None and snap[0] == epoch and Path(snap[1]).exists()

    def _on_copy(self, home, d, kind, fields, timeout, poll, epoch, wait):
        design = fields["design"]
        pool = self._copies()
        path = self._snapshot(home, d, design, epoch, poll)
        try:
            member = pool.lease(design, epoch, path, wait=wait, started_only=(wait <= 0))
        except KernelError as exc:
            raise Unavailable(str(exc)) from None
        try:
            reply = member.request(kind, timeout=timeout, poll=poll, **fields)
        except BaseException:
            # A request abandoned on a copy is still running there: the
            # member is stopped so the next lease does not queue behind it.
            pool.discard(member)
            raise
        pool.give_back(member)
        self.stats["copy"] += 1
        timing.note("copy")
        self._local.on_copy = True
        return reply

    def _snapshot(self, home, d, design: str, epoch: int, poll) -> Path:
        """The design as it stands at *epoch*, saved once. Taken on the home
        kernel (it queues behind whatever that is doing), and kept only if the
        design did not move while it was being taken."""
        with timing.held(d.snap_lock, "lock"):
            if d.snap is not None and d.snap[0] == epoch and Path(d.snap[1]).exists():
                return Path(d.snap[1])
            if d.epoch != epoch:
                raise Unavailable("the design changed")
            pool = self._copies()
            kernel = home()
            # A document opened from a file is labelled by the file's name, and
            # the label is in the state (`design_name`): the copy must carry the
            # home's, so the file is named for it.
            label = d.label[1] if d.label and d.label[0] == epoch else None
            if label is None:
                got = kernel.request("get_state", design=design, timeout=60, poll=poll)
                label = (got.get("state") or {}).get("design_name")
            if (not label or any(c in str(label) for c in "/\\:\0") or len(str(label)) > 120):
                raise Unavailable("the design's label cannot name a file")
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in design)
            folder = pool.root / f"snap-{safe}-{epoch}"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{label}.FCStd"
            reply = kernel.request("save_document", path=str(path), design=design,
                                   timeout=120, poll=poll)
            if reply.get("status") != "success" or not path.exists():
                raise Unavailable(f"could not copy {design!r}: {reply.get('error')}")
            if d.epoch != epoch:
                shutil.rmtree(folder, ignore_errors=True)
                raise Unavailable("the design changed while it was copied")
            with self._lock:
                if d.epoch == epoch:
                    old, d.snap = d.snap, (epoch, str(path))
                    if old and old[1] != str(path):
                        shutil.rmtree(Path(old[1]).parent, ignore_errors=True)
            self.stats["snapshots"] += 1
            return path

    def ensure_snapshot(self, home, design: str, poll=None) -> int | None:
        """Take the snapshot of *design* at its epoch now (a precompute's first
        step); the epoch, or None when it could not be."""
        d = self.design(design)
        epoch = d.epoch
        try:
            self._snapshot(home, d, design, epoch, poll)
        except KernelError:
            return None
        return epoch

    # ── the cache and the flights ───────────────────────────────────────────

    @staticmethod
    def _key(kind: str, fields: dict) -> str:
        body = {k: v for k, v in fields.items() if k != "timeout"}
        if kind == "render":
            # the pictures are wanted at a path of the caller's: it is not part
            # of what is asked
            body["render"] = sorted((body.get("render") or {}))
        return kind + json.dumps(body, sort_keys=True, default=str)

    def _lookup(self, d, key, epoch, fields):
        with d.guard:
            if d.epoch != epoch:
                return None
            got = d.cache.get(key)
            if got is None:
                return None
            d.cache.move_to_end(key)
        return self._rehome(key.split("{", 1)[0], got, fields)

    def _join(self, d, key, epoch, poll):
        """Another thread asking the same thing at this epoch: wait for it and
        return its answer (a dict). None: nobody is, and this thread now owns
        the flight (`_finish` ends it)."""
        while True:
            with d.guard:
                flight = d.inflight.get((key, epoch))
                if flight is None:
                    d.inflight[(key, epoch)] = _Flight()
                    return None
            with timing.waiting("flight"):
                while not flight.done.wait(0.25):
                    if poll is not None:
                        poll()
            if isinstance(flight.value, dict):
                return flight.value
            # the other one failed or its answer is not to be kept: ask again

    def _finish(self, d, key, epoch, reply, kind=None, fields=None):
        keep = None
        if (isinstance(reply, dict) and reply.get("status") == "success"
                and not _cut_short(reply)):
            keep = self._store(kind, reply, fields)
        with d.guard:
            flight = d.inflight.pop((key, epoch), None)
            if keep is not None and d.epoch == epoch:
                d.cache[key] = keep
                while len(d.cache) > CACHE_ENTRIES:
                    d.cache.popitem(last=False)
        if flight is not None:
            flight.value = keep
            flight.done.set()

    @staticmethod
    def _store(kind, reply, fields):
        """What is kept of an answer: the reply, and for pictures the bytes."""
        if kind != "render":
            return {"reply": reply}
        files = {}
        for view, path in (fields.get("render") or {}).items():
            try:
                files[view] = (str(path), Path(path).read_bytes())
            except OSError:
                return None            # a picture that is not there is not kept
        return {"reply": reply, "files": files}

    @staticmethod
    def _rehome(kind, kept: dict, fields: dict):
        """A kept answer, as the asker's: pictures are written where it said."""
        reply = kept["reply"]
        if kind != "render":
            return json.loads(json.dumps(reply))
        text = json.dumps(reply)
        wanted = fields.get("render") or {}
        for view, (old, data) in kept["files"].items():
            new = wanted.get(view)
            if new is None:
                continue
            text = text.replace(json.dumps(old)[1:-1], json.dumps(str(new))[1:-1])
            Path(new).parent.mkdir(parents=True, exist_ok=True)
            Path(new).write_bytes(data)
        return json.loads(text)

    def _seed_state(self, design: str, epoch: int, reply) -> None:
        """A script that succeeded at *epoch*: its reply's state is the
        design's state at that epoch (the kernel exports it after the
        transaction is committed, as `get_state` would), so it is kept as the
        answer to the next `get_state`. Nothing is kept when another write
        moved the epoch meanwhile, or the reply is not a whole state."""
        if not cache_on() or not isinstance(reply, dict) or reply.get("status") != "success":
            return
        state = reply.get("state")
        if not isinstance(state, dict) or not state or "error" in state:
            return
        answer = {"status": "success", "stdout": "", "error": None,
                  "state": json.loads(json.dumps(state)), "render_updated": False}
        d = self.design(design)
        with d.guard:
            if d.epoch != epoch:
                return
            d.cache[self._key("get_state", {"design": design})] = {"reply": answer}
            while len(d.cache) > CACHE_ENTRIES:
                d.cache.popitem(last=False)
        self.stats["state_seeded"] += 1
        self._note_label(design, answer)

    # ── a precompute's own request, for a path the model will take ──────────

    def put_render(self, design: str, epoch: int, fields: dict, reply: dict) -> None:
        """Keep a picture a precompute drew, if the design is still at *epoch*."""
        d = self.design(design)
        keep = self._store("render", reply, fields)
        if keep is None:
            return
        with d.guard:
            if d.epoch == epoch:
                d.cache[self._key("render", fields)] = keep


def wait_until(predicate, seconds: float, step: float = 0.05) -> bool:
    """Poll *predicate* until it holds or *seconds* pass (tests, and the
    optional short wait for precomputed facts)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())

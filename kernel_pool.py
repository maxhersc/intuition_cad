"""A small pool of kernel processes, and a fork of a design into one of them.

FRONTIER.md §6.6 (MAX-30). Every bridge call in `llm.py` goes to the one
`kernel_client.shared()` kernel, one request at a time behind its lock. That is
right for a person's turn and wrong for work that is independent: two variants
of a feature, a proposal built on a copy of the part while the user keeps
editing. This module is the other half: more kernels, each its own process
with its own settings folder, autosave path and render files, and a way to
copy a design into one of them.

NOTHING HERE IS ON THE DEFAULT PATH. `kernel_client.shared()` and every bridge
function are as they were; a `Pool` starts no process until `fork` is called,
and `shared()` is never touched except as the source a fork copies FROM. No
model, no pipeline: just `Kernel` objects.

  pool = KernelPool()                 # size from AI_CAD_KERNEL_POOL, default 3
  member = pool.fork("my-design")     # a copy of that design, in its own process
  member.request("execute_script", design="my-design", script=...)
  pool.release(member)                # back to the pool; its copy is closed
  pool.shutdown()                     # every process stopped, folders removed

A fork is a COPY. The source writes the design out with `save_document`; the
member opens that file with `open_document` under the same design id, so a
request to the member names the design exactly as one to the source does.
Nothing the member does reaches the source, because they share no process and
no file. A fork that fails (the source cannot save, the member cannot open)
puts the member back and changes nothing in the source's designs.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import kernel_client
import timing
from kernel_client import Kernel, KernelError

DEFAULT_SIZE = 3
#: What the MCP server's own pool holds (`home`): one kernel per design being
#: worked on, so more than a fork tree's three. A FreeCAD kernel is a few
#: hundred megabytes; past the cap designs SHARE a kernel (see `home`).
SERVER_SIZE = 5
SIZE_ENV = "AI_CAD_KERNEL_POOL"


class PoolFull(KernelError):
    """Every member is in use and the pool is at its cap."""


def pool_size() -> int:
    """The cap on members: AI_CAD_KERNEL_POOL, else 3; never below 1."""
    try:
        return max(1, int(os.environ.get("AI_CAD_KERNEL_POOL", "") or DEFAULT_SIZE))
    except ValueError:
        return DEFAULT_SIZE


def server_pool_size() -> int:
    """The cap on the MCP server's pool: AI_CAD_KERNEL_POOL, else 5."""
    try:
        return max(1, int(os.environ.get(SIZE_ENV, "") or SERVER_SIZE))
    except ValueError:
        return SERVER_SIZE


class Member(Kernel):
    """A `Kernel` that owns a folder: settings, autosave and render files."""

    def __init__(self, folder: Path, executable: Path | None = None):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        super().__init__(executable=executable,
                         autosave=folder / "design.FCStd",
                         log_path=folder / "kernel.log",
                         home=folder / "home", store=folder / "store")
        self.folder = folder
        #: The designs this member currently holds as a fork.
        self.designs: set[str] = set()
        #: design id -> the key (a write epoch) of the snapshot it holds open,
        #: for a member leased as a read copy (`KernelPool.lease`).
        self.held: dict[str, object] = {}

    def render_paths(self) -> dict:
        """The `render` field for an execute_script on this member, so its
        pictures never overwrite the source's (or another member's)."""
        return {"iso": str(self.folder / "render.png"),
                **{view: str(self.folder / f"render_{view}.png")
                   for view in ("front", "right", "top")}}

    def pid(self) -> int | None:
        return self.proc.pid if self.running() else None

    def busy(self) -> bool:
        """True while a request is in flight on this kernel (a hint: it may
        have finished by the time the caller acts on it)."""
        return self._lock.locked()


class KernelPool:
    """Up to *size* kernel processes, started when first needed."""

    def __init__(self, size: int | None = None, root: Path | None = None,
                 source=None, executable: Path | None = None):
        self.size = pool_size() if size is None else max(1, int(size))
        self.executable = executable
        self._source = source            # None: kernel_client.shared()
        self._own_root = root is None
        self.root = Path(root) if root is not None else Path(
            tempfile.mkdtemp(prefix=f"athena-pool-{os.getpid()}-"))
        self.root.mkdir(parents=True, exist_ok=True)
        self._members: list[Member] = []
        self._free: list[Member] = []
        self._homes: dict[str, Member] = {}
        #: A kernel started ahead of need (`keep_spare`), so the next design
        #: named does not wait for FreeCAD to start. Not in `_members` until
        #: a design takes it.
        self._spare: Member | None = None
        self._spare_starting = False
        self._starting = 0
        self.keep_spare = False
        self._cond = threading.Condition()
        self._closed = False
        atexit.register(self.shutdown)

    # ── members ─────────────────────────────────────────────────────────────

    def members(self) -> list[Member]:
        return list(self._members)

    def pids(self) -> list[int]:
        return [m.pid() for m in self._members if m.pid()]

    def _take(self, wait: float) -> Member:
        deadline = time.monotonic() + wait
        with self._cond:
            while True:
                if self._closed:
                    raise KernelError("the kernel pool was shut down")
                if self._free:
                    return self._free.pop()
                if len(self._members) < self.size:
                    member = Member(self.root / f"k{len(self._members)}",
                                    self.executable)
                    self._members.append(member)
                    return member        # started by the caller, outside the lock
                left = deadline - time.monotonic()
                if left <= 0:
                    raise PoolFull(f"all {self.size} pool kernels are in use "
                                   f"(AI_CAD_KERNEL_POOL raises the cap)")
                with timing.waiting("free_kernel"):
                    self._cond.wait(left)

    def release(self, member: Member) -> None:
        """Give *member* back. Its forked designs are closed so the next fork
        starts from nothing of this one's; a member that cannot be cleaned
        (dead, or the close fails) is stopped and will start fresh."""
        clean = member.running()
        if clean:
            try:
                for design in list(member.designs):
                    member.request("close_document", design=design, timeout=30)
            except Exception:
                clean = False
        member.designs.clear()
        member.held.clear()
        member.recovery.clear()
        if not clean:
            member.stop()
        with self._cond:
            if not self._closed and member in self._members:
                self._free.append(member)
            self._cond.notify()

    # ── a kernel for a design ───────────────────────────────────────────────

    def home(self, design: str) -> Member:
        """The kernel *design* lives in, for as long as this pool does.

        ENGINEERING_MCP.md section 6: ONE KERNEL PROCESS RUNS ONE REQUEST AT A
        TIME (`Kernel.request` holds the process's lock for the whole
        request), so two designs that must be worked on at once need two
        processes. A design is given a member the first time it is named and
        keeps it, so its document is never copied or moved. Members are made
        as designs arrive, up to the cap; past the cap a new design SHARES the
        member holding the fewest designs. Sharing is correct and not fast:
        every request names its design, so nothing mixes, and requests to one
        member wait in line behind its lock. A member is started before it is
        returned. Nothing here touches the shared kernel or a fork.
        """
        with self._cond:
            if self._closed:
                raise KernelError("the kernel pool was shut down")
            member = self._homes.get(design)
            if member is None:
                if len(self._members) < self.size:
                    if self._spare is not None:
                        member, self._spare = self._spare, None
                    else:
                        member = Member(self.root / f"k{len(self._members)}",
                                        self.executable)
                    self._members.append(member)
                else:
                    member = min(self._members, key=lambda m: len(m.designs))
                member.designs.add(design)
                self._homes[design] = member
        # Two designs sharing a member start it once. The request lock is taken
        # only when the member is not running: it is held for the whole of a
        # request, so taking it on every call made each caller wait for the
        # request in flight (a 20 s wall sample) BEFORE it could see the kernel
        # was busy and read from a copy (2026-12-18, SPEED.md, "home()").
        if not member.running():
            with timing.held(member._lock, "kernel"):
                member.start()
        self._start_spare()
        return member

    def shared_homes(self) -> dict[str, list[str]]:
        """Which designs live in which member (`k0`...), for what says so."""
        out: dict[str, list[str]] = {}
        for design, member in self._homes.items():
            out.setdefault(member.folder.name, []).append(design)
        return out

    def _start_spare(self) -> None:
        """With `keep_spare`, start the next kernel in the background while the
        model thinks, if there is room under the cap. Never raises."""
        with self._cond:
            if (not self.keep_spare or self._closed or self._spare is not None
                    or self._spare_starting or len(self._members) >= self.size):
                return
            self._spare_starting = True
            folder = self.root / f"k{len(self._members)}"

        def run():
            member = None
            try:
                member = Member(folder, self.executable)
                with timing.background("spare"), timing.kernel_start():
                    member.start()
            except Exception:    # noqa: BLE001 — a spare that fails is just not there
                member = None
            with self._cond:
                self._spare_starting = False
                if member is not None and not self._closed:
                    self._spare = member
                    member = None
            if member is not None:
                member.stop()

        threading.Thread(target=run, name="kernel-spare", daemon=True).start()

    # ── read copies: a snapshot opened in a member, kept for reuse ──────────

    def lease(self, design: str, key, path, *, wait: float = 0.0,
              started_only: bool = False) -> Member:
        """A member holding the snapshot at *path* of *design* under *key*.

        A free member that already holds that very key is returned as it is
        (no reopen); else a free or new member is made to open the file. *wait*
        seconds may be spent waiting for one; past that, `PoolFull`. Give it
        back with `give_back` (the copy stays open, for the next reader of the
        same key) or `discard` (a member that is in an unknown state)."""
        deadline = time.monotonic() + wait
        with self._cond:
            while True:
                if self._closed:
                    raise KernelError("the kernel pool was shut down")
                same = next((m for m in self._free if m.held.get(design) == key), None)
                if same is not None:
                    self._free.remove(same)
                    return same
                if started_only:
                    # Only a kernel that is already running: starting FreeCAD
                    # takes longer than a busy kernel's request usually does,
                    # so the caller waits for the busy one, and the next
                    # reader finds a copy ready (`warm`).
                    ready = next((m for m in self._free if m.running()), None)
                    if ready is not None:
                        self._free.remove(ready)
                        member = ready
                        break
                    if self._spare is not None and self._spare.running():
                        member, self._spare = self._spare, None
                        self._members.append(member)
                        break
                    self._warm_locked()
                    raise PoolFull("no read copy is running yet")
                if self._free:
                    member = self._free.pop()
                    break
                if self._spare is not None:
                    member, self._spare = self._spare, None
                    self._members.append(member)
                    break
                if len(self._members) < self.size:
                    member = Member(self.root / f"k{len(self._members)}", self.executable)
                    self._members.append(member)
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    raise PoolFull(f"all {self.size} read kernels are in use")
                with timing.waiting("free_kernel"):
                    self._cond.wait(left)
        try:
            member.start()
            for old in list(member.designs):
                member.request("close_document", design=old, timeout=30)
            member.designs.clear()
            member.held.clear()
            reply = member.request("open_document", path=str(path), design=design,
                                   timeout=120)
            if reply.get("status") != "success":
                raise KernelError(f"the read copy could not open {design!r}: "
                                  f"{reply.get('error')}")
            member.recovery.clear()
            member.recovery[design] = str(path)
            member.designs.add(design)
            member.held[design] = key
            return member
        except BaseException:
            self.discard(member)
            raise

    def give_back(self, member: Member) -> None:
        """Return a leased member, its copy still open."""
        with self._cond:
            if not self._closed and member in self._members and member not in self._free:
                self._free.append(member)
            self._cond.notify()

    def discard(self, member: Member) -> None:
        """Return a member that must not be trusted (a request was abandoned on
        it, or it failed): stopped, and started afresh at its next lease."""
        try:
            member.stop()
        finally:
            member.designs.clear()
            member.held.clear()
            member.recovery.clear()
            self.give_back(member)

    def warm(self, count: int = 1) -> None:
        """Start up to *count* members in the background so a later `lease`
        does not wait for FreeCAD to start. Never raises."""
        for _ in range(count):
            self._warm_locked(locked=False)

    def _warm_locked(self, locked: bool = True) -> None:
        """Start one more member in the background if there is room (the
        caller may hold `_cond`)."""
        def start_one(member):
            try:
                with timing.background("warm"), timing.kernel_start():
                    member.start()
            except Exception:    # noqa: BLE001 — a member that will not start is just not warm
                pass
            self.give_back(member)

        def make():
            if (self._closed or self._starting >= 1 or self._spare_starting
                    or len(self._members) + (self._spare is not None) >= self.size):
                return None
            member = Member(self.root / f"k{len(self._members)}", self.executable)
            self._members.append(member)
            self._starting += 1
            return member

        if locked:
            member = make()
        else:
            with self._cond:
                member = make()
        if member is not None:
            def run():
                try:
                    start_one(member)
                finally:
                    with self._cond:
                        self._starting -= 1
            threading.Thread(target=run, name="kernel-warm", daemon=True).start()

    # ── fork ────────────────────────────────────────────────────────────────

    def fork(self, design: str | None = None, *, wait: float = 0.0,
             source: Kernel | None = None) -> Member:
        """A pool member holding a copy of *design* as the source holds it now.

        The copy is opened under the same design id (`None`: the source's
        active design, copied under the id `"fork"`). *wait* seconds may be
        spent waiting for a member to be free; past that, `PoolFull`.
        *source* is the kernel to copy FROM (default: the pool's source, the
        shared kernel); the agent tree passes the member a section lead built
        in, so a sub-lead's workers copy the section as it stands.
        Raises `KernelError` if the source holds no such design, cannot save the design or the member
        cannot open it; in both cases the member goes back, the source's designs
        are as they were, and no half-made fork is left behind.
        """
        source = source or self._source or kernel_client.shared()
        name = design or "fork"
        member = self._take(wait)
        try:
            member.start()
            path = member.folder / f"fork-{name.replace(os.sep, '_')}.FCStd"
            self._save_copy(source, design, path)
            fields = {"design": name}
            reply = member.request("open_document", path=str(path),
                                   timeout=120, **fields)
            if reply.get("status") != "success":
                raise KernelError(f"the pool kernel could not open the copy of "
                                  f"{name!r}: {reply.get('error')}")
            # Until a script succeeds there is no autosave to recover from,
            # and a kernel that dies must come back holding the COPY.
            member.recovery[name] = str(path)
            member.designs.add(name)
            return member
        except BaseException:
            self.release(member)
            raise

    @staticmethod
    def _save_copy(source: Kernel, design: str | None, path: Path) -> None:
        """Write *design* as the source holds it to *path*, leaving the source's
        active design as it was (naming a design activates it)."""
        held = source.request("designs", timeout=30)
        before = held.get("active")
        if design and design not in held.get("open", []) + held.get("saved", []):
            raise KernelError(f"the kernel holds no design called {design!r} "
                              f"to copy")
        fields = {"design": design} if design else {}
        reply = source.request("save_document", path=str(path), timeout=120,
                               **fields)
        if before and design and before != design:
            source.request("get_state", design=before, timeout=30)
        if reply.get("status") != "success" or not Path(path).exists():
            raise KernelError(f"could not copy design {design!r}: "
                              f"{reply.get('error') or 'no file was written'}")

    # ── shutdown ────────────────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Stop every member and remove the pool's folder. Safe to repeat."""
        with self._cond:
            self._closed = True
            members, self._members, self._free = self._members, [], []
            self._cond.notify_all()
        for member in members:
            member.stop()
        if self._own_root:
            shutil.rmtree(self.root, ignore_errors=True)
        try:
            atexit.unregister(self.shutdown)
        except Exception:
            pass

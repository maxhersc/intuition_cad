"""Measure what is usually asked next while the model is thinking (SPEED.md).

After a `build`, `program` or `program_edit` that succeeded, the next call is
very often `check` (every acceptance item, `held` and the take-apart test, the
facts nobody asked for: shared volume and the thinnest walls) or a `render`.
The model spends seconds to minutes reading the answer first, and the home
kernel is idle for all of it. This starts, on COPIES of the design (the home is
never touched but for the one `save_document`), the measurements `check` will
make and the plain picture `render` will draw:

  * each acceptance item, `held` and the facts are measured by the very code
    `check` runs (`acceptance.evaluate`, `design_checks.measured_facts`) on a
    snapshot of the state, and put where `check` looks (`_Run.precomputed`, by
    the key `_Run._kept` uses). `check` takes them as if it had measured them:
    its answer, its counts and its wording are the same, only sooner;
  * the plain `iso` picture goes into the read cache (`kernel_reads.Reads`),
    and a `render` of that picture on the same design state is answered from
    it (or waits for the one being drawn).

NOTHING HERE CAN CHANGE AN ANSWER. Every request is tagged with the design's
write counter at the moment the job began; the next write moves the counter,
the job's next poll raises, and what it was doing is dropped. A request that
is not a read is refused in a copy. The job holds a copy of the state and of the
list, never the live ones. `AI_CAD_PRECOMPUTE=0` (or `AI_CAD_SPEEDUPS=0`) turns it
off; a research arm and `--run-dir` never start one. A failure of any step
ends the job quietly: `check` then measures that step itself, as it always did.
"""
from __future__ import annotations

import concurrent.futures
import copy
import os
import tempfile
import threading
from pathlib import Path

import design_checks
import kernel_client
import kernel_reads
import llm
import one_agent
import timing


class Job:
    def __init__(self, design: str, epoch: int, state_hash: str):
        self.design, self.epoch, self.state_hash = design, epoch, state_hash
        self.key = (epoch, state_hash)
        self.cancelled = threading.Event()
        self.started = threading.Event()
        self.done = threading.Event()
        #: what was measured: "facts", "item <id>", "held", "render iso"
        self.finished: list[str] = []
        self.thread: threading.Thread | None = None


def start(server, slot, state) -> Job | None:
    """Begin a job for *slot*'s design as it stands (the caller holds the
    design's lock, so the state and the write counter are the same moment).
    None when one already covers this very design state."""
    reads = server.reads
    design = slot.design_id
    snap = copy.deepcopy(state.ctx.state)
    state_hash = one_agent.design_hash(snap)
    epoch = reads.epoch(design)
    old = slot.pre
    if old is not None:
        if old.key == (epoch, state_hash):
            return None
        old.cancelled.set()
    items = copy.deepcopy(list(state.items))
    job = Job(design, epoch, state_hash)
    slot.pre = job
    job.thread = threading.Thread(
        target=_run, args=(server, slot, state, job, snap, items),
        name=f"precompute-{slot.label}", daemon=True)
    job.thread.start()
    return job


def _run(server, slot, state, job: Job, snap: dict, items: list) -> None:
    with timing.background("precompute"):
        _job(server, slot, state, job, snap, items)


def _job(server, slot, state, job: Job, snap: dict, items: list) -> None:
    reads = server.reads
    design = job.design
    lazy = server._kernel_of(design)

    def poll():
        if job.cancelled.is_set() or reads.epoch(design) != job.epoch:
            raise llm.PipelineCancelled("the design changed: a head start is dropped")

    try:
        # A call that comes at once is the model not thinking: leave the
        # kernels to it (`athena_mcp.call_tool` cancels a job still waiting).
        if job.cancelled.wait(delay_seconds()):
            return
        job.started.set()
        with llm.scoped_design(), kernel_client.using(lazy), \
                reads.mode("copy", design, job.epoch):
            llm.use_design(design)
            llm.set_call_hooks(poll, None)
            try:
                if reads.ensure_snapshot(lazy._get, design, poll) != job.epoch:
                    return
                tasks = _tasks(server, state, job, snap, items)
                workers = max(1, kernel_reads.copies_cap())
                with concurrent.futures.ThreadPoolExecutor(
                        max_workers=workers, thread_name_prefix="precompute") as pool:
                    futures = [pool.submit(_in_context, server, lazy, job, poll, task)
                               for task in tasks]
                    for future in futures:
                        try:
                            future.result()
                        except Exception:   # noqa: BLE001 — one step lost is one step measured later
                            pass
            finally:
                llm.set_call_hooks(None, None)
    except Exception:   # noqa: BLE001 — a head start never raises
        pass
    finally:
        job.done.set()


def delay_seconds() -> float:
    """How long a job waits before it starts: AI_CAD_PRECOMPUTE_DELAY_S, else 2."""
    try:
        return max(0.0, float(os.environ.get("AI_CAD_PRECOMPUTE_DELAY_S", "") or 2.0))
    except ValueError:
        return 2.0


def _in_context(server, lazy, job: Job, poll, task) -> None:
    """Run one task on a pool thread with the job's design, copy-only reads."""
    with timing.background("precompute"), llm.scoped_design(), \
            kernel_client.using(lazy), \
            server.reads.mode("copy", job.design, job.epoch):
        llm.use_design(job.design)
        llm.set_call_hooks(poll, None)
        try:
            task()
        finally:
            llm.set_call_hooks(None, None)


def _tasks(server, state, job: Job, snap: dict, items: list) -> list:
    """What to measure ahead, in the order `check` meets it."""
    tasks = []
    dhash = job.state_hash
    units = list(items)
    if one_agent.held_gate() and not any(i["kind"] == "held" for i in units):
        units.insert(0, None)

    def item(unit):
        def run():
            key = one_agent.unit_key(dhash, unit)
            if key in state._kept or key in state.precomputed or key in state.pending:
                return
            import acceptance
            mine = state.pending[key] = threading.Event()
            try:
                got = acceptance.evaluate([] if unit is None else [unit], snap,
                                          measure=one_agent._measure, held=unit is None)
                state.precomputed[key] = got
                job.finished.append("held" if unit is None else f"item {unit.get('id', '?')}")
            finally:
                state.pending.pop(key, None)
                mine.set()
        return run

    def facts():
        key = (dhash, "unasked facts")
        if key in state._kept or key in state.precomputed or key in state.pending:
            return
        mine = state.pending[key] = threading.Event()
        try:
            state.precomputed[key] = design_checks.measured_facts(snap, one_agent._measure)
            job.finished.append("facts")
        finally:
            state.pending.pop(key, None)
            mine.set()

    def picture():
        folder = Path(tempfile.mkdtemp(prefix="athena-pre-"))
        path = folder / "iso.png"
        try:
            server.reads.request(
                lambda: server._kernel_of(job.design)._get(), "render",
                timeout=120, design=job.design, render={"iso": str(path)})
            job.finished.append("render iso")
        finally:
            try:
                path.unlink()
            except OSError:
                pass
            try:
                folder.rmdir()
            except OSError:
                pass

    if design_checks.facts_on() and (snap or {}).get("bodies"):
        tasks.append(facts)
    tasks += [item(unit) for unit in units]
    tasks.append(picture)
    return tasks

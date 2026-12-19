"""Intuition CAD's toolset as an MCP server (FRONTIER.md 6.3, MAX-46).

    python athena_mcp.py          # speaks MCP on stdin/stdout

An engineering environment for any MCP client: the folder the server starts in is
the PROJECT, a design is a file in it, and the tools build, measure, simulate,
check and integrate it (parts, assemblies, interfaces, the electrical record, a
bill of materials). The tools are the one agent's (`one_agent.tools()`, so
condition B can be run from any client) plus the project tools below. NO API KEY
and no model: the client's own model is the intelligence. KERNEL BACKEND ONLY
(Fusion is gone): the server sets `AI_CAD_BACKEND=kernel` itself.

ONE SOURCE OF TRUTH. The tool specs are `one_agent.tools()` and the handlers
are `one_agent._Run`'s, so the harness holds the line exactly as it does for
the one agent: every action is a guarded operation that happens or is refused,
`script` is rolled back when its declared postconditions are not met. The
only differences:

  * `ask_user` is left out: the client is the person's, so it asks them. So
    are `git`, `doc` and `note`: Claude Code has its own (they stay defined in
    `one_agent` for a research arm).
  * `begin` is gone from the product (the run ceremony; only a research ARM
    still lists it). A run (one turn) opens at the first tool call. The run is
    `runtime._metered_run`, so the log directory, `summary.txt`, the ledger row
    (condition `B`) and the saved design are the harness's, as for any run.
  * `render` is added: the iso view as an MCP image (also a file under
    `build/`). `project`, `init` and `build` are added (see DESIGNS ARE FILES).
  * A run ends at `done` (the next call opens a continuation of the same
    part) or when the client disconnects (not done, if it built). OVER MCP
    `done` ONLY REPORTS (owner, 2026-11-29: "only report and let Claude Code
    decide"): it answers with every failing, unmeasured and given-up item,
    ends the run, and records `not done` when something failed; it never
    refuses and never keeps the run open (`_Run.client_decides`). A research
    arm keeps its refusal.

The model behind the client is not known here, so the ledger row carries
this process's configured model, not the client's.

The protocol is `mcp_stdio.py`'s. STDOUT BELONGS TO THE PROTOCOL.

    python3 athena_mcp.py [serve] [--workspace DIR] [--dev]
    python3 athena_mcp.py doctor
    python3 athena_mcp.py install [--client auto|claude-code|cursor|vscode|windsurf|codex|print]
    python3 athena_mcp.py swarm --root DIR --count N

DESIGNS ARE FILES (ENGINEERING_MCP.md sections 4 and 5; `project_files.py`).
The folder the server starts in is the PROJECT. A call's `design` is a file in
it, as a path (`parts/base.py`) or a name (`base` = `parts/base.py`); the FILE is
the design (today's program: `P = {...}` and FreeCAD `Part` code) and the kernel
only holds a build of it. A client writes it with its own file tools and calls
`build`; `program` / `program_edit` / `undo` / `rewind` write the file back, and
`program_edit` edits what the file says NOW. A design is one slot of this
server per file path, so the same path is the same design on every call (the
kernel's own id for it carries this process's id, so a restarted server never
meets a stale session: it rebuilds from the file, by hash). `session` is the
DEPRECATED alias, still accepted on every call (not in any schema): a name for a
SCRATCH design with no file. A call that names neither is the default scratch
design. `project` reads the folder and the build records under `build/`.

THE WHOLE PROJECT (ENGINEERING_MCP.md step 6; `project_check.py`, `bom.py`). `check` takes
a `scope` (`project`, `assembly:<path>` or a design path): it builds stale designs first
and says so, measures `project.toml`'s `[[requirement]]` tables and each design's own
`accept` items, writes ONE table to `build/check.md` and refuses nothing. It is therefore
not read-only. `bom {assembly}` writes `build/bom.md` and `build/bom.csv` (read-only, as
`integrate` is).

SEVERAL AGENTS AT ONCE (`SWARM.md`). Two ways, and they combine:
  * one server per agent, each with its own `--workspace` (its own kernel
    settings, run logs, ledger and renders; `workspace.py`): the way for a
    swarm of `claude -p` processes or an agent team. They share the project
    folder, so the files and `build/` records are what they have in common;
  * one server shared by agents that each name their own `design`: every
    design is a run of its own, so subagents of one Claude Code session do not
    build on one another's part.
`--dev` adds the research tools (`athena_research.py`): the briefs, the real
scorer, the ledger, the run logs and the test suite.

CONCURRENCY (ENGINEERING_MCP.md section 6; measured in `research/mcp_probe/`:
Claude Code's subagents call one server at once, and its own parallel calls
overlap for tools carrying `readOnlyHint`). What runs at once and what waits:

  * PARALLEL: calls on DIFFERENT designs. Each design is given a
    kernel process of its own (`kernel_pool.KernelPool.home`, up to
    `AI_CAD_KERNEL_POOL`, default 5), because ONE KERNEL RUNS ONE REQUEST AT A
    TIME. Past that cap new designs share the least-loaded kernel: still
    correct (every request names its design) and no longer parallel.
  * PARALLEL: the kernel-free tools (`part`, `catalog`, `search`, `project`,
    `init`) never wait behind a design and need no kernel.
  * SERIAL, in arrival order: calls on ONE design. Each call's whole body
    (run, kernel requests, bookkeeping) is one unit, so a `state` sent after a
    `program` sees the program's result.
  * `initialize`, `ping` and `tools/list` are always answered at once.
  * PROGRESS: a call that carries `_meta.progressToken` is sent
    `notifications/progress`: a heartbeat every couple of seconds while it
    waits on the kernel (a sweep, a take-apart, a boolean), and "item n of m"
    from `check` and `done`.
  * CANCEL (`notifications/cancelled`): a call not yet started never runs and
    gets no reply. A running call stops WAITING at its next kernel checkpoint
    (about 4 times a second) and its reply is dropped. It does NOT stop the
    kernel: an operation already sent finishes there, and a `program` that was
    sent still changes the part; the next answer on that design says so.

`--run-dir DIR` (env `ATHENA_RUN_DIR`) is for a benchmark RUNNER, not the agent:
when a run ends (an accepted `done`, or the client disconnecting) the server
writes the finished design into DIR as `part.step`, `state.json`,
`joints.json` and, last, `run_output.json`. No tool exposes this, so the agent
can neither call it nor read it. A design other than the default writes to
`DIR/<its slug>/` (`parts__base` for `parts/base.py`, or the session's name). The same folder is recorded on the run's ledger row
(`run_dir`), which is how a runner joins the row, the client's own record of the
run and the part. See `benchmark_launch.py`.
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import copy
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import workspace  # noqa: E402  (no model, no CAD: safe before the rest)


def _early_workspace(argv: list[str]) -> None:
    """Move this process into its workspace BEFORE `llm` is imported: the log
    folder, the renders and the kernel's settings are read at import time."""
    named = None
    for i, arg in enumerate(argv):
        if arg == "--workspace" and i + 1 < len(argv):
            named = argv[i + 1]
        elif arg.startswith("--workspace="):
            named = arg.split("=", 1)[1]
    named = named or os.environ.get(workspace.WORKSPACE_ENV)
    if named:
        workspace.apply(named)
    for i, arg in enumerate(argv):
        if arg == "--run-dir" and i + 1 < len(argv):
            os.environ["ATHENA_RUN_DIR"] = str(Path(argv[i + 1]).expanduser().resolve())
        elif arg.startswith("--run-dir="):
            os.environ["ATHENA_RUN_DIR"] = str(
                Path(arg.split("=", 1)[1]).expanduser().resolve())


if __name__ == "__main__":
    _early_workspace(sys.argv[1:])
else:
    _early_workspace([])

# Before anything reads it: this server is the kernel's, and a benchmark row
# from it is condition B unless the runner says otherwise.
os.environ["AI_CAD_BACKEND"] = "kernel"
os.environ.setdefault("AI_CAD_CONDITION", "B")

import agent_tools  # noqa: E402
import kernel_client  # noqa: E402
import portable  # noqa: E402
import kernel_pool  # noqa: E402
import kernel_reads  # noqa: E402
import precompute  # noqa: E402
import llm  # noqa: E402
import mcp_stdio  # noqa: E402
import one_agent  # noqa: E402
import pipeline  # noqa: E402
import runtime  # noqa: E402
from mcp_stdio import StdioServer, text_block  # noqa: E402
import timing  # noqa: E402
import athena_research  # noqa: E402
import research_arms  # noqa: E402
import acceptance  # noqa: E402
import updates  # noqa: E402
import telemetry  # noqa: E402
import exports  # noqa: E402
import assembly_files  # noqa: E402
import import_files  # noqa: E402
import bom as bom_lines  # noqa: E402
import components  # noqa: E402
import electrical  # noqa: E402
import integrate_checks  # noqa: E402
import program_recipe  # noqa: E402
import parts_library  # noqa: E402
import project_check  # noqa: E402
import project_contract  # noqa: E402
import project_files  # noqa: E402
import project_rules  # noqa: E402
import review_packet  # noqa: E402
import run_output  # noqa: E402
from render_args import (RENDER, RENDER_MAX_VIEWS, RENDER_VIEWS, SECTION_FLAT,  # noqa: E402,F401
                         drawn_words, render_request)

#: The tools the model has in `one_agent` that a client cannot offer, or that
#: this server offers in MCP's own shape (`look` is `render` here: an MCP
#: image, not an Anthropic image block).
#: `git`, `doc` and `note` are Claude Code's own (its Bash, Edit and Write, its
#: git, its memory): they stay defined in `one_agent` and are not offered here
#: (ENGINEERING_MCP.md section 5, "Gone from the MCP surface").
LEFT_OUT = (("ask_user", "look", "git", "doc", "note")
            + one_agent.agent_tools.APP_ONLY)

#: The tool sets a server lists (`TOOL_TIER`, below): the values of `--tools`
#: and `AI_CAD_TOOLS`.
CORE, ALL = "core", "all"
TOOL_SETS = (CORE, ALL)

BEGIN = {
    "name": "begin",
    "description": (
        "Open a run on a request. Optional: any other tool opens one on its "
        "own. Say the person's request in their words as `brief`. By default "
        "the run continues the part already built; `new_design: true` starts "
        "an empty one. A run ends when `done` is accepted."),
    "inputSchema": {"type": "object", "properties": {
        "brief": {"type": "string",
                  "description": "The request, in the person's words."},
        "new_design": {"type": "boolean",
                       "description": "Forget the part built so far."}},
        "required": ["brief"]},
}

REVIEW = {
    "name": "review",
    "description": (
        "A REVIEW PACKET of one design as it stands, for a reader who did not build it. "
        "This server has no model: it judges nothing and prepares what such a reader "
        "needs. An agent that did not build the design can call this for itself (a "
        "context of its own, the same tools), or read the folder. Writes "
        "`build/review/<design>/packet.md` and PNG pictures (a scratch design's go to a "
        "temporary folder) and answers with the text and the pictures. In it: the "
        "request as `brief` gives it, `ATHENA.md`, the design's acceptance items and "
        "`project.toml` requirements measured again; bodies, parts and joint records "
        "(axis, origin, limits); what `check` finds, shared volumes and thinnest walls; "
        "`held` with nothing stated as bonded or snapped, and what the items state shown "
        "as statements; mass and bill of materials by kind; with joints, each swept over "
        "its range, balance and statics as built; pictures from six sides, sections of "
        "the whole design on x, y and z, through each bought body and through each made "
        "part (in the plane of its thinnest sampled wall), and joints posed at their "
        "limits (capped; what was not drawn is named). It holds none of the program, its "
        "parameters or any reason given while building. It asks its reader for findings, "
        "each with a place, a measurement and what it rests on, and no score; nothing "
        "here gates `done`. A measurement that could not be made reads NOT MEASURED. "
        "`pictures: false` answers with the text and the file names only. Takes seconds "
        "to minutes (what holds, sweeps, walls). A design file must have been built in "
        "this server. Reads only: the design, its state and its file are unchanged."),
    "inputSchema": {"type": "object", "properties": {
        "brief": {"type": "string",
                  "description": ("The request the design answers, in the person's own "
                                  "words. Left out, the packet says none was given.")},
        "pictures": {"type": "boolean",
                     "description": "Send the pictures in the answer (default true)."}}},
}


def review_listed() -> bool:
    """`review` is the product's, never a research arm's (`AI_CAD_REVIEWER=0`
    hides it)."""
    return research_arms.current() is None and review_packet.switched(True)


BUILD = {
    "name": "build",
    "description": (
        "Build a design FROM ITS FILE: reads `parts/<name>.py` (the design program: "
        "a top-level `P = {...}` of the numbers a person might change, then FreeCAD "
        "`Part` code, `add_body(name, shape)`, `make_part`, `joint`, "
        "`ops.<id>(...)`; see `program` for every name) and runs it as `program` "
        "runs code, in one transaction, so a program that raises changes nothing. "
        "Answers what it made (each body's size and volume, what changed since this "
        "file's last build, the findings) and keeps the part by the file's hash: "
        "building an unchanged file is free. Edit the file with your own file tools, "
        "then `build` again; nothing rebuilds behind your back. A file that does not "
        "exist is not an error to name: say so and create it with `program`.\n"
        "ASSEMBLIES: a file under `assemblies/` is a design that places OTHER designs: "
        "`use(\"parts/shoulder.py\", at=(x, y, z), rotate=(rx, ry, rz) | axis=(x, y, z), "
        "angle=deg, name=\"Shoulder\", grounded=False)` brings that design in as ONE part "
        "(its bodies named `<name>.<body>`; it returns the name) and `joint(name, moving=, "
        "fixed=, kind=, origin=, axis=, range=)` / `link(...)` join the parts. Building the "
        "assembly builds each design it places, or reuses it by content hash; the answer "
        "says which designs it placed and which it rebuilt. Editing a placed design's file "
        "makes every assembly above it STALE in `project`. Exactly one part is "
        "`grounded=True`. `simulate`, `measure`, `check`, `render` and `integrate` take the "
        "assembly as `design`."),
    "inputSchema": {"type": "object", "properties": {}},
}

IMPORT = {
    "name": "import",
    "description": (
        "Bring a file another CAD wrote into the project and make it checkable in ONE "
        "call: a STEP (.step/.stp) from Onshape, SolidWorks or any other CAD, or a mesh "
        "(.stl, .3mf, .obj). `file` is its path INSIDE the project folder (copy it in first, "
        "e.g. `imports/motor.step`). Writes the design `parts/<file stem>.py` (or `design`), "
        "whose only line is `bodies = import_step(\"imports/motor.step\", part=\"motor\")`, "
        "and builds it: the harness reads the file in the kernel (the design program never "
        "reads files) and keeps each solid as an exact BREP under `build/imports/` by the "
        "file's SHA-256, so reading an unchanged file again is free. Answers the units the "
        "STEP states (every length is converted to mm on reading), each body with its size, "
        "volume and face count, named after the part it is in the CAD it came from when the "
        "file states one, and everything that is NOT a body and so NOT MEASURED by any "
        "check: an invalid solid the repair could not mend, a shell that is not closed or a "
        "loose face (surface only: no volume), wires and points passed over. A MESH becomes a "
        "faceted solid (one flat per triangle, at most 20,000 triangles, closed meshes only) "
        "and is labelled MESH: no exact cylinder, fillet or hole can be read on it, so `fit` "
        "and `coaxial` find no bore and a wall, stress or print slice is read off the "
        "facets. Then `check`, `measure`, `simulate` (stress, print, mass), `render`, `bom` "
        "and, placed in an assembly with `use`, `integrate` act on it as on any design, with "
        "`design` the file this wrote. All bodies are filed as ONE part named after the file "
        "(so `held` tests whether they hold together; `part: \"\"` leaves them loose). "
        "`kind` says what they ARE (made, bought, hardware, stock, reference; none reads "
        "made). A design file that exists and is not one this tool wrote is never written "
        "over: name another `design`. To design AROUND an imported part, call "
        "`import_step(...)` in your own design program instead (it returns the body names; "
        "`at=`, `rotate=` place it). Editing or replacing the imported file makes every "
        "design that imports it STALE in `project`, naming the file."),
    "inputSchema": {"type": "object", "properties": {
        "file": {"type": "string",
                 "description": "The file in the project, e.g. imports/motor.step."},
        "kind": {"type": "string", "enum": ["made", "bought", "hardware", "stock", "reference"],
                 "description": "What every body in the file is (none stated: made)."},
        "part": {"type": "string",
                 "description": "The part the bodies are filed as (default: the file's "
                                "stem; \"\" for none)."},
        "name": {"type": "string",
                 "description": "The bodies' name (one solid) or prefix (several); "
                                "default the file's stem."}},
        "required": ["file"]},
}

PROJECT = {
    "name": "project",
    "description": (
        "The project in one answer: its design files (`parts/`, `assemblies/`), each "
        "fresh or STALE (the file, or a design it places, changed since anyone last "
        "built it) or never built, with its bodies and volume and what it places or is "
        "placed by; the person's `ATHENA.md` rules if present; the contract in "
        "`interfaces.json` (held change requests, parts to recheck); the electrical "
        "record in `electrical.json` (each rail's margin state, battery run time, "
        "components not seated, open problems); published components; the last `check`'s "
        "failures per design; and the scratch designs this server holds. The first thing "
        "to read when you join a project; it reads the folder, so it is the same in "
        "every server on it. Reads only."),
    "inputSchema": {"type": "object", "properties": {}},
}

INIT = {
    "name": "init",
    "description": (
        "Lay out a project in the folder this server was started in: `parts/` (one "
        "`.py` design program per part), `assemblies/` (empty), `build/` (the "
        "server's renders, build records, reports and big answers; added to "
        "`.gitignore`), and, when you give a `name`, a `project.toml` with it (put the "
        "project's requirements there as `[[requirement]]` tables; see `check`). "
        "`interfaces.json` and `electrical.json` are written by `interfaces` / "
        "`envelope` and `electrical` on first use. Nothing that exists is touched; "
        "running it twice changes nothing."),
    "inputSchema": {"type": "object", "properties": {
        "name": {"type": "string", "description": "The project's name."}}},
}

CONTRACT = {
    "name": "contract",
    "description": (
        "Read the project's CONTRACT between parts, kept in `interfaces.json`: each part's "
        "envelope (the box it may occupy in the assembly), each interface (what joins parts: "
        "a gap to keep, a shaft in a bore, a mounting axis) with its ONE owner, its users, "
        "its kind and its spec of numbers, the change requests still HELD for an owner, and "
        "the parts that must look again after an accepted change. Reads only; it is what a "
        "subagent reads before touching a part another part depends on. Change it with "
        "`interfaces` and `envelope`."),
    "inputSchema": {"type": "object", "properties": {}},
}

INTERFACES = {
    "name": "interfaces",
    "description": (
        "Declare and change the interfaces between parts in the project's contract "
        "(`interfaces.json`, safe when several agents write at once: each change is applied "
        "to the file as it is then). An interface joins parts: a gap to keep, a shaft in its "
        "bore, two axes that must line up. It has ONE owner (a part or assembly name, or "
        "`root`), its users, a `kind` and a `spec` of numbers. `action`: `declare` {id, owner, "
        "users, kind, says, spec}; `request` {id, by, change, why}: a change to the spec, "
        "applied at once if `by` is the owner (or `root`), otherwise HELD until the owner "
        "accepts; `accept` / `reject` {request, by, reason}: only the owner or `root` decides; "
        "an accepted change marks the owner, the users and the requester to recheck (shown by "
        "`project` and `contract`); `acknowledge` {by}: that part has looked again; `list` "
        "reads (use `contract`, which only reads). `by` is who you say you are, a part's name "
        "or `root`: nothing checks it. `integrate` measures the kinds `gap` {a, b, min_mm?, "
        "max_mm?}, `contact` {a, b, tol_mm?, min_area_mm2?}, `fit` {shaft, bore, "
        "shaft_dia_mm?, bore_dia_mm?, min_clearance_mm?, max_clearance_mm?} (diametral) and "
        "`coaxial` {a, b, tol_mm?, tol_deg?, a_dia_mm?, b_dia_mm?, a_near?, b_near?}; name "
        "bodies as the assembly does (`Shoulder.horn`). Any other kind is a record for the "
        "people who build to it, and `integrate` reads it NOT MEASURED."),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(project_contract.ACTIONS)},
        "id": {"type": "string", "description": "The interface (declare, request)."},
        "owner": {"type": "string", "description": "declare: the one part, assembly or `root` that answers for it."},
        "users": {"type": "array", "items": {"type": "string"},
                  "description": "declare: the parts that build to it."},
        "kind": {"type": "string", "description": "declare: gap | contact | fit | coaxial (measured), or any word."},
        "says": {"type": "string", "description": "declare: what it is, in a sentence."},
        "spec": {"type": "object", "description": "declare: the numbers and body names."},
        "by": {"type": "string", "description": "Who you are: a part's name, or `root`."},
        "change": {"type": "object", "description": "request: spec keys to set (null removes one)."},
        "why": {"type": "string", "description": "request: the reason."},
        "request": {"type": "string", "description": "accept / reject: the request's id (`r3`)."},
        "reason": {"type": "string", "description": "accept / reject: the reason."}},
        "required": ["action"]},
}

ENVELOPE = {
    "name": "envelope",
    "description": (
        "Set the box a part may occupy, in the ASSEMBLY's frame (mm), in the project's "
        "contract (`interfaces.json`). `box` is `{min: [x, y, z], max: [x, y, z]}` or six "
        "numbers `[x0, y0, z0, x1, y1, z1]`; `null` clears it. `part` is the part's name as "
        "the assembly places it (`Shoulder`) or its design's name (`shoulder`). `integrate` "
        "checks each part against its envelope and says by how much and which side it leaves "
        "it. Envelopes of two parts that overlap are noted, not refused."),
    "inputSchema": {"type": "object", "properties": {
        "part": {"type": "string", "description": "The part's name."},
        "box": {"description": "{min:[x,y,z], max:[x,y,z]} or six numbers, in mm; null clears."}},
        "required": ["part", "box"]},
}

INTEGRATE = {
    "name": "integrate",
    "description": (
        "Check a BUILT assembly as a whole (reads and changes nothing but its report): every "
        "pair of parts' interference and clearance (a pair farther apart than `near_mm` by its "
        "boxes is `far` and says only that), each part against its envelope, and each "
        "interface in the contract measured from its spec (kinds gap, contact, fit, coaxial; "
        "see `interfaces`). A check that cannot be made, because the kind is not one of "
        "those, the spec names no body the assembly has, a limit is not stated or the bodies "
        "hold several candidates, reads NOT MEASURED with what to add; it is never a PASS. "
        "Also the SEATED check of the electrical record: each component in "
        "`electrical.json` with a `seat` must name a body or part the assembly has and sit "
        "on or in it (its `at` point, its `box`, within the seat's `tol_mm`, default 0.5): "
        "FAIL with the distance, NOT MEASURED for a body the assembly lacks; a component "
        "with no seat is listed as information. Never refuses on a result. The whole table "
        "is written to `build/` and the answer is the summary and what failed. `assembly` "
        "is the design, e.g. `assemblies/arm.py`."),
    "inputSchema": {"type": "object", "properties": {
        "assembly": {"type": "string",
                     "description": "The assembly: `assemblies/arm.py` or `arm`."},
        "near_mm": {"type": "number",
                    "description": "Pairs of parts farther apart than this by their boxes are "
                                   "not measured exactly (default 25)."}}},
}

BOM = {
    "name": "bom",
    "description": (
        "The bill of materials of a BUILT assembly (reads and changes nothing but its "
        "report, as `integrate` does), in sections by what each body IS: MAKE (made: "
        "material, volume, mass), BUY (bought and hardware: library id and revision, the "
        "maker's mass with its source; 12 screws of one size are one line, \"12 x ISO 4762 "
        "M2 x 6\"), BUY AND CUT (stock) and REFERENCE (in no total). Identical ones are "
        "grouped and counted. A body nobody gave a kind is read as made and NAMED \"assumed "
        "made\", so you can see what was not stated. A bought body's mass is the maker's "
        "number or MISSING, never a density-table guess; a made body whose material is only "
        "in the kernel's table is marked as having no cited datasheet; a body with no mass "
        "is MISSING, named, and the total reads INCOMPLETE (a lower bound), never 0. A "
        "component of `electrical.json` that names its `body` is counted ONCE, in BUY, and "
        "its electrical line keeps only its ratings; the rest have a section of their own "
        "(count, kind, library id, ratings with sources, mass, seat) that is in no "
        "mechanical total. The answer is the totals and the gaps; the whole table is "
        "written to `build/bom.md` and `build/bom.csv`. `assembly` is the design, e.g. "
        "`assemblies/arm.py` (a part works too)."),
    "inputSchema": {"type": "object", "properties": {
        "assembly": {"type": "string",
                     "description": "The assembly: `assemblies/arm.py` or `arm`."}}},
}


EXPORT = {
    "name": "export",
    "description": (
        "Write the design as it stands to a file another program opens: STEP (the exact "
        "solids, for any other CAD program or a machinist), STL or 3MF (triangles, in "
        "millimetres, for a slicer). It changes nothing in the design; it writes the file "
        "under the project's `build/export/` folder (named after the design, e.g. "
        "`build/export/parts-bracket.step`; one call per format, or `format: \"all\"` for "
        "the three) and answers each path, its size in bytes and the bodies in it with "
        "their kind and size. `bodies` names the ones to write (e.g. only the made parts, "
        "for printing); with none, every body is written except a library part placed as a "
        "`reference`, and the answer names each body that is not `made` (a stand-in for a "
        "bought part, a wall to mount on) so you can leave it out. A file that has changed "
        "since its last `build` is exported as last built, and the answer says so. An STL "
        "or 3MF is a tessellation of the exact solid (FreeCAD's default, about 0.1 mm "
        "deviation): STEP is the one to send when the exact geometry matters."),
    "inputSchema": {"type": "object", "properties": {
        "format": {"type": "string", "enum": ["step", "stl", "3mf", "all"],
                   "description": "step (default), stl, 3mf, or all three."},
        "bodies": {"type": "array", "items": {"type": "string"},
                   "description": "Only these bodies, by name. Default: every body "
                                  "but a placed reference."}}},
}



ELECTRICAL_SHOW = {
    "name": "electrical_show",
    "description": (
        "Read the project's ELECTRICAL RECORD, `electrical.json` in the project root: the "
        "components (kind, library part, ratings each with a source, pins, the `body` each is, "
        "the body each is seated on), the nets, the power rails (voltage, supply, loads), the wires and the "
        "connector mates, then every open problem (an unknown pin, a net with one pin, a rating "
        "with no source) in words. The file is plain JSON: you may also read or edit it directly "
        "with your own file tools. Reads only."),
    "inputSchema": {"type": "object", "properties": {}},
}

ELECTRICAL = {
    "name": "electrical",
    "description": (
        "Change the project's electrical record, `electrical.json` (a record to CHECK: no schematic, "
        "no PCB, no circuit simulation). Safe when several agents write at once (each change is "
        "applied to the file as it is then); a file that is not valid JSON is never overwritten. "
        "Nothing is refused for being incomplete: an unknown pin, a net with one pin or a rating "
        "with no source is kept and named in the answer. Units: volts, amps, mAh, grams, mm. EVERY "
        "NUMBER says where it came from, `{\"value\": 3, \"source\": \"datasheet\", \"ref\": \"p.4\"}` "
        "with source one of datasheet | brief | measured | calculated | guess (your own estimate); "
        "`power` and `harness` use every number given and list its source (a bare number is your "
        "own estimate). The parts library holds no electrical rating: read them from the datasheet "
        "(`fetch`) or give your own. `action`: `add` {what: component | rail | load | "
        "wire | mate, id, data}: component data is {kind: board | servo | motor | battery | regulator "
        "| connector | sensor | led | other, part (a library id), count, ratings {name: number}, pins "
        "{name: {role, at: [x, y, z] in the component's frame}}, seat {body, at, box, rotate_deg, "
        "tol_mm}, mass_g}; rail data {voltage, supply {pin: \"psu.OUT\", max_current}, loads [{pin, "
        "typ, max, duty 0..1}]} (a load of an existing rail: what=load, id=the rail); wire data {from, "
        "to, gauge {mm2 | awg}, colour, route_mm, ampacity_a}; mate data {a, b, pins?} (two connector "
        "components). `connect` {net, pins: [\"ctrl.GND\", ...]} joins pins on a net. `set` {path, "
        "value}: any field by dotted path (`components.ctrl.ratings.supply_v`, "
        "`rails.5v.supply.max_current`); null clears it. `remove` {what, id, pin?}. `show` reads (use "
        "`electrical_show`, which only reads). Positions are in the ASSEMBLY's frame, mm: `seat.at` is "
        "the component's origin, a pin's `at` is in the component's own frame (turned by "
        "`seat.rotate_deg`, X then Y then Z), `seat.box` the volume it fills. `integrate` checks every "
        "seat against the built assembly."),
    "inputSchema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": list(electrical.ACTIONS)},
        "what": {"type": "string", "enum": list(electrical.WHATS) + ["pin"],
                 "description": "add / remove: what kind of entry."},
        "id": {"type": "string", "description": "The entry's id (letters, digits, _ and -); for a "
                                                "load, the rail's; for removing a pin, the net's."},
        "data": {"type": "object", "description": "add: the entry's fields."},
        "net": {"type": "string", "description": "connect: the net's name."},
        "pins": {"type": "array", "items": {"type": "string"},
                 "description": "connect: pins as `component.pin`."},
        "pin": {"type": "string", "description": "remove what=load / pin: the pin."},
        "path": {"type": "string", "description": "set: dotted path of the field."},
        "value": {"description": "set: the new value (a number, text or object; null clears)."}},
        "required": ["action"]},
}

POWER = {
    "name": "power",
    "description": (
        "Each power rail of `electrical.json` against its source: the sum of its loads' maximum "
        "currents (all at once, A) and of their typical currents times duty cycle (average, A) "
        "against the supply's maximum, the margin, the watts, and the source of every number. "
        "Every number given is used; one that is your own estimate or has no source is listed as "
        "such. A load with no current or a supply with no rating is INCOMPLETE and names what is "
        "missing, never a pass; it reads OVER when the numbers given already exceed the supply. A battery component with a `capacity_mah` "
        "rating also gets its run time at the stated duty cycles (capacity / average current, "
        "rated capacity, not derated) and a floor with every load at its maximum. A load that is "
        "the input pin of a component of kind `regulator` with no current of its own takes the "
        "input current derived from what that regulator's output rails carry: `topology` "
        "`linear` (input = output, plus a sourced `quiescent_a` rating if stated) or `switching` "
        "(output power / (`efficiency` rating 0 to 1 x input voltage)); no topology or no "
        "efficiency is INCOMPLETE, never assumed. Sums only: no circuit is solved. Reads only; it "
        "writes no file."),
    "inputSchema": {"type": "object", "properties": {
        "rail": {"type": "string", "description": "Only this rail (default: every rail)."}}},
}

HARNESS = {
    "name": "harness",
    "description": (
        "The wires of `electrical.json`: each wire's STRAIGHT-LINE length between its two end pins, "
        "in mm, from the pins' positions in the assembly's frame (the component's `seat.at` plus the "
        "pin's `at`, turned by `seat.rotate_deg`). That is a LOWER BOUND on the wire: a real route "
        "is longer. A `route_mm` you stated is shown beside it and called IMPOSSIBLE when shorter "
        "than the straight line. Gauge against current is compared ONLY when you gave the wire an "
        "`ampacity_a` (its source listed; no ampacity table exists here and none is looked up); "
        "otherwise it shows the current the wire would carry, from `power`'s rails. Connector mates "
        "are listed with the wire on each side of each pin pair, and wire ends on a connector no "
        "mate covers are named. A wire whose pins cannot be placed (no seat, no pin position, a "
        "seat body the built assembly lacks) is NOT MEASURED with what to add, never passed. With "
        "`assembly` (a BUILT assembly, e.g. `assemblies/arm.py`) every seat body is checked to "
        "exist in it. Reads only; it writes no file."),
    "inputSchema": {"type": "object", "properties": {
        "assembly": {"type": "string",
                     "description": "A built assembly to check the seats against (optional)."}}},
}

#: What a client reads for each tool that stands in front of a PROJECT, not a
#: single part (every description must stand alone: Claude Code cuts a server's
#: instructions at about 2,000 characters, a tool's description arrives whole).
#: A tool not named here keeps the one agent's own text, which the test
#: compares verbatim.
MCP_DESCRIPTIONS = {
    "state": ("Read one design as measured right now: its bodies with sizes and "
              "volumes, faces, parameters and parts. Each body says what it IS: `kind` "
              "(made, bought, hardware, stock or reference; made when nobody said, with "
              "`kind_stated` false) and, for a bought stand-in, `shape_drift` from its "
              "library part. A bought body is its own part, joined to what carries it by "
              "a `mount`. Numbers come from here and from `measure`, not from a picture. "
              "Reads only; a big answer is written under `build/` and its path named."),
    "part": ("Look a real part up in the parts library: a screw, nut, washer, "
             "bearing, servo or hole size, by name and size (\"M3 socket head cap "
             "screw\", \"M4 hex nut\", \"M3 clearance hole\"). Returns its "
             "dimensions as numbers with tolerances, where each was read, and "
             "whether two kinds of source agree. Several matches come back as a "
             "list to choose from. Each entry says its KIND: a servo, motor, bearing, "
             "board, cell or connector is BOUGHT, a screw, nut or washer is HARDWARE. "
             "In a design program `library_part(id).at(...)` builds an entry that has "
             "a solid, with its interfaces; a stand-in for it says "
             "`kind=\"bought\", library=id`. Reads only."),
    "recipe": ("The design's program as the harness holds it: for a design that is a file, the "
               "file's current text and its parameters (the same as reading the file with "
               "your own tools); for a scratch design the program that built it. Kept for "
               "clients that do not read files. Reads only."),
    "undo": ("Put one design back as its previous program built it, one step per call, "
             "and rebuild it. This steps back through what was built in this server; for a "
             "design that is a file the file is written back too. For text you have "
             "committed, `git checkout -- <file>` and `build` do the same."),
    "check": ("Measure designs against what they must meet, item by item, with numbers. "
              "WITHOUT `scope`: one design's own acceptance items (declared with `accept`), "
              "answered here; an item measured before on this same design is reused. WITH "
              "`scope`, the whole picture: `project` (every design), `assembly:assemblies/"
              "arm.py` (that assembly and every design it places) or a design path such as "
              "`parts/base.py`. It re-measures the project's REQUIREMENTS from `project.toml` "
              "(each a `[[requirement]]` table: `id`, `says`, `design` (the part or assembly it "
              "is measured on) and the fields of an `accept` item of that kind, e.g. `kind = "
              "\"mass\"`, `max_g = 400`; kinds: mass, reach, motion, balance, joint_torque, "
              "structure, size, volume, gap (`clearance`), wall, held ...) plus each design's "
              "own `accept` items. A design whose file changed, or that this server has not "
              "built, is BUILT FIRST and the answer says so. It writes ONE table to "
              "`build/check.md` and answers with the counts (passed, failed, NOT MEASURED, "
              "given up) and every item that is not a pass, with its number and why. It never "
              "refuses on a result: you decide what is good enough. Without `scope` it also "
              "states what it measured unasked, with no verdict: every pair of bodies that "
              "share volume as built and each made body's thinnest wall, with where (mm, mm3). "
              "A measurement that could "
              "not be made (a design that did not build, a cut-short sweep, an incomplete "
              "mass, a refused question) is NOT MEASURED, never a pass. An item resting on a "
              "figure that is your own estimate is judged on it and says so. Not read-only: "
              "it may build, and it writes the table; it never changes a design file or "
              "`project.toml`."),
    "done": ("End a design's run: this REPORTS and never refuses. The answer lists every "
             "failing, unmeasured and given-up item with its number (an item you cannot meet "
             "may be named in `give_up` with a reason); a failing item records the run as not "
             "done. Say plainly what was built and what is not as asked. You decide whether "
             "it is good enough. The design file is left as it is."),
    "rewind": ("Change the numbers of one design's PARAMETERS (the top-level `P = {...}` of "
               "its program) without sending the program again: `changes` is a list of up to "
               "6 of `{\"change\": \"number\", \"parameter\": \"<name in P>\", \"to\": <number>}`. "
               "The program's `P` is edited and the program rebuilt with no model; all or "
               "nothing (a change that does not build leaves the part as it was), and for a "
               "design that is a file the file is written back. It is the same as editing "
               "`P` in the file with your own tools and calling `build`; use it when you want "
               "the change refused if it does not build. The other kinds the schema shows "
               "(`add`, `remove`, `split` on numbered catalog actions) exist only for a design "
               "built from typed catalog actions, which a design file is not."),
    "catalog": ("The kernel's ready-made operations, callable INSIDE a design "
                "program as `ops.<id>(slot=value, ...)`, acting on bodies by name: "
                "involute spur gears that mesh (`spur_gear` with `mesh_with`), gear "
                "trains, hinges, pins, helices and threads, shells, drafts, "
                "patterns, text, perforations, ribs, holes of every kind. With no "
                "`ids` it lists every one; name ids for their slots. "
                "`ops.set_material(material, [bodies])` gives bodies a material "
                "(and so a mass). Reads only."),
}

#: Added to the front of a tool's own description for a project: the one
#: sentence that says what it is FOR here, when the original says only how.
MCP_PREFIX = {
    "measure": "On one design, or an assembly (`design`). ",
    "simulate": "On one design, or an assembly (`design`): when you choose to test it. ",
    "study": "On one design, or an assembly (`design`); a long one answers after minutes. ",
    "accept": ("A design's own requirements, kept in this server: for requirements every agent "
               "and server shares, write `[[requirement]]` tables in `project.toml` (see "
               "`check`). "),
    "program": ("Build one design from a program. With `design` naming a file, the "
                "program is written to that file (created if missing) once it "
                "builds, so the file stays the truth. In a file under `assemblies/`, "
                "`use(path, at=, name=)` places other designs as parts (see `build`). "),
    "program_edit": ("Change part of one design's program. With `design` naming a "
                     "file the edits are made on the file's CURRENT text (including "
                     "what you edited by hand) and written back. "),
    "photo": ("Set the reference photo of one design. "),
    "component": ("A project-level tool: components are parts the person uses, "
                  "shared by every design. "),
}

#: The CORE set's descriptions where the full one is padded (TOOL_SURFACE.md):
#: what a tool does, its units, what NOT MEASURED or INCOMPLETE means and what
#: it writes stay; a query's or a packet's full detail moves behind a pointer.
#: Used only when a server lists the core set; `all` (every runner, research arm
#: and `--dev`) keeps the text it was measured with. A callable each, so a text
#: derived from the one agent's is derived when it is listed.
_SIMULATE_ONE_LINE = {
    "beam": ("- beam: deflection and nominal bending stress of a cantilever, supported or "
             "fixed beam under a point or uniform load, in closed form; the section is numbers "
             "or read from a body"),
    "buckle": "- buckle: Euler's critical load of a column and whether it holds",
    "stress": ("- stress: a linear-static finite-element solve of ONE body (gmsh and ccx): "
               "peak von Mises and where, displacement, safety factor, the reaction. A peak at "
               "a fixed or loaded face's edge is NOT a yield prediction; a point load, a "
               "moment, a missing value or no solver is NOT MEASURED"),
    "print": ("- print: a layer-by-layer slice of each made body at the stated printer "
              "settings (or `[print]` in project.toml): what is narrower than a line, "
              "overhangs, bridges, islands; slicer: true adds time, filament and support from "
              "an installed slicer; a setting not stated is NOT MEASURED for what needs it"),
}


def _core_simulate() -> str:
    help_text = one_agent.SIMULATE_HELP
    head, rest = help_text.split("Queries and their args:\n", 1)
    queries, footer = rest.split("\nNo modulus", 1)
    lines = []
    for line in queries[len("- "):].split("\n- "):
        query = line.split(":", 1)[0]
        lines.append(_SIMULATE_ONE_LINE.get(query, "- " + line))
    footer = ("No modulus" + footer).replace(
        'For these, args {"help": true} gives the full arguments.',
        'For ANY query, args {"help": true} answers its full arguments.')
    return (MCP_PREFIX["simulate"] + head + "Queries and their args:\n"
            + "\n".join(lines) + "\n" + footer)


def _core_program() -> str:
    # the last sentence contradicts the imports the same text allows
    text = MCP_PREFIX["program"] + one_agent.PROGRAM_HELP
    return text.replace(" No imports beyond math; no files.", "").replace(
        " No imports beyond math; no other files.", "")


def _core_build() -> str:
    """`build` in the core set, where `program` is not listed (a coding harness
    writes the file itself): the program's own names move here."""
    names = one_agent.PROGRAM_HELP.replace(
        "Build the WHOLE design as one FreeCAD Part program; it replaces the design "
        "every call (a program that raises changes nothing); to change a few lines "
        "of it, `program_edit`. ", "")
    for tail in (" No imports beyond math; no files.", " No imports beyond math; no other files."):
        names = names.replace(tail, "")
    return (
        "Build a design FROM ITS FILE: runs `parts/<name>.py` (a top-level `P = {...}` of "
        "the numbers a person might change, then FreeCAD `Part` code making the WHOLE "
        "design) in one transaction, so a program that raises changes nothing. Answers each "
        "body's size and volume, what changed since the file's last build and the findings; "
        "an unchanged file is not rebuilt. Write and edit the file with your own tools (a "
        "missing one: create it), then `build`; nothing rebuilds behind your back.\n"
        "ASSEMBLIES: a file under `assemblies/` places OTHER designs, each as ONE part: "
        "`use(\"parts/shoulder.py\", at=(x, y, z), rotate=(rx, ry, rz) | axis=, angle=, "
        "name=\"Shoulder\", grounded=False)` (bodies `<name>.<body>`; returns the name), then "
        "`joint` / `link` join the parts; one part is `grounded=True`. Each placed design is "
        "built or reused by content hash; an edited one makes every assembly above it STALE "
        "in `project`. `simulate`, `measure`, `check`, `render` take the assembly as "
        "`design`.\nTHE PROGRAM: " + names)


CORE_DESCRIPTIONS = {
    "simulate": _core_simulate,
    "program": _core_program,
    "build": _core_build,
    "check": lambda: (
        "Measure designs against what they must meet, item by item, with numbers. Without "
        "`scope`: one design's own `accept` items (one measured before on the same design is "
        "reused), and what it measured unasked, with no verdict: pairs of bodies that share "
        "volume and each made body's thinnest wall, with where (mm, mm3). With `scope`: "
        "`project`, `assembly:assemblies/arm.py` (it and every design it places) or a design "
        "path; it also re-measures the REQUIREMENTS in `project.toml` (`[[requirement]]` "
        "tables: `id`, `says`, `design` and an `accept` item's fields, e.g. `kind = \"mass\"`, "
        "`max_g = 400`). A design whose file changed, or that this server has not built, is "
        "BUILT FIRST and the answer says so. Writes one table to `build/check.md` and answers "
        "with the counts (passed, failed, NOT MEASURED, given up) and every item that is not a "
        "pass, with its number and why. A measurement that could not be made is NOT MEASURED, "
        "never a pass; an item resting on your own estimate is judged on it and says so. It "
        "never refuses on a result: you decide. It never changes a design file or "
        "`project.toml`."),
    "bom": lambda: (
        "The bill of materials of a BUILT assembly (`assembly`, e.g. `assemblies/arm.py`; a "
        "part works too), in sections by what each body IS: MAKE (made: material, volume, "
        "mass), BUY (bought and hardware: library id, the maker's mass with its source; 12 "
        "screws of one size are one line), BUY AND CUT (stock), REFERENCE (in no total). A "
        "body nobody gave a kind is read as made and named \"assumed made\". A bought body's "
        "mass is the maker's number or MISSING, never a density-table guess; a body with no "
        "mass is MISSING and the total reads INCOMPLETE (a lower bound), never 0. A component "
        "of `electrical.json` that names its `body` is counted ONCE, in BUY; the others have a "
        "section of their own. Answers the totals and the gaps and writes the whole table to "
        "`build/bom.md` and `build/bom.csv`; changes nothing else."),
    "review": lambda: (
        "A REVIEW PACKET of one design as it stands, for a reader who did not build it (a "
        "subagent with a context of its own, or a person). This server has no model: it "
        "judges nothing and prepares what such a reader needs. Writes "
        "`build/review/<design>/packet.md` and PNG pictures and answers with them: the "
        "request (`brief`), `ATHENA.md`, the acceptance items and `project.toml` requirements "
        "measured again, bodies, parts and joint records, `check`'s findings, `held` with "
        "nothing stated as bonded, mass and bill of materials, each joint swept with balance "
        "and statics, and pictures (six sides, sections, cuts through bought and made parts, "
        "joints at their limits). It holds none of the program, its parameters or any reason "
        "given while building. It asks for findings with a place and a measurement, and no "
        "score; nothing here gates `done`. A measurement that could not be made reads NOT "
        "MEASURED. `pictures: false` sends the text and file names only. Seconds to minutes; "
        "the design must have been built in this server. Reads only: the design, its state "
        "and its file are unchanged."),
}


#: The one agent's system prompt tells it to `ask_user`; a client has no such
#: tool. Replaced by exact text so a change to the prompt fails loudly (the
#: test asserts nothing of `ask_user` is left).
_ASK = ("- Ask the person (`ask_user`) only when a size you cannot choose is "
        "missing. A\n  size they did not give is yours to choose; say what you "
        "chose. When the answer\n  is one of a few, pass them as `options`.\n")
_ASK_HERE = ("- Ask the person only when a size you cannot choose is missing. "
             "A size they\n  did not give is yours to choose; say what you "
             "chose.\n")


#: Claude Code cuts a server's `instructions` at about 2,000 characters (seen
#: 2026-11-26: the model quoted a truncation marker mid-paragraph, so it never
#: saw how `check`, `done` or `script` work). The MCP prompt is therefore the
#: one agent's cut to what fits, with each tool's own rules in its description
#: (which arrives whole). `test_athena_mcp` pins the length.
MCP_LIMIT = 1900

_BUILD_TYPED = """\
- Build with the action tools: each is one guarded operation, refused with the
  reason (the part unchanged) or done. Copy body names exactly; give `why`.
- When no action fits, `script` runs kernel Python as one step; declare in
  `expect` how the volume changes, and a script that misses is rolled back.
- To change what exists, `rewind` (numbers on the recipe), not a second copy.
"""


_PRODUCT = """\
You work in an engineering project through a CAD kernel. Millimetres, Z up.
- The folder this server started in is the PROJECT; a design is a FILE in it:
  `parts/<name>.py`, assemblies under `assemblies/`. Write and edit files with
  your own tools, then `build` them. `design` names the file a call is about
  (none: a scratch part). `project` first: files, stale builds, contract, wiring.
- Beyond one part: `interfaces`, `envelope`, `integrate`; `electrical`, `power`,
  `harness`; `check` with a `scope`, `bom`. Each description says what it measures.
- Numbers come from `state`, `measure`, `simulate`, `study`, not a picture. NOT MEASURED
  and INCOMPLETE are never a pass. Nothing refuses a result: you decide, and
  `done` only REPORTS what fails and ends the run. `accept` states requirements.
- `part` gives sourced sizes. A size not given is yours to choose; say so.
- Calls on different designs run at once: agents name their own `design`.
"""

_BUILD_PROGRAM = """\
- A design file is one FreeCAD Part program making the WHOLE design (bodies,
  parts, joints); a program that raises changes nothing. Numbers a person might
  change go in `P = {...}`. Build what a real one has, not the minimum that
  passes. Gears, hinges, threads: `catalog`, as `ops.<id>(...)`.
- `add_body(.., kind=)`: made (default), bought or hardware. `library_part(id)`
  is a real library part with interfaces; a stand-in says `library=`, `mass_g=`.
  `mount(body, on=, by=[screws])` makes a bought body its own part, so a joint
  it drives names that part.
"""


_HELD = """\
- `check` reports which bodies slide out (each slid 1.5 mm along every axis in
  its part, each joint's moving side too) and, screws out, which are sealed in.
  How you hold them is yours. Library screws and nuts (`library_part(id,
  length_mm=..)`) hold by thread; glue, press fits and snaps it cannot see are
  stated in an `accept` item of kind held (bonded, snap).
"""


#: The core set's lines in place of the ones that name tools it does not list:
#: the one short line that says more exist, so a model can tell the person.
_BEYOND = """\
- Beyond one part: `interfaces`, `envelope`, `integrate`; `electrical`, `power`,
  `harness`; `check` with a `scope`, `bom`. Each description says what it measures.
"""
_BEYOND_CORE = """\
- Beyond one part: `check` with a `scope`, `bom`. More tools (contract, wiring,
  studies): the person restarts the server with --tools all.
"""
_NUMBERS = "`state`, `measure`, `simulate`, `study`, not a picture"
_NUMBERS_CORE = "`state`, `measure`, `simulate`, not a picture"


def instructions(tools: str = ALL) -> str:
    """What a client reads first. `tools` as `mcp_tools`: `all` (the default
    here: the benchmark reads it in its own process) or `core`, which names
    only core tools and says in one line how to have the rest."""
    arm = research_arms.current()
    if arm:
        return research_arms.instructions(arm).replace(_ASK, _ASK_HERE)
    held = _HELD if one_agent.held_gate() else ""
    product = _PRODUCT
    if tools == CORE:
        product = product.replace(_BEYOND, _BEYOND_CORE).replace(_NUMBERS, _NUMBERS_CORE)
    if review_listed():
        product = product.replace("`check` with a `scope`, `bom`.",
                                  "`check` with a `scope`, `bom`, `review`.")
    if one_agent.authoring() == "actions":
        return product + _BUILD_TYPED + held
    return product + _BUILD_PROGRAM + held


DESIGN = {"type": "string",
          "description": ("The design this call is about: a file in the project, "
                          "as a path (`parts/base.py`) or a part's name (`base`, "
                          "which is `parts/base.py`). The FILE is the design. "
                          "Leave it out for a scratch design that lives only in "
                          "this server. Several agents sharing a server each "
                          "name their own.")}

#: `check`'s extra argument over MCP: what to measure (the one agent's own
#: `check`, which a research arm keeps, takes none).
CHECK_SCOPE = {"type": "string",
               "description": ("What to check: `project`, `assembly:<path>` (that assembly and "
                               "every design it places) or a design path (`parts/base.py`). "
                               "Leave it out for one design's own acceptance items (`design`).")}

#: The older way to name your own work, before a design was a file: a name that
#: is a scratch design and a run of its own. STILL ACCEPTED on every call (the
#: benchmark runners, `SWARM.md` and the tests use it) but no longer offered in
#: a tool's schema: `design` is.
_SESSION_ALIAS = "session"

_SESSION_NAME = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MAIN = "main"

#: Tools that read nothing of a design and need no kernel: answered without
#: opening a run, and never queued behind a design's calls.
STATELESS = ("part", "catalog", "search", "project", "init",
             "contract", "interfaces", "envelope", "electrical_show", "electrical", "power")

#: Every tool's MCP `annotations`, decided from what its handler does, and
#: pinned by `tests/test_athena_mcp.py` (every tool has an explicit entry, and
#: `tests/test_kernel_mcp_concurrent.py` checks each read-only one leaves the
#: design as it found it). `readOnlyHint: true` is what makes Claude Code run
#: the tool alongside its own other calls (measured 2026-11-29), so it is given
#: only where the design and the project are left exactly as they were.
#: What a tool keeps for ITSELF (the quote check's pages, the acceptance
#: measurements it reuses, a picture on disk) is not the design.
#: `destructiveHint: false` marks a writer that only adds; the rest replace.
#:
#:   build         no, adds   rebuilds one design from its file (the file is not touched)
#:   project       yes        reads the folder and this server's records
#:   init          no, adds   makes folders and a .gitignore line, never overwrites
#:   tool          read-only  why
#:   state         yes        reads the exact solids
#:   measure       yes        the kernel's measurements read and never write
#:   simulate      yes        a pose is computed, never applied; results kept
#:                            only in the kernel's own cache
#:   study         yes        variants are built in a kernel of their own; the design, its
#:                            file and its history are not changed
#:   render        yes        draws a picture file, changes nothing of the part
#:   check         no, adds   with `scope` it BUILDS stale designs (the kernel's part is
#:                            brought in line with the file; no file is touched) and
#:                            writes build/check.md and each design's check record.
#:                            Unlike `integrate`, which only reads a part somebody
#:                            else built, a check that may build changes what the
#:                            kernel holds, so it is not read-only (the cost: Claude
#:                            Code runs its own parallel `check` calls one at a time)
#:   bom           yes        measures a built assembly; writes only build/bom.md and
#:                            build/bom.csv, as `integrate` writes its report
#:   review        yes        measures and draws one design; writes only its packet
#:                            under build/review/ (or a temporary folder)
#:   part          yes        library lookup
#:   catalog       yes        text
#:   recipe        yes        returns the program
#:   search        yes        asks the web
#:   fetch         yes        reads a page (kept for the quote check)
#:   facts         yes        grades quotes against pages already fetched
#:   accept        no, adds   declares or revises acceptance items (never removes)
#:   program       no         replaces the whole design
#:   program_edit  no         replaces the whole design
#:   script        no         one guarded change
#:   rewind        no         changes the recipe and replays it
#:   undo          no         puts the previous program back
#:   done          no         ends the run and records it (ledger row)
#:   photo         no         sets the design's reference photo
#:   note, doc,    no         write the project's decisions, notes, components
#:   component, git           and history
#:   contract      yes        reads interfaces.json
#:   interfaces    no         declares and changes the contract file (an accepted
#:                            request REPLACES spec values, so not "adds only")
#:   envelope      no         sets or clears one part's box in the contract file
#:   integrate     yes        measures a built assembly; writes only its own report
#:                            under build/, as render writes its picture, and leaves
#:                            the design, the parts and the contract as they were
#:   electrical_show yes      reads electrical.json
#:   electrical    no         adds to, sets and removes entries of electrical.json (`set`
#:                            replaces a value and `remove` deletes, so not "adds only")
#:   power         yes        sums read from electrical.json; writes nothing
#:   harness       yes        straight-line lengths from electrical.json (with an assembly,
#:                            it reads that built assembly's part list); writes nothing
#:   begin         no         opens a run, may forget the part
#:   every action tool        no (each is one change to the part)
#:   research tools           read-only: briefs score runs run compare lessons
#:                            script_shapes edit_summary job; not: brief swarm
#:                            tests
ANNOTATIONS = {
    "state": {"readOnlyHint": True},
    "measure": {"readOnlyHint": True},
    "simulate": {"readOnlyHint": True},
    "study": {"readOnlyHint": True},
    "render": {"readOnlyHint": True},
    "review": {"readOnlyHint": True},
    "check": {"readOnlyHint": False, "destructiveHint": False},
    "bom": {"readOnlyHint": True},
    # writes a file under build/export/ and changes nothing in the design, as
    # `render` writes its picture
    "export": {"readOnlyHint": True},
    "part": {"readOnlyHint": True},
    "catalog": {"readOnlyHint": True},
    "recipe": {"readOnlyHint": True},
    "search": {"readOnlyHint": True},
    "fetch": {"readOnlyHint": True},
    "facts": {"readOnlyHint": True},
    "accept": {"readOnlyHint": False, "destructiveHint": False},
    "program": {"readOnlyHint": False},
    "program_edit": {"readOnlyHint": False},
    "script": {"readOnlyHint": False},
    "rewind": {"readOnlyHint": False},
    "undo": {"readOnlyHint": False},
    "done": {"readOnlyHint": False},
    "photo": {"readOnlyHint": False},
    "note": {"readOnlyHint": False, "destructiveHint": False},
    "doc": {"readOnlyHint": False},
    "component": {"readOnlyHint": False, "destructiveHint": False},
    "git": {"readOnlyHint": False},
    "begin": {"readOnlyHint": False},
    "build": {"readOnlyHint": False, "destructiveHint": False},
    # writes parts/<stem>.py only when it is absent or one `import` wrote, then builds
    "import": {"readOnlyHint": False, "destructiveHint": False},
    "project": {"readOnlyHint": True},
    "init": {"readOnlyHint": False, "destructiveHint": False},
    "contract": {"readOnlyHint": True},
    "interfaces": {"readOnlyHint": False},
    "envelope": {"readOnlyHint": False},
    "integrate": {"readOnlyHint": True},
    "electrical_show": {"readOnlyHint": True},
    "electrical": {"readOnlyHint": False},
    "power": {"readOnlyHint": True},
    "harness": {"readOnlyHint": True},
    "intent": {"readOnlyHint": False, "destructiveHint": False},
    "critique": {"readOnlyHint": False, "destructiveHint": False},
    # the research tools (`--dev`)
    "briefs": {"readOnlyHint": True}, "score": {"readOnlyHint": True},
    "runs": {"readOnlyHint": True}, "run": {"readOnlyHint": True},
    "compare": {"readOnlyHint": True}, "lessons": {"readOnlyHint": True},
    "script_shapes": {"readOnlyHint": True}, "edit_summary": {"readOnlyHint": True},
    "job": {"readOnlyHint": True},
    "brief": {"readOnlyHint": False}, "swarm": {"readOnlyHint": False},
    "tests": {"readOnlyHint": False, "destructiveHint": False},
}


#: WHICH TOOLS A PERSON'S SERVER LISTS (TOOL_SURFACE.md, 2026-12-13). Research
#: runs showed models call few of the tools they are offered, and every listed
#: tool costs context and blurs the choice, so a person's server lists the CORE
#: set by default and the rest with `--tools all` (or `AI_CAD_TOOLS=all`).
#: A tier decides what is LISTED, never what can run: a tool left out still
#: answers a call made by name. One line per tool; a NEW TOOL IS ONE LINE HERE
#: (`test_athena_mcp` refuses a listed tool with no line, as it does for
#: ANNOTATIONS). A name with no line (a catalog action in the typed mode, a
#: research arm's own tool, `--dev`'s research tools) is core.
#:
#:   core          why a design session needs it on turn one
#:   engineering   a project beyond one part, an older way to edit, or the web
TOOL_TIER = {
    "project": "core",          # the first read: files, stale builds, what to do next
    "init": "engineering",      # three folders a coding harness makes itself
    "build": "core",            # a design is a file; this makes it
    "import": "core",           # another CAD's STEP, made a design the checks act on
    "program": "engineering",   # the design as code, for a client with no file tools: a
                                # coding harness writes `parts/<name>.py` and calls `build`
    "program_edit": "engineering",  # part of it, likewise
    "state": "core",            # the numbers of what was built
    "render": "core",           # the only way to see it
    "measure": "core",          # gaps, overlaps, walls, sections: the commonest questions
    "simulate": "core",         # every machine and strength question (2-5 calls a run, REPORT.md)
    "check": "core",            # the acceptance list and the project's requirements, measured
    "accept": "core",           # states what the part must be
    "done": "core",             # ends the run and reports what fails
    "part": "core",             # sourced sizes of real parts: no dimension from memory
    "catalog": "core",          # gears, hinges, threads as `ops.<id>()` in a program
    "bom": "core",              # what to make and buy, and the mass
    "export": "core",           # the part as STEP, STL or 3MF: how it leaves for a slicer or CAD
    "review": "core",           # a packet for a reader that did not build it
    "intent": "core",           # AI_CAD_DESIGN_REVIEW=1 only: listed when asked for
    "critique": "core",
    "study": "engineering",     # parameter sweeps: rebuilds a design per value
    "contract": "engineering",  # interfaces.json between parts (agent teams)
    "interfaces": "engineering",
    "envelope": "engineering",
    "integrate": "engineering",  # an assembly against its contract
    "electrical_show": "engineering",  # electrical.json and its sums
    "electrical": "engineering",
    "power": "engineering",
    "harness": "engineering",
    "script": "engineering",    # the typed mode's escape hatch (core there, TYPED_CORE)
    "rewind": "engineering",    # a design is a file: editing `P` and `build` does it
    "undo": "engineering",      # likewise (git, or the previous program)
    "recipe": "engineering",    # the file's text, for a client that cannot read files
    "search": "engineering",    # the web; 0 of every logged research turn called it
    "fetch": "engineering",
    "facts": "engineering",
    "photo": "engineering",     # a reference photo for a design
    "component": "engineering",  # publishes a part the person uses to the project
}

#: In the typed authoring mode (`AI_CAD_AUTHORING=actions`) a design is changed
#: by the catalog's action tools, `script` and `rewind`, which its instructions
#: name: those are core there.
TYPED_CORE = ("script", "rewind")


def tier_of(name: str) -> str:
    """`core` or `engineering` (a tool with no line is core)."""
    if name in TYPED_CORE and one_agent.authoring() == "actions":
        return "core"
    return TOOL_TIER.get(name, "core")


def tool_set(named: str | None = None, *, dev: bool = False, run_dir=None) -> str:
    """The set a server lists. `--tools` (*named*) when given; else `all` for
    a research arm, `--dev` and a runner's `--run-dir`, so every measurement
    lists exactly what it listed before tiers (an inherited `AI_CAD_TOOLS`
    changes none of them); else `AI_CAD_TOOLS`, else `core`."""
    if named:
        return named if named in TOOL_SETS else CORE
    if research_arms.current() or dev or run_dir:
        return ALL
    value = os.environ.get("AI_CAD_TOOLS", "").strip().lower()
    return value if value in TOOL_SETS else CORE


def more_tools_line(listed: int, total: int) -> str:
    """The one line that says tools were left out and how to have them."""
    return (f"Tools: the core {listed} of {total}. The others (the contract between parts, "
            "the electrical record, parameter studies, rewind/undo, web research) come with "
            "the server started with --tools all (or AI_CAD_TOOLS=all); tell the person.")


def annotations_for(name: str) -> dict:
    """A tool's annotations: its entry above, else (a catalog action, a
    research arm's own tool) a tool that changes the part."""
    return dict(ANNOTATIONS.get(name) or {"readOnlyHint": False})


#: Tools that are about the project or the library, not one design.
PROJECT_LEVEL = ("project", "init", "part", "catalog", "search",
                 "contract", "interfaces", "envelope", "electrical_show", "electrical", "power")


def _with_design(tool: dict, core: bool = False) -> dict:
    tool = copy.deepcopy(tool)
    name = tool["name"]
    if name not in PROJECT_LEVEL:
        tool["inputSchema"].setdefault("properties", {})["design"] = DESIGN
    if core and name in CORE_DESCRIPTIONS:
        tool["description"] = CORE_DESCRIPTIONS[name]()
    elif name in MCP_DESCRIPTIONS:
        tool["description"] = MCP_DESCRIPTIONS[name]
    elif name in MCP_PREFIX:
        tool["description"] = MCP_PREFIX[name] + tool["description"]
    tool["annotations"] = annotations_for(name)
    return tool


def mcp_tools(dev: bool = False, tools: str = ALL) -> list[dict]:
    """`one_agent.tools()` in MCP's shape, plus `begin` and `render`, and with
    `dev` the research tools (`athena_research.py`). Every design-level tool
    takes an optional `design` and every tool carries its `annotations`.
    `tools` is the set (`TOOL_TIER`): `all` (the default here, so every caller
    in this process, the benchmark's included, sees what it always saw) or
    `core`, the product's default, chosen by the server (`tool_set`), with the
    core tools' tighter descriptions. A research arm ignores it."""
    listed = _all_tools(dev)
    if tools != CORE or research_arms.current():
        return [_with_design(t) for t in listed]
    return [_with_design(t, core=True) for t in listed if tier_of(t["name"]) == "core"]


def _all_tools(dev: bool) -> list[dict]:
    arm = research_arms.current()
    # `begin` (the run ceremony) is gone from the product: a run opens at the
    # first call and is recorded per change. A research arm is measured as it
    # was, with `begin` and without the project tools.
    tools = [BEGIN] if arm else [PROJECT, INIT, BUILD, IMPORT, CONTRACT, INTERFACES, ENVELOPE,
                                 INTEGRATE, BOM, ELECTRICAL_SHOW, ELECTRICAL, POWER, HARNESS]
    # A research arm filters the product list as it stood when the research
    # ran (the typed catalog and `script`); the product builds with `program`.
    for tool in one_agent.tools("actions" if arm else None):
        if tool["name"] in LEFT_OUT or (arm and tool["name"] == "study"):
            continue        # a research arm is measured as it was, without `study`
        schema = tool["input_schema"]
        if tool["name"] == "check" and not arm:
            schema = {**schema, "properties": {**schema.get("properties", {}), "scope": CHECK_SCOPE}}
        tools.append({"name": tool["name"], "description": tool["description"],
                      "inputSchema": schema})
    tools.append(RENDER)
    if not arm:
        tools.append(EXPORT)
    if review_listed():
        tools.append(REVIEW)
    if arm:
        # A research arm (CAD_RESEARCH.md): the harness tools plus the arm's
        # own way to build. Never with the research tools.
        tools = research_arms.tools(arm, tools)
    elif dev:
        tools += athena_research.TOOLS
    return tools


class _Here(threading.local):
    """What THIS THREAD's call is doing (several calls run at once): the design
    it is about (`slot`), the designs placed so far by the program it is
    building (`used`, `{rel, tree_sha, outcome, seconds}`) and the files being
    built by it right now, outermost first (`stack`, how a cycle is seen)."""

    def __init__(self):
        self.used: list = []
        self.stack: list = []
        #: another CAD's files read for the program being built (`import_step`):
        #: {rel, sha256, outcome, seconds, manifest}
        self.imported: list = []


class _SlotLock:
    """A design's lock. Used as `with lock:` it is EXCLUSIVE and reentrant, as
    the RLock it replaces was, and it also waits for the shared calls running
    on the design to finish. `lock.shared()` is for a read (`measure`, `check`
    ...): any number run at once, none beside an exclusive call (SPEED.md)."""

    def __init__(self):
        self._lock = threading.RLock()
        self._cv = threading.Condition(threading.Lock())
        self._readers = 0

    def __enter__(self):
        with timing.waiting("lock"):
            self._lock.acquire()
            with self._cv:
                while self._readers:
                    self._cv.wait()
        return self

    def __exit__(self, *exc):
        self._lock.release()
        return False

    @contextlib.contextmanager
    def shared(self):
        with timing.held(self._lock, "lock"):   # waits for an exclusive call
            with self._cv:
                self._readers += 1
        try:
            yield
        finally:
            with self._cv:
                self._readers -= 1
                self._cv.notify_all()


class _Slot:
    """One session's run: what the server used to hold once."""

    def __init__(self, name: str, design_id: str, tmp: Path,
                 file: project_files.DesignFile | None = None):
        self.name = name
        self.design_id = design_id
        self.tmp = tmp
        #: The design's file when it has one (`design` named it), else None: a
        #: scratch design that lives only in this server.
        self.file = file
        #: What is said of this design in a run folder and a picture's name.
        self.label = file.ref.slug if file is not None else name
        self.stack: contextlib.ExitStack | None = None
        self.state: one_agent._Run | None = None
        self.run = None
        self.ctx = None
        self.brief_name: str | None = None
        self.arm = research_arms.ArmState()
        #: One call at a time on a session, whatever calls it. The lane in
        #: `mcp_stdio` already queues them in arrival order; this is what keeps
        #: a caller that bypasses it (`handle` from two threads) honest.
        self.lock = _SlotLock()
        #: Opening the run on a design's first call, once, when several shared
        #: calls arrive together.
        self.open_lock = threading.Lock()
        #: A precompute in flight for this design (`precompute.py`).
        self.pre = None
        #: Said at the front of the next answer: a call on this session was
        #: cancelled while the kernel was working on it.
        self.cancel_note = ""
        #: What the last `build` of this design did: "built", "unchanged",
        #: "failed" (read by an assembly that places the design).
        self.last_build = ""

    # The research tools ask their context for these.
    def scores_dir(self) -> Path:
        return self._folder("scores")

    def jobs_dir(self) -> Path:
        return self._folder("jobs")

    def _folder(self, name: str) -> Path:
        here = workspace.current()
        folder = (here / name) if here is not None else (self.tmp / name)
        folder.mkdir(parents=True, exist_ok=True)
        return folder


def _clean_stale_pools(parent: Path) -> None:
    """Remove the kernel folders of servers that died without cleaning up."""
    if not parent.is_dir():
        return
    for old in parent.iterdir():
        # Never `os.kill(pid, 0)`: on Windows that TERMINATES the process
        # (portable.pid_alive). Only a process known to be gone is cleaned up.
        if old.name.isdigit() and portable.pid_alive(int(old.name)) is False:
            shutil.rmtree(old, ignore_errors=True)


class _KernelOf:
    """The kernel a session's design lives in, found (and started) only when
    something first asks it for anything, so a call that never reaches the CAD
    (a refused `begin`, a research tool) starts no process."""

    def __init__(self, server, design_id: str):
        self._server, self._design = server, design_id
        self._member = None

    def _get(self):
        if self._member is None:
            self._member = self._server.pool().home(self._design)
        return self._member

    def request(self, kind, **fields):
        """Every kernel request of a call on this design. With the speed-ups
        (`kernel_reads.py`) a read may be answered by a copy or by the cache;
        any other request moves the design's write counter first."""
        server = self._server
        if not server._speedy():
            return self._get().request(kind, **fields)
        return server.reads.request(self._get, kind, **fields)

    def __getattr__(self, name):
        return getattr(self._get(), name)


class AthenaServer(StdioServer):
    SERVER = {"name": "athena", "version": "2"}

    def __init__(self, pl=pipeline, session_id: str | None = None,
                 dev: bool = False, tools: str | None = None):
        self.pl = pl
        self.session_id = session_id or f"mcp-{uuid.uuid4().hex[:8]}"
        self.dev = dev
        named = os.environ.get("ATHENA_RUN_DIR", "").strip()
        #: Where a finished run's part and joints are written for a runner.
        self.run_dir = Path(named) if named else None
        #: The tools this server LISTS (`TOOL_TIER`): `core` for a person's
        #: server, `all` for `--tools all`, `--dev`, `--run-dir` and an arm.
        self.tools = tool_set(tools, dev=dev, run_dir=self.run_dir)
        self.tmp = Path(tempfile.mkdtemp(prefix="athena-mcp-"))
        self.slots: dict[str, _Slot] = {}
        self._slots_lock = threading.Lock()
        #: The session THIS THREAD's call is about (several calls run at once).
        self._here = _Here()
        self._pool: kernel_pool.KernelPool | None = None
        self._pool_lock = threading.Lock()
        #: Reads on copies, the cache and the precompute (`kernel_reads.py`);
        #: the read copies' own kernels, made on first use.
        self._copies: kernel_pool.KernelPool | None = None
        self.reads = kernel_reads.Reads(self.copy_pool)
        self.cur = self._slot(MAIN)
        self.INSTRUCTIONS = instructions(self.tools)
        # The project is the folder the client started the server in (Claude
        # Code starts it in the person's project): its ATHENA.md rules, its git,
        # its notes and components. A caller that already named one keeps it, and
        # Intuition CAD's own checkout is never a person's project.
        here = Path.cwd().resolve()
        if (getattr(pl, "_project_folder", None) is None and hasattr(pl, "use_project")
                and here != Path(__file__).resolve().parent):
            runtime.use_project(str(here))
        # An installed copy asks, at most once a day and in the background,
        # whether a newer release exists (`updates.py`); `project` says so.
        updates.warm()
        #: Anonymous counts of the tools used (`telemetry.py`, PRIVACY.md).
        self.usage = telemetry.Usage()

    def handle(self, message: dict) -> dict | None:
        if message.get("method") == "initialize":
            self.usage.started((message.get("params") or {}).get("clientInfo"))
        return super().handle(message)

    def _call(self, params: dict) -> dict:
        began, bad = time.monotonic(), True
        try:
            result = super()._call(params)
            bad = bool(result["isError"])
            return result
        finally:
            # `serve` and `handle` let only a listed tool's name get here.
            self.usage.count(str(params.get("name")), bad, time.monotonic() - began)

    # The one session most callers have, as the attributes the server used to
    # have; the tests and `_open` read them. Per thread: calls run at once.
    cur = property(lambda self: getattr(self._here, "slot", None) or self._slot(MAIN),
                   lambda self, slot: setattr(self._here, "slot", slot))
    state = property(lambda self: self.cur.state)
    run = property(lambda self: self.cur.run)
    ctx = property(lambda self: self.cur.ctx)

    def _slot(self, name: str,
              ref: project_files.DesignRef | None = None) -> _Slot:
        with self._slots_lock:
            slot = self.slots.get(name)
            if slot is None:
                if ref is not None:
                    # Kernel ids are per server process (a restarted server
                    # never meets a stale session of its own); the FILE is the
                    # identity that lasts.
                    design = f"{self.session_id}.f-{project_files.sha(ref.rel)[:10]}"
                    slot = _Slot(name, design, self.tmp, project_files.DesignFile(ref))
                else:
                    design = (self.session_id if name == MAIN
                              else f"{self.session_id}.{name}")
                    slot = _Slot(name, design, self.tmp)
                self.slots[name] = slot
            return slot

    @staticmethod
    def _project_folder():
        return getattr(runtime, "_project_folder", None)

    def _named(self, arguments: dict, pop: bool = True):
        """Which design a call is about: `(slot name, ref, error)`. A `design`
        is a file in the project; the older `session` is a scratch design of
        that name (kept so existing clients work); neither is the default
        scratch design. With both, `design` wins."""
        get = arguments.pop if pop else arguments.get
        design, session = get("design", None), get(_SESSION_ALIAS, None)
        # `integrate` names its design `assembly`: the same thing (a file)
        alias = get("assembly", None)
        if design in (None, "") and alias not in (None, ""):
            design = alias
        if design not in (None, ""):
            try:
                ref = project_files.resolve(self._project_folder(), design)
            except project_files.DesignError as exc:
                return MAIN, None, str(exc)
            return f"file:{ref.rel}", ref, ""
        if session in (None, ""):
            return MAIN, None, ""
        if not isinstance(session, str) or not _SESSION_NAME.match(session):
            return MAIN, None, ("`session` is letters, digits, `_` and `-`, up "
                                "to 32 characters.")
        return session, None, ""

    # ── kernels: one process per design being worked on ─────────────────────

    def pool(self) -> kernel_pool.KernelPool:
        """The server's kernels, made on first use. Their folders are under
        the workspace (`mcp-kernels/<pid>/k0/...`), so two servers never share
        a FreeCAD settings folder, and are removed with the server."""
        with self._pool_lock:
            if self._pool is None:
                parent = kernel_client.private_home().parent / "mcp-kernels"
                _clean_stale_pools(parent)
                root = parent / str(os.getpid())
                root.mkdir(parents=True, exist_ok=True)
                # Registered BEFORE the pool, so it runs AFTER the pool's own
                # shutdown (atexit is last in, first out).
                atexit.register(shutil.rmtree, root, ignore_errors=True)
                self._pool = kernel_pool.KernelPool(
                    size=kernel_pool.server_pool_size(), root=root)
                # a kernel started ahead of the next design (SPEED.md)
                self._pool.keep_spare = self._speedy() and kernel_reads.warm_on()
            return self._pool

    def _kernel_of(self, design: str):
        """The lazy kernel handle of a design id (for a precompute's thread)."""
        return _KernelOf(self, design)

    def _speedy(self) -> bool:
        """The speed-ups apply: a person's server. A research arm and a runner's
        `--run-dir` are measured as they were."""
        return (kernel_reads.enabled() and self.run_dir is None
                and research_arms.current() is None)

    def copy_pool(self) -> kernel_pool.KernelPool:
        """The kernels that hold copies of designs for reads, up to
        `AI_CAD_READ_KERNELS`; their folders are under the pool's."""
        with self._pool_lock:
            copies = self._copies
        if copies is None:
            root = self.pool().root / "copies"
            with self._pool_lock:
                if self._copies is None:
                    self._copies = kernel_pool.KernelPool(
                        size=max(1, kernel_reads.copies_cap()), root=root)
                copies = self._copies
        return copies

    @contextlib.contextmanager
    def _aim(self, slot: _Slot):
        """Aim this thread's kernel requests at *slot*'s design, in the
        kernel that design lives in (`KernelPool.home`). Thread-local both
        ways: another call's `use_design` or kernel never moves this one's."""
        lazy = _KernelOf(self, slot.design_id)
        with llm.scoped_design(), kernel_client.using(lazy):
            llm.use_design(slot.design_id)
            yield lazy

    def _select(self, name: str, ref=None) -> _Slot:
        """Make *name* the design this thread's call is about."""
        self.cur = self._slot(name, ref)
        return self.cur

    # ── the run ─────────────────────────────────────────────────────────────

    def _open(self, brief: str, new_design: bool = False,
              slot: _Slot | None = None) -> None:
        """Open a run as the app's `one_agent.turn` once did, with no model loop
        (the loop went with the app, MCP_ONLY.md; the client is the model).
        Inside `_aim` (it asks the kernel for the state)."""
        pl, slot = self.pl, slot or self.cur
        sess = runtime.get_session(slot.design_id)
        if new_design:
            sess.start_new_design(brief)
        ctx, new = one_agent.begin_turn(pl, brief, sess)
        stack = contextlib.ExitStack()
        try:
            run = stack.enter_context(runtime._metered_run(
                ctx.brief, None, session=sess, ctx=ctx, clean_document=new))
        except BaseException:
            stack.close()
            raise
        slot.stack, slot.ctx, slot.run = stack, ctx, run
        slot.state = one_agent._Run(pl, ctx, run, sess)
        slot.state.client_asks = True       # the client asks the person itself
        if self._speedy():
            slot.state.spawn = self._spawn  # a check's measurements at once
        slot.state.file = slot.file         # the design's file, if it has one
        # ...and decides when it is done. A research ARM is measured as it was
        # (its `done` still refuses), so only the product reports.
        slot.state.client_decides = research_arms.current() is None
        one_agent.start_stage(pl, ctx)

    def _close(self, slot: _Slot | None = None) -> None:
        """End the run: how it ended, the outcome, the ledger row, the save.
        Inside `_aim`."""
        slot = slot or self.cur
        stack, state, ctx, run = slot.stack, slot.state, slot.ctx, slot.run
        slot.stack = slot.state = slot.ctx = slot.run = None
        if stack is None:
            return
        if self.run_dir is not None:
            try:
                self._write_output(slot, state, ctx)
            except Exception as exc:   # noqa: BLE001 — a runner reads run_output.json
                print(f"athena_mcp: could not write the run's output: {exc}", file=sys.stderr)
        try:
            one_agent.conclude(self.pl, state, ctx)
            run.summary = state.summary
        finally:
            stack.close()

    def _write_output(self, slot: _Slot, state, ctx) -> None:
        """The finished design for a runner (`run_output.py`). Never a tool."""
        folder = self.run_dir if slot.name == MAIN else self.run_dir / slot.label
        arm = research_arms.current()
        if arm:
            import json
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "arm.json").write_text(json.dumps(
                research_arms.summary(arm, slot.arm)) + "\n", encoding="utf-8")
        run_output.write(folder, session=slot.name, design_id=slot.design_id,
                         finished=bool(state is not None and state.finished),
                         brief=getattr(ctx, "brief", "") or "")

    # ── tools ───────────────────────────────────────────────────────────────

    def tool_list(self) -> list[dict]:
        return self._for_runner(mcp_tools(self.dev, self.tools))

    def _for_runner(self, tools: list[dict]) -> list[dict]:
        if self.run_dir is not None:
            # a benchmark run (`--run-dir`) is measured as it was, with no
            # tool that writes a part file: the run folder's own `part.step`
            # is written when the run ends, through no tool
            tools = [t for t in tools if t["name"] not in ("export", "import")]
        return tools

    def _known(self, name) -> bool:
        """A tool outside the listed set still runs when called by name: the
        set decides what a model reads, not what the server can do."""
        return name in {t["name"] for t in self._for_runner(mcp_tools(self.dev, ALL))}

    def lane_key(self, name: str, arguments: dict):
        """Calls on one design queue; different designs, and the tools that
        need no design, do not (see CONCURRENCY above)."""
        if self._is_stateless(name, arguments) and not research_arms.current():
            return None
        if self._scoped_check(name, arguments):
            # it walks several designs, taking each one's lock in turn
            return None
        slot_name, _, error = self._named(dict(arguments or {}))
        return ("design", MAIN if error else slot_name)

    #: The calls that only read the design: they run beside each other (and,
    #: when the home kernel is busy, on copies of the design), never beside a
    #: call that changes it. `check` without a scope builds nothing.
    SHARED = ("measure", "simulate", "state", "render", "check")

    def _shared_call(self, name: str, arguments) -> bool:
        return (name in self.SHARED and self._speedy() and kernel_reads.parallel_reads_on()
                and not self._scoped_check(name, arguments)
                and not self._is_stateless(name, arguments))

    def lane_shared(self, name: str, arguments: dict) -> bool:
        return self._shared_call(name, arguments or {})

    @staticmethod
    def _is_stateless(name: str, arguments) -> bool:
        """A tool that needs no design and no kernel: the project's files only.
        `harness` is one until it is given a built assembly to check seats against."""
        if name in STATELESS:
            return True
        return name == "harness" and not any(
            (arguments or {}).get(k) not in (None, "") for k in ("assembly", "design", _SESSION_ALIAS))

    @staticmethod
    def _scoped_check(name: str, arguments) -> bool:
        """`check` with a `scope`: the project-level check (`_check_scope`)."""
        return (name == "check" and not research_arms.current()
                and (arguments or {}).get("scope") not in (None, ""))

    def cancelled_call(self, name: str, arguments: dict, started: bool) -> None:
        """A cancelled call that had begun may have left a change in the kernel
        that this server never saw finish: say so with the next answer."""
        if not started or annotations_for(name).get("readOnlyHint") or name == "check":
            return                       # a check changes no design (a build it ran is a file's)
        slot_name, _, error = self._named(dict(arguments or {}))
        slot = self.slots.get(MAIN if error else slot_name)
        if slot is not None:
            slot.cancel_note = (
                f"(An earlier `{name}` on this design was cancelled while the "
                "kernel was running it. A step already sent finishes there, so "
                "the part may include its change; `state` shows what is true.)")

    def _poll_for(self, name: str):
        """The checkpoint `llm.raise_if_cancelled` runs while this call waits on
        the kernel: stop waiting if the client cancelled, else a heartbeat."""
        ctx = mcp_stdio.current()
        if ctx is None:
            return None, None

        def poll():
            if ctx.cancelled.is_set():
                raise llm.PipelineCancelled("cancelled by the client")
            ctx.beat(f"{name}: waiting on the CAD kernel")

        def note(message, done=None, total=None):
            ctx.progress(message, done, total)

        return poll, note

    def call_tool(self, name: str, arguments: dict):
        arguments = dict(arguments or {})
        stateless = self._is_stateless(name, arguments)
        slot_name, ref, error = self._named(arguments)
        if error:
            return [text_block(error)], True
        arm = research_arms.current()
        if stateless and not arm:
            return self._stateless(name, arguments)
        if self._scoped_check(name, arguments):
            return self._check_scope(arguments)
        if name == "import" and not arm:
            return self._import({**arguments, **({"design": ref.rel} if ref else {})})
        slot = self._select(slot_name, ref)
        poll, note = self._poll_for(name)
        self._here.used = []
        self._here.imported = []
        self._here.stack = [slot.file.ref.rel] if slot.file is not None else []
        speedy = self._speedy()
        shared = speedy and self._shared_call(name, arguments)
        pre = slot.pre
        if pre is not None and not pre.started.is_set():
            pre.cancelled.set()     # a call at once: the model did not think
        with (slot.lock.shared() if shared else slot.lock):
            llm.set_call_hooks(poll, note)
            try:
                with self._aim(slot), program_recipe.using_designs(
                        self._resolve_use, importer=self._resolve_import), \
                        self.reads.mode("balance" if shared else "home", slot.design_id):
                    if speedy:
                        self._here.carry = self._carry()
                    if shared and slot.state is None:
                        with timing.held(slot.open_lock, "lock"):
                            if slot.state is None:
                                self._open("(no request given; opened by a tool call)")
                    blocks, bad = self._call_on(slot, name, arguments, arm)
                    if speedy and not shared and not bad:
                        self._precompute_after(slot, name)
            finally:
                self._here.carry = None
                llm.set_call_hooks(None, None)
        if slot.cancel_note and blocks and blocks[0].get("type") == "text":
            blocks = [text_block(slot.cancel_note + "\n" + blocks[0]["text"])] + blocks[1:]
            slot.cancel_note = ""
        return blocks, bad

    # ── speed: work on copies, and work done ahead (SPEED.md) ───────────────

    def _carry(self):
        """A function that runs another function on ANOTHER thread as this
        thread's call would: the same design, kernel, hooks and read mode."""
        design = llm.active_design()
        kernel = getattr(kernel_client._local, "kernel", None)
        poll = getattr(llm._call_hooks, "poll", None)
        progress = getattr(llm._call_hooks, "progress", None)
        mode = self.reads.snapshot_mode()
        record = timing.current()

        def run(fn):
            with contextlib.ExitStack() as stack:
                stack.enter_context(llm.scoped_design())
                if kernel is not None:
                    stack.enter_context(kernel_client.using(kernel))
                stack.enter_context(self.reads.adopt(mode))
                stack.enter_context(timing.within(record))
                llm.use_design(design)
                llm.set_call_hooks(poll, progress)
                self._here.carry = run_with
                try:
                    return fn()
                finally:
                    self._here.carry = None
                    llm.set_call_hooks(None, None)

        run_with = run
        return run

    def _spawn(self, fn):
        """`_Run.spawn`: start *fn* on a thread of its own, as this call would
        run it, and give back a function that waits for its value. Outside a
        call's own thread (or with the speed-ups off) it runs *fn* now."""
        carry = getattr(self._here, "carry", None)
        if carry is None or not kernel_reads.parallel_reads_on():
            return one_agent._now(fn)
        box: dict = {}

        def work():
            try:
                box["value"] = carry(fn)
            except BaseException as exc:   # noqa: BLE001 — handed to the joiner
                box["error"] = exc

        thread = threading.Thread(target=work, name="mcp-read", daemon=True)
        thread.start()

        def join():
            thread.join()
            if "error" in box:
                raise box["error"]
            value = box["value"]
            return list(value) if isinstance(value, list) else value

        return join

    #: A call that changes the design, after which its facts are measured ahead.
    PRECOMPUTE_AFTER = ("build", "program", "program_edit", "undo", "rewind", "script")

    def _precompute_after(self, slot: _Slot, name: str) -> None:
        """After a write that succeeded, start measuring on copies what is
        usually asked next (`precompute.py`). Never raises, never waits."""
        if (name not in self.PRECOMPUTE_AFTER or not kernel_reads.precompute_on()
                or slot.state is None or not (slot.state.ctx.state or {}).get("bodies")):
            return
        try:
            precompute.start(self, slot, slot.state)
        except Exception as exc:   # noqa: BLE001 — a head start is never worth a failed call
            print(f"athena_mcp: precompute not started: {exc}", file=sys.stderr)

    def _stateless(self, name: str, arguments: dict):
        """`part`, `catalog`, `search`, `project` and `init` need no design: no
        run and no kernel."""
        if name == "part":
            text, bad = one_agent.part_answer(arguments)
        elif name == "project":
            text, bad = self._project()
        elif name == "init":
            text, bad = self._init(arguments)
        elif name in ("contract", "interfaces", "envelope"):
            text, bad = self._contract_tool(name, arguments)
        elif name in ("electrical_show", "electrical", "power", "harness"):
            text, bad = self._electrical_tool(name, arguments)
        else:
            text, bad = agent_tools.HANDLERS[name](None, arguments)
        text = one_agent._clip(text, max(agent_tools.RESULT_CHARS.get(name, 0),
                                         project_files.BIG_ANSWER_CHARS))
        return [text_block(text)], bad

    def _fit(self, text: str, name: str, slot: _Slot) -> str:
        """An answer as a reply: the ONE place a reply over MCP is sized
        (FULL_ANSWERS.md §1; every handler answers whole). Claude Code cuts a
        result at 25,000 tokens, so a reply holds up to `BIG_ANSWER_CHARS`; a
        longer one is written whole under `build/` in the project and the reply
        names the file."""
        limit = max(agent_tools.RESULT_CHARS.get(name, 0), project_files.BIG_ANSWER_CHARS)
        if len(text) <= limit:
            return text
        root = project_files.project_root(self._project_folder())
        if root is not None:
            return project_files.big_answer(root, f"{name}-{slot.label}.txt", text)
        # No project to write it to: the head is kept (an answer says its
        # summary first) and the cut is said.
        return (text[:limit] + f"\n...(cut at {limit:,} of {len(text):,} characters: "
                "start the server in a project folder to have the whole answer "
                "written under build/)")

    # tools that read a design and say so when its file has moved on
    _NOTES_STALE = ("state", "measure", "simulate", "check")

    def _call_on(self, slot: _Slot, name: str, arguments: dict, arm):
        if name == "render":
            return self._render(arguments)
        if name == "integrate":
            return self._integrate(slot, arguments)
        if name == "harness":
            return self._harness(slot, arguments)
        if name == "bom":
            return self._bom(slot)
        if name == "export" and self.run_dir is None:
            return self._export(slot, arguments or {})
        if name == "review" and review_listed():
            return self._review(slot, arguments)
        if name == "begin":
            return self._begin(arguments)
        if name == "brief":
            return self._brief(arguments)
        if name in athena_research.HANDLERS:
            if not self.dev:
                return [text_block(f"`{name}` is a research tool: start the "
                                   "server with --dev.")], True
            text, bad = athena_research.HANDLERS[name](arguments, slot)
            return [text_block(text)], bad
        if arm and not any(t["name"] == name for t in self.tool_list()):
            return [text_block(f"There is no tool `{name}`.")], True
        if slot.state is None:
            self._open("(no request given; opened by a tool call)")
        state = slot.state
        state.calls += 1
        file = slot.file
        answer = research_arms.handle(arm, slot.arm, state, name, arguments) if arm else None
        if name == "build" and not arm:
            text, bad = self._build(slot, state)
        elif answer is not None:
            text, bad = answer
        else:
            text, bad = state.dispatch(
                SimpleNamespace(name=name, input=arguments))
            if arm:
                research_arms.after_product_tool(arm, state, name, bad)
            if file is not None and not bad:
                if name in ("program", "program_edit", "undo", "rewind"):
                    self._record_build(slot, state)
                elif name in self._NOTES_STALE:
                    note = self._staleness(file)
                    text = f"{note}\n{text}" if note else text
        if file is not None and name in ("check", "done") and not bad:
            self._record_check(slot, state, name)
        text = self._fit(text, name, slot)
        if state.finished:
            summary = state.summary
            self._close(slot)
            text = f"{text}\n{summary}"
        blocks = [text_block(text)]
        picture = state.take_picture() if hasattr(state, "take_picture") else None
        if picture is not None and Path(picture).exists():
            # A tool that shows the model something (`photo`): MCP's own image.
            kind = "image/jpeg" if str(picture).lower().endswith((".jpg", ".jpeg")) else "image/png"
            blocks.append({"type": "image", "mimeType": kind, "data": base64.b64encode(
                Path(picture).read_bytes()).decode("ascii")})
        return blocks, bad

    # ── designs as files ────────────────────────────────────────────────────

    def _record_build(self, slot: _Slot, state, seconds: float = 0.0):
        """Note what the design's file built: in memory (it keys the next
        build), and under `build/` for `project` and other server processes.
        Returns (the record, the lines saying how it differs from the build
        before, from this process's or else the last one on disk)."""
        file = slot.file
        text, _ = file.text()
        table = project_files.body_table(state.ctx.state)
        before = file.built or project_files.read_record(file.ref)
        root = project_files.project_root(self._project_folder())
        tree = project_files.sha(text) if text is not None else ""
        if root is not None and text is not None:
            tree = assembly_files.tree_of(root, file.ref)[0]
        used = {u["rel"]: u["tree_sha"] for u in self._here.used if not u.get("nested")}
        imported = {u["rel"]: u["sha256"] for u in self._here.imported}
        record = {
            "file": file.ref.rel,
            "sha256": project_files.sha(text) if text is not None else "",
            "tree_sha": tree, "uses": used,
            **({"imports": imported} if imported else {}),
            "fingerprint": project_files.fingerprint(state.ctx.state),
            "bodies": table, "volume_cm3": project_files.total_volume(table),
            "findings": [f"{f.code}: {f.text}" for f in state.findings()],
            "built_at": project_files.now_text(), "seconds": round(seconds, 2),
            "pid": os.getpid()}
        file.built = record
        project_files.write_record(file.ref, record)
        return record, (project_files.diff(before.get("bodies"), table)
                        if isinstance(before, dict) else None)

    @staticmethod
    def _bodies_text(n: int) -> str:
        return f"{n} bod{'y' if n == 1 else 'ies'}"

    def _build(self, slot: _Slot, state):
        """`build`: run the design's file. Free when the file's hash AND the
        hash of every design it places are the ones this part was built from
        and the kernel still holds that part."""
        file = slot.file
        slot.last_build = "failed"
        if file is None:
            return ("`build` needs a design: pass `design` as a path in the "
                    "project (`parts/base.py`) or a part's name (`base`).", True)
        text, why = file.text()
        if text is None:
            return why, True
        digest = project_files.sha(text)
        rel, built = file.ref.rel, file.built
        root = project_files.project_root(self._project_folder())
        tree, graph = (assembly_files.tree_of(root, file.ref) if root is not None
                       else (digest, None))
        if graph is not None and graph.cycle:
            return (f"{rel} cannot be built: it places itself, through "
                    f"{assembly_files.cycle_text(graph.cycle)}. Break the cycle "
                    f"(a design may place others, never itself).", True)
        if built is not None and built.get("sha256") == digest \
                and built.get("tree_sha", digest) == tree:
            state.ctx.refresh_state()
            if project_files.fingerprint(state.ctx.state) == built.get("fingerprint"):
                slot.last_build = "unchanged"
                timing.note("build_unchanged")
                placed = self._placed_lines(built.get("uses") or {}, {})
                imported = self._imported_lines(root, built.get("imports") or {}, [])
                return (f"{rel} is unchanged since its last build (sha256 "
                        f"{digest[:12]}, built {built['built_at']}): nothing was "
                        f"rebuilt.\n" + "\n".join(project_files.table_lines(built["bodies"]))
                        + ("\n" + placed if placed else "")
                        + ("\n" + "\n".join(imported) if imported else "")
                        + state.acceptance_line()), False
        started = time.monotonic()
        answer, bad = state.program({"code": text, "why": f"build {rel}"})
        if bad:
            return f"{answer}\n({rel} was not changed; it is still the file you wrote.)", True
        record, changes = self._record_build(slot, state, time.monotonic() - started)
        slot.last_build = "built"
        lines = [f"Built {rel} (sha256 {digest[:12]}, {record['seconds']:g} s): "
                 f"{self._bodies_text(len(record['bodies']))}, "
                 f"{record['volume_cm3']:g} cm3."]
        lines += project_files.table_lines(record["bodies"])
        placed = self._placed_lines(record.get("uses") or {},
                                    {u["rel"]: u for u in self._here.used})
        if placed:
            lines.append(placed)
        lines += self._imported_lines(root, record.get("imports") or {}, self._here.imported)
        if changes is None:
            lines.append("First build of this file.")
        elif changes:
            lines.append("Changed since the last build of this file:")
            lines += [f"  {c}" for c in changes]
        else:
            lines.append("No body changed since the last build of this file.")
        lines += [f"note {f}" for f in record["findings"]]
        # what the kernel said of the program (an unseeded random draw, an
        # operation that raised and was caught) and what it printed, whole
        # (FULL_ANSWERS.md §§1-3): `build` dropped both before
        lines += list(getattr(state, "notes", None) or ())
        printed = str(getattr(state, "printed", "") or "").strip()
        if printed:
            lines.append("The program printed:\n" + printed)
        return "\n".join(lines) + state.acceptance_line(), False

    @staticmethod
    def _placed_lines(uses: dict, outcomes: dict) -> str:
        """Which designs an assembly placed and which of them were rebuilt."""
        if not uses and not outcomes:
            return ""
        parts = []
        for rel in sorted(set(uses) | set(outcomes)):
            got = outcomes.get(rel)
            how = (f"{got['outcome']}" + (f", {got['seconds']:g} s" if got.get("seconds") else "")
                   if got else "as last built")
            parts.append(f"{rel} ({how})")
        rebuilt = sorted(r for r, u in outcomes.items() if u["outcome"] == "built")
        return ("Placed designs: " + ", ".join(parts) + ". "
                + (f"Rebuilt: {', '.join(rebuilt)}." if rebuilt
                   else ("Nothing it places was rebuilt." if outcomes else "")))

    @staticmethod
    def _imported_lines(root, imports: dict, outcomes: list) -> list[str]:
        """What each imported file held, read now or kept from before."""
        lines = []
        done = {u["rel"]: u for u in outcomes}
        for rel in sorted(set(imports) | set(done)):
            got = done.get(rel)
            manifest = got["manifest"] if got else None
            if manifest is None and root is not None:
                try:
                    ref = import_files.resolve(root, rel)
                    manifest = import_files.read_manifest(root, ref, imports[rel])
                except import_files.ImportFileError:
                    manifest = None
            if manifest is None:
                lines.append(f"Imported {rel} (as last built).")
                continue
            how = ("read now" + (f", {got['seconds']:g} s" if got.get("seconds") else "")
                   if got and got["outcome"] == "read" else "kept read, by its hash")
            lines += import_files.report_lines(manifest, how)
        return lines

    # ── another CAD's files: the resolver behind `import_step(...)` ─────────

    def _resolve_import(self, path: str) -> dict:
        """The bodies of the file a program imported with `import_step(path)`,
        as BREP files: kept by the file's hash under `build/imports/` (free for
        an unchanged file, whichever server process read it), else read now by
        the kernel, outside the program's fence. Raises
        `program_recipe.ProgramError` in words for a file that cannot be found
        or read at all."""
        root = project_files.project_root(self._project_folder())
        try:
            ref = import_files.resolve(root, path)
        except import_files.ImportFileError as exc:
            raise program_recipe.ProgramError(f"import_step({path!r}): {exc}") from None
        digest = import_files.file_sha(ref.path)
        if not digest:
            raise program_recipe.ProgramError(f"import_step({path!r}): {ref.rel} could not "
                                              f"be read")
        started = time.monotonic()
        manifest = import_files.read_manifest(root, ref, digest)
        outcome = "kept"
        if manifest is None:
            scratch = import_files.new_scratch(root, ref)
            try:
                reply = llm.send_request_to_fusion(
                    "import_file", path=str(ref.path), dir=str(scratch), timeout=600)
            except Exception as exc:          # a kernel that died on the file
                reply = {"status": "failure", "error": str(exc)}
            if reply.get("status") != "success":
                shutil.rmtree(scratch, ignore_errors=True)
                said = [ln.strip() for ln in str(reply.get("error") or "").splitlines()
                        if ln.strip()]
                raise program_recipe.ProgramError(
                    f"import_step({path!r}): {ref.rel} could not be read: "
                    f"{said[-1] if said else 'the kernel gave no reason'}")
            manifest = import_files.keep(root, ref, digest, scratch, reply,
                                         time.monotonic() - started)
            outcome = "read"
        if not manifest.get("bodies"):
            raise program_recipe.ProgramError(
                f"import_step({path!r}): {ref.rel} holds no solid that could be read, so "
                f"there is nothing to measure: " + "; ".join(
                    f"{n.get('name')}: {n.get('why')}" for n in manifest.get("not_read") or [])
                + "".join(f" ({n})" for n in manifest.get("notes") or []))
        self._here.imported = [u for u in self._here.imported if u["rel"] != ref.rel] + [
            {"rel": ref.rel, "sha256": digest, "outcome": outcome, "manifest": manifest,
             "seconds": round(time.monotonic() - started, 2)}]
        keep = ("file", "sha256", "units", "not_read")
        return {**{k: manifest.get(k) for k in keep},
                "bodies": [{k: b.get(k) for k in ("name", "product", "brep", "mesh")}
                           for b in manifest.get("bodies") or []]}

    def _import(self, arguments: dict):
        """`import {file, design?, kind?, part?, name?}`: write a design that
        imports the file, and build it."""
        root = project_files.project_root(self._project_folder())
        try:
            iref = import_files.resolve(root, arguments.get("file"))
        except import_files.ImportFileError as exc:
            return [text_block(str(exc))], True
        design = arguments.get("design") or import_files.design_rel(iref.rel)
        try:
            ref = project_files.resolve(root, design)
        except project_files.DesignError as exc:
            return [text_block(str(exc))], True
        text = import_files.wrapper(iref.rel, kind=arguments.get("kind") or None,
                                    part=arguments.get("part"), name=arguments.get("name") or None)
        existing = None
        if ref.exists:
            try:
                existing = ref.path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                existing = ""
            if not import_files.is_wrapper(existing):
                return [text_block(
                    f"{ref.rel} already exists and is a design of yours, not one `import` "
                    f"wrote, so it was not written over. Pass `design` with another path, "
                    f"or add `import_step({iref.rel!r})` to that design yourself.")], True
        if existing != text:
            ref.path.parent.mkdir(parents=True, exist_ok=True)
            project_files.write_atomic(ref.path, text)
        blocks, bad = self.call_tool("build", {"design": ref.rel})
        head = (f"{ref.rel} imports {iref.rel}"
                + (" (written now)" if existing is None else
                   " (rewritten)" if existing != text else "") + ".")
        first = blocks[0]["text"] if blocks and blocks[0].get("type") == "text" else ""
        if bad and existing is None:
            try:
                ref.path.unlink()
                head = f"Nothing was written: {ref.rel} would import {iref.rel}, which did not build."
                first = "\n".join(ln for ln in first.splitlines()
                                  if "it is still the file you wrote" not in ln)
            except OSError:
                pass
        return [text_block(head + "\n" + first)] + blocks[1:], bad

    # ── placing other designs: the resolver behind `use(...)` ───────────────

    def _resolve_use(self, path: str) -> dict:
        """The manifest of the design a program placed with `use(path)`: its
        bodies as BREP files. Found kept by its content hash (a part nobody has
        edited costs nothing, even if another server process built it), else
        built in its own slot and kernel and written out. Raises
        `program_recipe.ProgramError` in words."""
        root = project_files.project_root(self._project_folder())
        if root is None:
            raise program_recipe.ProgramError(
                f"use({path!r}): this server has no project folder, so it cannot find "
                f"the design. Start it in the project's folder.")
        try:
            ref = project_files.resolve(root, path)
        except project_files.DesignError as exc:
            raise program_recipe.ProgramError(f"use({path!r}): {exc}") from None
        if not ref.exists:
            raise program_recipe.ProgramError(
                f"use({path!r}): {ref.rel} does not exist. Write the design there first "
                f"(`program` with `design: \"{ref.rel}\"`, or your own file tools).")
        stack = self._here.stack
        if ref.rel in stack:
            raise program_recipe.ProgramError(
                f"use({path!r}): a cycle, {assembly_files.cycle_text(stack + [ref.rel])}: "
                f"a design cannot place a design that places it")
        tree, graph = assembly_files.tree_of(root, ref)
        if graph.cycle:
            raise program_recipe.ProgramError(
                f"use({path!r}): {ref.rel} places itself, through "
                f"{assembly_files.cycle_text(graph.cycle)}")
        started = time.monotonic()
        manifest = assembly_files.read_manifest(root, ref, tree)
        outcome = "reused"
        if manifest is None:
            manifest, outcome = self._build_and_export(root, ref, tree)
        self._here.used.append({"rel": ref.rel, "tree_sha": tree, "outcome": outcome,
                                "seconds": round(time.monotonic() - started, 2)})
        return {**manifest, "design": ref.rel, "tree_sha": tree}

    def _build_and_export(self, root: Path, ref, tree: str):
        """Build *ref* in its own slot (free if its kernel already holds this
        build) and have that kernel write its bodies out; keep them by hash.
        Returns (manifest, "built" | "kernel")."""
        slot = self._slot(f"file:{ref.rel}", ref)
        outer_cur, outer_used, outer_stack = self.cur, self._here.used, self._here.stack
        outer_imported = self._here.imported
        self._here.used, self._here.stack = [], outer_stack + [ref.rel]
        self._here.imported = []
        try:
            with slot.lock:
                self.cur = slot
                with self._aim(slot):
                    if slot.state is None:
                        self._open("(no request given; opened by a tool call)", slot=slot)
                    text, bad = self._build(slot, slot.state)
                    if bad:
                        raise program_recipe.ProgramError(
                            f"use(): {ref.rel} did not build, so it cannot be placed: {text}")
                    outcome = "built" if slot.last_build == "built" else "kernel"
                    scratch = assembly_files.new_scratch(root, ref)
                    reply = llm.send_request_to_fusion(
                        "export_bodies", dir=str(scratch), timeout=120)
                    if reply.get("status") != "success":
                        raise program_recipe.ProgramError(
                            f"use(): {ref.rel} built but its bodies could not be written "
                            f"out: {str(reply.get('error') or '').strip().splitlines()[-1:]}")
                    manifest = assembly_files.keep(root, ref, tree, scratch,
                                                   reply["bodies"], reply.get("mounts"))
        finally:
            nested = self._here.used
            self.cur, self._here.used, self._here.stack = outer_cur, outer_used, outer_stack
            self._here.imported = outer_imported
            # what the design placed in turn is part of what was rebuilt, said
            # in the outermost answer; it is not a direct use of the assembly
            self._here.used.extend({**u, "nested": True} for u in nested)
        return manifest, outcome

    def _staleness(self, file) -> str:
        """'' when the file and every design it places are what was built; else
        a sentence saying which changed."""
        note = file.staleness()
        if note or file.built is None:
            return note
        root = project_files.project_root(self._project_folder())
        reasons = (assembly_files.stale_reasons(root, file.ref, file.built)
                   if root is not None else [])
        if not reasons:
            return ""
        return (f"({file.ref.rel} is stale: {'; '.join(reasons)}. This is the part as "
                f"last built; `build` rebuilds exactly what changed.)")

    def _record_check(self, slot: _Slot, state, tool: str) -> None:
        """Leave the last check's failures under `build/` (for `project`)."""
        try:
            results = (state.settled if tool == "done" and state.finished
                       else state.results(deep=True))
        except Exception:   # noqa: BLE001 — a record is never worth the answer
            return
        self._write_check_record(slot, tool, results)

    @staticmethod
    def _write_check_record(slot: _Slot, tool: str, results) -> None:
        file = slot.file
        record = {"at": project_files.now_text(), "tool": tool,
                  "sha256": (file.built or {}).get("sha256", ""),
                  "items": len(results),
                  "failing": [{"id": r.id, "says": r.says, "measured": r.measured}
                              for r in results if r.status == acceptance.FAIL],
                  "unmeasured": [r.id for r in results if r.status == acceptance.UNMEASURED],
                  "given_up": [r.id for r in results if r.status == acceptance.GIVEN_UP],
                  # why each was given up, so a later check of this same file still
                  # reports it as given up (never as a pass)
                  "given_up_why": {r.id: r.why for r in results
                                   if r.status == acceptance.GIVEN_UP}}
        file.last_check = record
        project_files.write_check(file.ref, record)

    def _init(self, arguments: dict):
        try:
            made, kept = project_files.init(self._project_folder(),
                                            arguments.get("name"))
        except project_files.DesignError as exc:
            return str(exc), True
        root = project_files.project_root(self._project_folder())
        return (f"Project at {root}.\n"
                + (("Made: " + ", ".join(made) + ".\n") if made else "Made nothing: it was already laid out.\n")
                + (("Left as it was: " + ", ".join(kept) + ".\n") if kept else "")
                + "Write designs as `parts/<name>.py` and `build` them."), False

    def _project(self):
        """The project in one answer. Reads the folder and the build records
        under `build/`, so it is the same in every server process on the
        folder; the scratch designs are this server's own."""
        root = project_files.project_root(self._project_folder())
        scratch = [f"  {slot.name}: "
                   f"{self._bodies_text(len((slot.ctx.state or {}).get('bodies') or []))}"
                   for slot in list(self.slots.values())
                   if slot.file is None and slot.state is not None]
        if root is None:
            return ("This server has no project folder, so designs cannot be files. "
                    "Start it in the project's folder (Claude Code does).\n"
                    + ("Scratch designs here:\n" + "\n".join(scratch) if scratch else "")), False
        name = root.name
        toml = root / "project.toml"
        if toml.is_file():
            found = re.search(r'^\s*name\s*=\s*"([^"\n]*)"', toml.read_text(encoding="utf-8",
                                                                       errors="replace"), re.M)
            name = found.group(1) if found else name
        lines = [f"Project {name} at {root}"]
        update = updates.notice()
        if update:
            lines.append(update)
        if self.tools == CORE:
            lines.append(more_tools_line(len(self.tool_list()), len(mcp_tools(self.dev, ALL))))
        rules = project_rules.load_rules(str(root))
        lines.append(f"Rules: ATHENA.md present ({len(rules.text.splitlines())} lines; the "
                     f"person's, read on every request)." if rules.text else
                     "Rules: no ATHENA.md.")
        refs = project_files.parts_listing(root)
        if not (root / project_files.PARTS).is_dir():
            lines.append("Layout: no `parts/` folder yet: a design is `parts/<name>.py`, an "
                         "assembly `assemblies/<name>.py`; write one, then `build` it.")
        nodes = {ref.rel: assembly_files.read_node(root, ref) for ref in refs}
        users: dict[str, list[str]] = {}
        for rel, node in nodes.items():
            for dep in node.uses:
                users.setdefault(dep, []).append(rel)
        n_asm = sum(1 for r in refs if r.rel.startswith(project_files.ASSEMBLIES + "/"))
        lines.append((f"Designs ({len(refs) - n_asm} parts, {n_asm} assemblies):"
                      if n_asm else f"Designs ({len(refs)}):") if refs else "Designs: none yet.")
        for ref in refs:
            record = project_files.read_record(ref)
            reasons = assembly_files.stale_reasons(root, ref, record)
            if record is None:
                status = "never built"
            elif not reasons:
                status = f"fresh (built {record.get('built_at', '?')})"
            else:
                status = (f"STALE ({'; '.join(reasons)}; built "
                          f"{record.get('built_at', '?')})")
            held = self.slots.get(f"file:{ref.rel}")
            here = " [held in this server]" if held is not None and held.file.built else ""
            detail = ""
            if record:
                detail = (f"; {self._bodies_text(len(record.get('bodies') or []))}, "
                          f"{record.get('volume_cm3', 0):g} cm3")
            lines.append(f"  {ref.rel}: {status}{detail}{here}")
            node = nodes[ref.rel]
            if node.uses:
                lines.append("    places: " + ", ".join(node.uses))
            if node.missing:
                lines.append("    places a design that is missing: " + "; ".join(node.missing))
            if users.get(ref.rel):
                lines.append("    placed by: " + ", ".join(users[ref.rel]))
            checked = project_files.read_check(ref)
            if checked and checked.get("failing"):
                lines.append("    last check failed: " + "; ".join(
                    f"{f['id']} ({f['measured']})" for f in checked["failing"]))
            elif checked and checked.get("unmeasured"):
                lines.append("    last check could not measure: "
                             + ", ".join(checked["unmeasured"]))
            if record and record.get("findings"):
                lines.append("    notes: " + "; ".join(record["findings"]))
        lines += project_contract.summary(root)
        lines += electrical.summary(root)
        comps = components.load_all(str(root))
        lines.append("Components: " + (", ".join(c["name"] for c in comps) if comps else "none") + ".")
        if scratch:
            lines.append("Scratch designs in this server (no file):")
            lines += scratch
        return "\n".join(lines), False

    # ── the contract between parts, and the whole assembly checked ──────────

    def _contract_tool(self, name: str, arguments: dict):
        """`contract`, `interfaces` and `envelope`: the project's
        `interfaces.json`. Files only: no run and no kernel."""
        root = project_files.project_root(self._project_folder())
        if root is None:
            return ("This server has no project folder, so there is no contract file. Start "
                    "it in the project's folder (Claude Code does)."), True
        if name == "contract":
            text, bad = project_contract.view(root)
            return project_files.big_answer(root, "contract.txt", text), bad
        if name == "interfaces":
            return project_contract.run(root, arguments)
        return project_contract.set_envelope(root, arguments)

    def _electrical_tool(self, name: str, arguments: dict, bodies=None, assembly: str = ""):
        """`electrical_show`, `electrical`, `power` and `harness`: `electrical.json`.
        Files only: no run and no kernel (`harness` with an assembly is given its
        part and body names by `_harness`)."""
        root = project_files.project_root(self._project_folder())
        if root is None:
            return ("This server has no project folder, so there is no electrical record. Start "
                    "it in the project's folder (Claude Code does)."), True
        if name == "electrical":
            return electrical.run(root, arguments)
        if name == "electrical_show":
            text, bad = electrical.view(root)
            return project_files.big_answer(root, "electrical.txt", text), bad
        rec, problem = electrical.load(root)
        if problem:
            return problem + ".", True
        if name == "power":
            wanted = str(arguments.get("rail") or "").strip()
            if wanted and wanted not in rec.rails:
                return (f"There is no rail {wanted!r} (rails: {', '.join(rec.rails) or 'none'}). "
                        f"`electrical_show` lists the record."), True
            if wanted:
                rec = electrical.Record(rec.components, rec.nets, {wanted: rec.rails[wanted]},
                                        rec.wires, rec.mates, rec.problems)
            return project_files.big_answer(root, "power.txt", electrical.power_text(rec)), False
        text = electrical.harness_text(rec, bodies, assembly)
        return project_files.big_answer(root, "harness.txt", text), False

    def _harness(self, slot: _Slot, arguments: dict):
        """`harness` with an assembly: the seats are read against the built parts."""
        file = slot.file
        if file is None:
            return [text_block("`harness` with an assembly needs a file in the project "
                               "(`assemblies/arm.py`) or its name.")], True
        if file.built is None:
            return [text_block(f"{file.ref.rel} has not been built in this server yet: `build` "
                               f"it, then `harness`.")], True
        try:
            found = llm.measure("part_pairs", near_mm=0.0)
        except llm.PipelineError as exc:
            return [text_block(f"harness could not read the assembly's parts: {exc}")], True
        names = {p["name"] for p in found["parts"]} | {b for p in found["parts"] for b in p["bodies"]}
        text, bad = self._electrical_tool("harness", arguments, names, file.ref.rel)
        note = self._staleness(file)
        return [text_block(f"{note}\n{text}" if note else text)], bad

    def _integrate(self, slot: _Slot, arguments: dict):
        """`integrate`: every pair of parts, every envelope and every declared
        interface of a built assembly, measured. Reads; writes only its report."""
        file = slot.file
        if file is None:
            return [text_block("`integrate` needs an assembly: pass `assembly` as a file in the "
                               "project (`assemblies/arm.py`) or its name (`arm`).")], True
        if file.built is None:
            return [text_block(f"{file.ref.rel} has not been built in this server yet: `build` "
                               f"it, then `integrate`.")], True
        root = project_files.project_root(self._project_folder())
        near = arguments.get("near_mm", 25.0)
        try:
            found = llm.measure("part_pairs", near_mm=near)
        except llm.PipelineError as exc:
            return [text_block(f"integrate could not read the assembly's parts: {exc}")], True
        parts = {p["name"]: list(p["bodies"]) for p in found["parts"]}
        bodies = [b for members in parts.values() for b in members]
        scene = integrate_checks.Scene(bodies, parts, lambda query, **args: llm.measure(query, **args))
        contract, notes, _, problem = project_contract.load(root)
        results = []
        interfaces = list(contract.interfaces.items())
        if problem:
            interfaces = []
        for iid, interface in interfaces:
            results.append(integrate_checks.check_interface(iid, interface, scene))
        designs = {p["name"]: p.get("design") for p in found["parts"] if p.get("design")}
        elsewhere = []
        for name, section in ([] if problem else contract.sections.items()):
            if not section["envelope"]:
                continue
            owner = integrate_checks.envelope_owner(name, parts, designs)
            if owner is None:
                elsewhere.append(name)
                continue
            row = next(p for p in found["parts"] if p["name"] == owner)
            lo, hi = row["box_mm"][:3], row["box_mm"][3:]
            result = integrate_checks.check_envelope(owner, section["envelope"],
                                                     {"min": lo, "max": hi})
            results.append(result)
        rec, eproblem = electrical.load(root)
        unseated: list[str] = []
        if not eproblem and not rec.empty:
            seated, unseated = electrical.seat_results(rec, scene)
            results += seated
        pairs = found["pairs"]
        lines = [f"Integration of {file.ref.rel} ({project_files.now_text()})",
                 integrate_checks.summary_line(results, pairs), "",
                 f"Part pairs ({found['summary']}):"]
        lines += integrate_checks.pair_lines(pairs) or ["  (fewer than two parts)"]
        lines += ["", "Checks (envelopes, declared interfaces, seated electrical components):"]
        lines += [f"  {r.line()}" for r in results] or ["  none declared (`interfaces declare`, `envelope`)"]
        if unseated:
            lines += ["", "Electrical components not seated on any body (information; give them "
                      "a `seat` in electrical.json): " + ", ".join(unseated)]
        if eproblem:
            lines += ["", f"Electrical: {eproblem}; the seated check was not made."]
        if elsewhere:
            lines += ["", "Envelopes of parts this assembly does not have (not checked here): "
                      + ", ".join(elsewhere)]
        if problem:
            lines += ["", f"Contract: {problem}; no interface or envelope could be read."]
        lines += [f"Contract note: {n}" for n in notes]
        table = "\n".join(lines) + "\n"
        out = project_files.build_dir(root) / f"{file.ref.slug}.integrate.txt"
        try:
            project_files.write_atomic(out, table)
            project_files.write_atomic(out.with_suffix(".json"), json.dumps({
                "design": file.ref.rel, "at": project_files.now_text(), "pairs": pairs,
                "results": [r.as_dict() for r in results]}, indent=1) + "\n")
            where = f"The whole table is in {out.relative_to(root).as_posix()}."
        except OSError as exc:
            where = f"(the table could not be written under build/: {exc})"
        head = [f"Integrated {file.ref.rel}: " + integrate_checks.summary_line(results, pairs) + "."]
        note = self._staleness(file)
        if note:
            head.insert(0, note)
        worst = [p for p in pairs if p["verdict"] == "interfering"][:8]
        for p in worst:
            head.append(f"INTERFERING  {p['a']} / {p['b']}: {p['overlap_mm3']:g} mm3 shared"
                        + (f" [joint {', '.join(p['joints'])}]" if p.get("joints") else ""))
        loud = [r for r in results if r.status != integrate_checks.PASS][:25]
        head += [r.line() for r in loud]
        if len([r for r in results if r.status != integrate_checks.PASS]) > len(loud):
            head.append("... more in the table.")
        head.append(where)
        return [text_block("\n".join(head))], False

    # ── the project-level check ─────────────────────────────────────────────

    def _stale_reason(self, slot: _Slot) -> str:
        """Why *slot*'s design needs building, in a phrase; '' when it looks fresh."""
        file = slot.file
        if file.built is None:
            return "this server held no build of it"
        text, _ = file.text()
        if text is None:
            return "its file is gone"
        if project_files.sha(text) != file.built.get("sha256"):
            return "its file changed since the last build"
        root = project_files.project_root(self._project_folder())
        reasons = assembly_files.stale_reasons(root, file.ref, file.built) if root else []
        return "; ".join(reasons)

    def _check_scope(self, arguments: dict):
        """`check` with a `scope` (`project`, `assembly:<path>` or a design path):
        the project's requirements from `project.toml` plus each design's own
        acceptance items, measured on the designs in scope, building what is stale
        first. Writes `build/check.md`; refuses nothing on a result."""
        root = project_files.project_root(self._project_folder())
        if root is None:
            return [text_block("This server has no project folder, so there are no "
                               "requirements to check. Start it in the project's folder "
                               "(Claude Code does).")], True
        kind, target = project_check.parse_scope(arguments.get("scope"))
        if not kind:
            return [text_block(f"{target}. `scope` is `project`, `assembly:assemblies/arm.py` "
                               f"or a design path such as `parts/base.py`.")], True
        loaded = project_check.load_requirements(root)
        notes = list(loaded.notes)
        rows: list[project_check.Row] = []
        if kind == "project":
            refs = list(project_files.parts_listing(root))
            label = "project"
        else:
            try:
                ref = project_files.resolve(root, target)
            except project_files.DesignError as exc:
                return [text_block(str(exc))], True
            if not ref.exists:
                return [text_block(f"{ref.rel} does not exist, so there is nothing to check. "
                                   f"`project` lists the designs.")], True
            refs, label = [ref], ref.rel
            if kind == "assembly":
                label = f"assembly {ref.rel}"
                graph = assembly_files.graph(root, ref)
                if graph.cycle:
                    notes.append(f"{ref.rel} places itself, through "
                                 f"{assembly_files.cycle_text(graph.cycle)}: only it was checked")
                else:
                    refs = []
                    for rel in graph.order():
                        try:
                            refs.append(project_files.resolve(root, rel))
                        except project_files.DesignError:
                            continue
        # which requirement is measured on which design
        by_rel: dict[str, list] = {}
        known = {r.rel for r in refs}
        outside = 0
        for req in loaded.requirements:
            try:
                rref = project_files.resolve(root, req.design) if req.design else None
            except project_files.DesignError as exc:
                rref, why = None, str(exc)
            else:
                why = "it names no `design`"
            if rref is None:
                if kind == "project":
                    rows.append(project_check.not_measured(
                        req.design or "(no design)", "requirement", req.id, req.says,
                        (req.item or {}).get("kind", "stated"),
                        f"the requirement cannot be placed: {why}"))
                else:
                    outside += 1
                continue
            if rref.rel not in known:
                if kind != "project":
                    outside += 1
                    continue
                if not rref.exists:
                    rows.append(project_check.not_measured(
                        rref.rel, "requirement", req.id, req.says,
                        (req.item or {}).get("kind", "stated"),
                        f"{rref.rel} does not exist, so nothing could be measured on it"))
                    continue
                refs.append(rref)
                known.add(rref.rel)
            by_rel.setdefault(rref.rel, []).append(req)
        if outside:
            notes.append(f"{outside} requirement(s) in {project_check.TOML} are about designs "
                         f"outside this scope; `check` with scope `project` measures them")
        builds: list[str] = []
        without_items: list[str] = []
        poll, note = self._poll_for("check")
        llm.set_call_hooks(poll, note)
        try:
            for n, ref in enumerate(refs, 1):
                if note is not None:
                    note(f"check: design {n} of {len(refs)} ({ref.rel})", n - 1, len(refs))
                got, built, held_items = self._check_design(ref, by_rel.get(ref.rel, []))
                rows += got
                if built:
                    builds.append(built)
                if not held_items:
                    without_items.append(ref.rel)
        finally:
            llm.set_call_hooks(None, None)
        if without_items:
            notes.append("No `accept` items are held by this server for: "
                         + ", ".join(without_items) + " (items declared with `accept` live in "
                         "the server that holds the design; requirements in "
                         f"{project_check.TOML} are what every server shares)")
        if not loaded.present:
            notes.append(f"There is no {project_check.TOML}, so there are no project "
                         f"requirements (write `[[requirement]]` tables in it to add some).")
        at = project_files.now_text()
        text = project_check.table(label, at, rows, builds, notes, loaded.problems)
        out = project_files.build_dir(root) / "check.md"
        try:
            project_files.write_atomic(out, text)
            where = f"The whole table is in {out.relative_to(root).as_posix()}."
        except OSError as exc:
            where = f"(the table could not be written under build/: {exc})"
        reply = project_check.answer(label, rows, builds, notes, loaded.problems, where)
        return [text_block(self._clip_reply(reply))], False

    @staticmethod
    def _clip_reply(text: str) -> str:
        return one_agent._clip(text, project_files.BIG_ANSWER_CHARS)

    def _check_design(self, ref, reqs):
        """Build *ref* if it needs it, then measure the requirements on it and its
        own acceptance items. Returns (rows, a line saying it was built or did not
        build ('' when it was fresh), whether this server holds items for it)."""
        slot = self._select(f"file:{ref.rel}", ref)
        self._here.used = []
        self._here.imported = []
        self._here.stack = [ref.rel]
        rows: list[project_check.Row] = []
        rel = ref.rel
        with slot.lock:
            with self._aim(slot), program_recipe.using_designs(
                    self._resolve_use, importer=self._resolve_import):
                if slot.state is None:
                    self._open("(no request given; opened by a tool call)")
                state = slot.state
                reason = self._stale_reason(slot)
                text, bad = self._build(slot, state)
                if bad:
                    why = (text.strip().splitlines() or ["it did not build"])[0][:300]
                    for req in reqs:
                        rows.append(project_check.not_measured(
                            rel, "requirement", req.id, req.says,
                            (req.item or {}).get("kind", "stated"),
                            f"{rel} did not build: {why}"))
                    for item in state.items:
                        rows.append(project_check.not_measured(
                            rel, "item", item["id"], item.get("says", ""), item["kind"],
                            f"{rel} did not build: {why}"))
                    return rows, f"{rel} DID NOT BUILD ({why})", bool(state.items)
                built = ""
                if slot.last_build == "built":
                    built = f"{rel} ({reason or 'the kernel no longer held its part'})"
                state.ctx.refresh_state()
                if state.items:
                    try:
                        results = state.results(deep=True)
                    except llm.PipelineCancelled:
                        raise
                    except Exception as exc:   # noqa: BLE001 - reported, not raised
                        results = [acceptance.Result(i["id"], i.get("says", ""), i["kind"],
                                                     acceptance.UNMEASURED,
                                                     f"the check raised {type(exc).__name__}: {exc}")
                                   for i in state.items]
                    record = project_files.read_check(ref)
                    if record and record.get("sha256") == (slot.file.built or {}).get("sha256"):
                        give_up = [{"id": i, "why": w}
                                   for i, w in (record.get("given_up_why") or {}).items()]
                        results = acceptance.settle(results, give_up)
                    rows += [project_check.honest(r, rel, "item") for r in results]
                for req in reqs:
                    kind = (req.item or {}).get("kind", "stated")
                    if req.problem or req.item is None:
                        rows.append(project_check.not_measured(
                            rel, "requirement", req.id, req.says, kind,
                            f"cannot be measured as written: {req.problem}"))
                        continue
                    try:
                        got = acceptance.evaluate([req.item], state.ctx.state,
                                                  measure=one_agent._measure, held=False)
                    except llm.PipelineCancelled:
                        raise
                    except Exception as exc:   # noqa: BLE001 - reported, not raised
                        rows.append(project_check.not_measured(
                            rel, "requirement", req.id, req.says, kind,
                            f"the measurement raised {type(exc).__name__}: {exc}"))
                        continue
                    rows += [project_check.honest(r, rel, "requirement") for r in got]
                self._write_check_record(slot, "check",
                                         [project_check.to_result(r) for r in rows])
                return rows, built, bool(state.items)

    def _export(self, slot: _Slot, arguments: dict):
        """`export`: the design as STEP, STL or 3MF under `build/export/`.
        Changes nothing in the design."""
        fmt = str(arguments.get("format") or "step").strip().lower()
        formats = ["step", "stl", "3mf"] if fmt == "all" else [exports.resolve(fmt)]
        if None in formats:
            return [text_block(f"no file: {fmt!r} is not a format this writes; use step, "
                               f"stl, 3mf or all.")], True
        bodies = [str(b) for b in arguments.get("bodies") or []] or None
        if slot.state is None:
            self._open("(no request given; opened by a tool call)")
        state = (llm.get_fusion_state().get("state") or {})
        listed = {b.get("name"): b for b in state.get("bodies") or []}
        if not listed:
            return [text_block("no file: the design has no bodies yet (`build` it first).")], True
        unknown = [b for b in bodies or [] if b not in listed]
        if unknown:
            return [text_block(f"no file: no body named {', '.join(unknown)}. The design has: "
                               f"{', '.join(sorted(listed))}.")], True
        root = project_files.project_root(self._project_folder())
        if slot.file is not None and root is not None:
            folder = project_files.build_dir(root) / "export"
            stem = slot.file.ref.rel.removesuffix(".py").replace("/", "-")
        else:
            folder, stem = slot.tmp / "export", slot.label
        folder.mkdir(parents=True, exist_ok=True)
        lines, bad = [], False
        if slot.file is not None:
            note = self._staleness(slot.file)
            if note:
                lines.append(note)
        for one in formats:
            path = folder / exports.filename(stem, one)
            try:
                reply = llm.export_part(path, bodies)
            except llm.PipelineError as exc:
                lines.append(f"{one.upper()}: not written: {exc}")
                bad = True
                continue
            shown = path.relative_to(root) if root is not None and path.is_relative_to(root) \
                else path
            lines.append(f"{one.upper()}: {shown} ({reply['bytes']:,} bytes)")
        # as the kernel's export: a library part placed as a `reference` is left
        # out unless named
        written = [n for n in listed if (n in bodies if bodies else
                                         (listed[n].get("placed") or {}).get("role")
                                         != "reference")]
        lines.append("Bodies in it:")
        for name in written:
            body = listed[name]
            kind = body.get("kind") or "made"
            box = body.get("bounding_box_mm") or {}
            lo, hi = box.get("min"), box.get("max")
            dims = (" x ".join(f"{float(b) - float(a):g}" for a, b in zip(lo, hi)) + " mm") \
                if lo and hi and len(lo) == len(hi) == 3 else ""
            lines.append(f"  {name}  {kind}" + (f"  {dims}" if dims else ""))
        others = [n for n in written if (listed[n].get("kind") or "made") != "made"]
        if others and not bodies:
            lines.append(f"Not made here, and written anyway: {', '.join(others)}. Pass "
                         f"`bodies` to leave them out (a slicer would print them).")
        if root is None:
            lines.append("(No project folder, so the files are in this server's scratch "
                         "folder above.)")
        return [text_block("\n".join(lines))], bad

    def _bom(self, slot: _Slot):
        """`bom`: the bill of materials of a built assembly. Reads; writes only
        `build/bom.md` and `build/bom.csv`."""
        file = slot.file
        if file is None:
            return [text_block("`bom` needs an assembly: pass `assembly` as a file in the "
                               "project (`assemblies/arm.py`) or its name (`arm`).")], True
        if file.built is None:
            return [text_block(f"{file.ref.rel} has not been built in this server yet: `build` "
                               f"it, then `bom`.")], True
        root = project_files.project_root(self._project_folder())
        try:
            mass = llm.measure("mass")
            parts = llm.measure("part_pairs", near_mm=0.0)["parts"]
            bodies = (llm.get_fusion_state().get("state") or {}).get("bodies") or []
        except llm.PipelineError as exc:
            return [text_block(f"bom could not read {file.ref.rel}: {exc}")], True
        library = parts_library.library(str(root) if root else None)
        data = bom_lines.build(bodies, mass, parts, lambda lid: library.entries.get(lid),
                               library.sources)
        rec, eproblem = electrical.load(root) if root else (electrical.Record(), "")
        # a component that names its `body` is counted where that body is, once
        elines = electrical.bom_lines(rec, lambda lid: library.entries.get(lid),
                                      bom_lines.counted_bodies(data, parts))
        at = project_files.now_text()
        where = ""
        if root is not None:
            try:
                project_files.write_atomic(project_files.build_dir(root) / "bom.md",
                                           bom_lines.md(data, file.ref.rel, at,
                                                        electrical.bom_md(elines) if elines else None))
                project_files.write_atomic(project_files.build_dir(root) / "bom.csv",
                                           bom_lines.csv_text(data, electrical.bom_csv_rows(elines)))
                where = "The whole table is in build/bom.md and build/bom.csv."
            except OSError as exc:
                where = f"(the table could not be written under build/: {exc})"
        head = [f"Bill of materials of {file.ref.rel}: {bom_lines.totals_line(data)}. "
                f"To {bom_lines.kinds_line(data)}."]
        note = self._staleness(file)
        if note:
            head.insert(0, note)
        head += bom_lines.gaps_lines(data)
        if elines:
            etotal, emissing = electrical.bom_totals(elines)
            head.append(f"Electrical components: {sum(x.count for x in elines)} in {len(elines)} line"
                        f"{'' if len(elines) == 1 else 's'}; mass "
                        + (f"{etotal:.2f} g" if not emissing else
                           f"INCOMPLETE: at least {etotal:.2f} g (no mass for {', '.join(emissing)})")
                        + " (a component that names its `body` is counted once, in the tables "
                        "below, and left out of this)")
            head += [f"  {x.count} x {x.id} [{x.kind}{', ' + x.part if x.part else ''}]: "
                     + ("mass MISSING" if x.mass_total_g is None else f"{x.mass_total_g:g} g")
                     + (f"; {x.counted} of them counted in the tables below"
                        if x.counted and x.here else "")
                     + f"; {x.seat}" + (f" ({x.seat_hint})" if x.seat_hint else "")
                     for x in elines[:25]]
        elif eproblem:
            head.append(f"Electrical: {eproblem}; its section is not in the table.")
        head += [f"  {ln.count} x {ln.name}"
                 + (f" [{ln.library_id}]" if ln.library_id else "")
                 + f" ({ln.part_kind}{'' if ln.kind_stated else ', assumed'}): "
                 + f"{ln.material or 'no material'}, "
                 + ("mass MISSING" if ln.mass_g is None else f"{ln.mass_total_g:g} g")
                 for ln in data.lines[:25]]
        if len(data.lines) > 25:
            head.append("... more lines in the table.")
        head.append(where)
        return [text_block("\n".join(h for h in head if h))], False

    def _begin(self, arguments: dict):
        brief = str(arguments.get("brief") or "").strip()
        if not brief:
            return [text_block("`begin` needs the request as `brief`.")], True
        self._close()
        self._open(brief, bool(arguments.get("new_design")))
        built = "the part built so far" if self.ctx.recipe else "nothing yet"
        return [text_block(f"Run open ({built}). {llm.state_digest(self.ctx.state)}")], False

    def _brief(self, arguments: dict):
        """Start a held brief on an empty design (a research tool)."""
        if not self.dev:
            return [text_block("`brief` is a research tool: start the server "
                               "with --dev.")], True
        name = str(arguments.get("name") or "").strip()
        held = athena_research._briefs()
        if name not in held:
            return [text_block(f"No brief named {name!r}. `briefs` lists "
                               "them.")], True
        self._close()
        self._open(held[name], new_design=True)
        self.cur.brief_name = name
        return [text_block(f"Brief {name!r}, on a new empty design:\n\n"
                           f"{held[name]}\n\nBuild it, then `done`; `score` "
                           "measures the part.")], False

    def _render(self, arguments: dict | None = None):
        views, options, problem = render_request(arguments)
        if problem:
            return [text_block(f"no picture: {problem}")], True
        slot = self.cur
        root = project_files.project_root(self._project_folder())
        # a picture with options is not the design's plain picture: its own name
        tag = ""
        if options:
            sec = options.get("section")
            tag = ((f"-cut-{sec['axis']}" if sec else "")
                   + ("-posed" if options.get("pose") else "")
                   + ("-some" if options.get("bodies") or options.get("hide") else "")
                   + ("-named" if options.get("labels") else ""))
        if slot.file is not None and root is not None:
            # a design's picture is a file in the project, for the person too
            project_files.build_dir(root).mkdir(parents=True, exist_ok=True)
            paths = {v: project_files.build_dir(root) / f"{slot.label}-{v}{tag}.png"
                     for v in views}
        else:
            paths = {v: slot.tmp / f"{v}{tag}-{slot.label}.png" for v in views}
        for path in paths.values():
            if path.exists():
                path.unlink()
        if slot.state is None:
            self._open("(no request given; opened by a tool call)")
        extra = {"options": options} if options else {}
        reply = llm.send_request_to_fusion(
            "render", render={v: str(p) for v, p in paths.items()}, timeout=120, **extra)
        drawn = [v for v, p in paths.items() if p.exists()]
        if not drawn:
            why = reply.get("error") or "the design is empty"
            why = re.sub(r"^\w+Error: ", "", str(why).strip().splitlines()[-1]) \
                if str(why).strip() else why
            return [text_block(f"no picture: {why}")], True
        if slot.state is not None:
            slot.state.saw_picture()       # the design review's "looked at it"
        images = [{"type": "image", "mimeType": "image/png",
                   "data": base64.b64encode(paths[v].read_bytes()).decode("ascii")}
                  for v in drawn]
        if not options and drawn == ["iso"]:
            return images, False           # the plain picture, as it always was
        words = drawn_words(drawn, options, reply.get("drawn"))
        if root is not None and slot.file is not None:
            words.append("kept as " + ", ".join(
                str(p.relative_to(root)) for v, p in paths.items() if v in drawn))
        return [text_block("; ".join(words) + ".")] + images, False

    def _review(self, slot: _Slot, arguments: dict):
        """`review`: the packet of one design for a reader who did not build it
        (`review_packet.py`). Reads; writes only the packet."""
        file = slot.file
        if file is not None and file.built is None:
            return [text_block(f"{file.ref.rel} has not been built in this server yet: "
                               f"`build` it, then `review`.")], True
        if slot.state is None:
            self._open("(no request given; opened by a tool call)")
        state = slot.state
        state.ctx.refresh_state()
        if not (state.ctx.state or {}).get("bodies"):
            return [text_block("There is nothing to review: the design has no body.")], True
        folder = self._project_folder()
        root = project_files.project_root(folder)
        asked = review_packet.Asked(
            request=str(arguments.get("brief") or ""), items=list(state.items),
            rules=project_rules.block(folder) if folder else "")
        if file is not None:
            asked.requirements = self._requirements_of(root, file.ref)
            note = self._staleness(file)
            if note:
                asked.notes.append(note)

        if root is not None and file is not None:
            where = project_files.build_dir(root) / "review" / slot.label
        else:
            where = slot.tmp / f"review-{slot.label}"
        library = parts_library.library(str(root) if root else None)
        try:
            packet = review_packet.build(
                where, file.ref.rel if file is not None else "a scratch design",
                state.ctx.state, asked, llm.measure, review_packet.kernel_render,
                lookup=lambda lid: library.entries.get(lid), sources=library.sources)
        except OSError as exc:
            return [text_block(f"The packet could not be written: {exc}")], True
        shown = packet.folder
        if root is not None and shown.is_relative_to(root):
            shown = shown.relative_to(root)
        text = packet.text
        if len(text) > project_files.BIG_ANSWER_CHARS:
            text = text[:project_files.BIG_ANSWER_CHARS] + "\n... (cut here)"
        text += (f"\nWritten to {shown}/: packet.md and {len(packet.pictures)} "
                 f"picture(s).")
        blocks = [text_block(text)]
        if arguments.get("pictures") is not False:
            for picture in packet.pictures:
                blocks.append(text_block(f"{picture.file}: {picture.caption}"))
                blocks.append({"type": "image", "mimeType": "image/png",
                               "data": base64.b64encode(picture.path.read_bytes()
                                                        ).decode("ascii")})
        return blocks, False

    @staticmethod
    def _requirements_of(root, ref) -> list:
        """`project.toml`'s requirements on the design *ref*, as the packet
        takes them: (item, says, what is wrong with it)."""
        out = []
        for req in project_check.load_requirements(root).requirements:
            try:
                found = project_files.resolve(root, req.design) if req.design else None
            except project_files.DesignError:
                continue
            if found is not None and found.rel == ref.rel:
                out.append((req.item, req.says, req.problem))
        return out

    def tool_error(self, exc: Exception):
        if isinstance(exc, llm.PipelineError):
            return [text_block(f"Intuition CAD cannot continue: {exc}")]
        if isinstance(exc, kernel_client.KernelError):
            return [text_block(f"Intuition CAD cannot continue: the CAD kernel is not "
                               f"available: {exc}")]
        return None

    def close(self) -> None:
        self.usage.close()
        for slot in list(self.slots.values()):
            if slot.stack is None:
                continue
            try:
                # the server's own requests, nobody's call (`timing.py`)
                with timing.background("close"), slot.lock, self._aim(slot):
                    self._close(slot)
            except Exception as exc:   # noqa: BLE001 — an epitaph never blocks exit
                print(f"athena_mcp: could not close the run: {exc}", file=sys.stderr)
        if self._copies is not None:
            self._copies.shutdown()
        if self._pool is not None:
            root = self._pool.root
            self._pool.shutdown()
            shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    """`serve`, or one of the commands in `athena_mcp_cli.py`."""
    import athena_mcp_cli
    return athena_mcp_cli.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())

"""
one_agent.py — the one agent's TOOLS, as the MCP server offers them.

One model (since 2026-12-08 always the MCP client's, MCP_ONLY.md) has the
tools that already exist and chooses its own order:

    state       the part as measured, now
    program     the design as one FreeCAD program (the default authoring mode)
    <action>    each catalog action, a typed tool (slots from `fusion_actions`)
    check       the part's measured facts and the acceptance list
    rewind      a change as numbers on the recipe, replayed with no model
    done        end the run

The tool specs are `tools()` and the handlers `_Run`; `athena_mcp.py` opens a
run with `begin_turn`, `_metered_run` and `start_stage`, hands each call to
`_Run.dispatch`, and closes it with `conclude`. The model loop that ran these
tools on an API key for the Mac app and the terminal (`turn`), and what only it
offered (the `delegate` workers, the agent tree, the app's reviewer), were
removed with them (MCP_ONLY.md).

What the HARNESS keeps, and the agent does not decide: a transaction per call
(an action is one bridge request; a failure rolls the document back), the run
log, the ledger row, cancellation, and the session — the design is saved at
the end of the run, so a later run and `rewind` work on what this built. It
does not decide ORDER: there is no plan stage, no gate, no review loop.

THE PLAN IS DERIVED, NOT WRITTEN. `rewind_edit` and `amend_refusal` need a plan
whose steps the recipe's entries point at. The agent writes none, so each
action it runs adds one step (`[action] why`) and the entry carries that step's
number. The recipe is the record; the plan is its index.

`pipeline` is passed in (`_Run(pl, ...)`), never imported: it is the
re-export of `runtime` and `recipe_runs` whose names the tests reassign.

THE CONTRACT FOR "DONE" (FRONTIER.md 6.2, MAX-44, `acceptance.py`). Before it
builds, the agent declares the acceptance list with `accept`: checkable items
with the numbers from the brief. Every build step and `check` report how many
pass. Over MCP `done` only REPORTS what fails (`client_decides`); a research
arm's `done` is REFUSED while a measured item fails, naming the item and its
number, unless the agent gives that item up by name with a reason. A run that
gave an item up (or built and never said `done`) ends `not done` in
`summary.txt` and the ledger, not `completed`.

THE GUARDED SCRIPT (FRONTIER.md 6.1, MAX-45, `guarded_script.py`). When no
action fits, `script` runs kernel Python as one step, with the change it makes
DECLARED (`expect`: the direction the volume moves, the body count, extents,
pieces, openings). The kernel checks the declaration inside the script's own
transaction (`kernel/athena_kernel/guard.py`), so a miss rolls the script back
and the refusal carries the numbers. A script that holds is a recipe entry
(action `script`), replayed, with its postconditions, by `rewind`, `undo` and a
reopened design file; its shape is logged so a recurring one becomes a candidate
catalog action.
"""

from __future__ import annotations

import hashlib
import json
import os

import acceptance
import agent_tools
import design_checks
import fusion_actions
import guarded_script
import llm
import print_settings
import program_recipe
import parts_library
import ranges
import rewind_edit
import recipe_runs
import runtime
import study
import timing

AGENT = "oneAgent"

#: The limit a caller with one clips a tool result to (`fit`; over MCP a
#: handler answers whole, FULL_ANSWERS.md §1). Clipped from the front: a
#: traceback is long and its end is the part that matters
#: (`llm._condense_error` keeps the end for the same reason).
RESULT_CHARS = 1800

#: The sides `look` draws the part from (the kernel's render views).
LOOK_VIEWS = ("iso", "front", "right", "top")
#: A render of a large assembly is the slow one; a box draws in under a second.
LOOK_SECONDS = 120

SYSTEM = """\
You are Intuition CAD's design agent: you build parametric CAD parts in millimetres, in
a CAD kernel you drive through tools. One person is talking to you; they want a
real part, correct to the numbers they gave.

HOW YOU WORK
- Read before you build: `state` returns the part as measured (bodies, sizes,
  volumes, faces, parameters). Numbers come from it, never from a picture.
- Build with the action tools. Each one is a single guarded operation: it either
  happens or it is refused and the part is unchanged, and a refusal says why.
  Copy body names exactly. Every length is mm. Give `why` (one short line) so the
  recipe reads as a plan.
- `measure` answers what a number settles and a picture does not: the distance
  or clearance between two bodies, faces or points, the volume two bodies share,
  the thinnest wall, a cross-section, how a placed part fits. It reads and never
  changes anything. `simulate` TESTS A MACHINE the way a picture cannot (below).
  `look` shows you the part (iso, front, right or top) for
  what only an eye judges: proportion, whether it reads as the object asked for.
- `simulate` answers whether a design with joints works: `sweep` drives joints
  through a range and reports the first collision (which parts, at what angle,
  how much overlap) and how far a body reaches; `mass` and `balance` weigh it and
  say whether its centre of mass is over its base; `statics` gives the torque
  each joint must hold at a pose, with a payload; `beam` and `buckle` check a
  thin member in closed form. Each answer is a number with its assumptions: read
  them. Give the figures you believe are right (a mass, a rating, a modulus, a
  yield) and say where each came from: `part`, a datasheet, the person, a
  measurement, a calculation, or your own estimate (`source: "guess"`); they are
  used and listed in the answer, and a figure you are unsure of can be a range. A
  body with no material has no mass until you state one (`masses`); a joint's
  rating is never looked up, you supply it.
- For any design with joints, declare `motion` items; with a payload, a
  `joint_torque` item per joint that matters; with a weight limit or a base,
  `mass` or `balance`; with a slender member, `structure`. These are measured by
  the harness, so `done` is refused while one fails. An item is judged on the
  figures you gave; its verdict names the ones that are your own estimate: say
  so in your summary, do not hide it. An item with a figure missing reads NOT
  MEASURED.
- A screw, nut, washer or hole size is read with `part`, which gives sourced
  numbers; never write such a dimension from memory. If `part` finds nothing,
  ask the person for the figure or say that yours is an assumption.
- `check` and `done` also measure whether the design HOLDS TOGETHER (`held`):
  every body is slid 1.5 mm along each axis inside its part, and every joint's
  moving side against the rest; then, with the fasteners out, bodies are taken
  out one at a time, each slid clear along an axis, and those with no way out
  are SEALED IN, so it could not be put together. `done` is refused while it
  fails. A library screw or nut (built with `library_part(id, length_mm=)` and
  given straight to `add_body`, or placed with `place_part`) is counted as held
  by its thread; one you draw yourself is a body like any other. Glue, a press
  fit or a clip that flexes cannot be seen: state it in an item of kind `held`
  with `bonded` or `snap`. How you hold the parts is yours. `part` finds real
  parts in the library, with their interfaces.
- Before you build, call `accept` with the ACCEPTANCE LIST: the items that
  turn the request into numbers the harness can measure (a size, a volume, a body
  count, a gap, a wall). Use the person's numbers; where they gave none, choose
  one and say so. A judgement no number settles ("looks like a vase") may be an
  item of kind `stated`; it is reported as not measured, never as passed.
- After a feature that matters, call `check`: it measures the part against the
  acceptance list item by item, with the numbers. Every build step also reports how many items pass.
- When NO action fits (a feature the catalog does not have), `script` runs
  kernel Python as one step. Declare the change it makes in `expect`, at least
  which way the volume moves: the kernel checks it, and a script that misses is
  rolled back with the numbers. Prefer an action when one fits; their guards
  are tuned to their operation.
- To change a part that already exists, use `rewind` (numbers on the recipe, then
  a replay) rather than building a second copy.
- Ask the person (`ask_user`) only when a size you cannot choose is missing. A
  size they did not give is yours to choose; say what you chose. When the answer
  is one of a few, pass them as `options`.
- Call `done` when the part is finished, with a plain summary. `done` is REFUSED
  while a measured item fails: fix the part. Do not
  re-declare an item to make it pass; a rewritten item is reported as revised.
  If an item truly cannot be met, name it in `give_up` with the reason: the run
  then ends as NOT DONE, and the report says which item and why.
- Answer a question that needs no tool in plain text, with no tool call.
- Your words are drawn as markdown: short paragraphs, `-` lists, `**bold**`, and
  fenced code for anything the person will copy (a command, a file, a list of
  numbers). To compare sizes, put a small chart in a fenced block tagged `chart`:
  {"type": "bar", "title": "Wall thickness", "unit": "mm", "data": [{"label":
  "side", "value": 3.2, "target": 3}]} (`type` is `bar` or `line`; `target` is
  optional; at most 12 points). Use one only when the numbers say more than a
  sentence would.
"""


#: How the one agent builds (2026-11-27, research/REPORT.md): `program`, one
#: FreeCAD `Part` program that IS the design (the default), or `actions`, the
#: typed catalog and `script` as before. `AI_CAD_AUTHORING` picks it.
AUTHORING_ENV = "AI_CAD_AUTHORING"
AUTHORING = ("program", "actions")


def authoring() -> str:
    value = os.environ.get("AI_CAD_AUTHORING", "").strip().lower()
    return value if value in AUTHORING else "program"


def design_review() -> bool:
    """`AI_CAD_DESIGN_REVIEW=1`: the agent states what a real one has before
    building (`intent`), and `done` waits for a `critique` made after looking at
    the latest build (2026-11-27). Off by default until exp3 measures it."""
    return os.environ.get("AI_CAD_DESIGN_REVIEW", "").strip() == "1"


def held_gate() -> bool:
    """Whether `check` and `done` ask the kernel's `held`: every body held in
    its part and every joint holding its two sides together. Every exp3 arm
    passed its sheet with servos in open cradles and links that only touched
    (2026-11-28). `AI_CAD_HELD=1` or `0` decides; unset, it is on for the
    product and off in a research arm (`ATHENA_ARM`), which stays what it was
    measured as."""
    value = os.environ.get("AI_CAD_HELD", "").strip()
    if value in ("0", "1"):
        return value == "1"
    return not os.environ.get("ATHENA_ARM", "").strip()


INTENT_TOOL = {
    "name": "intent",
    "description": (
        "Before building, list what a REAL version of this object has, the way a "
        "mechanical designer would see it: its mounting and fastening, how parts "
        "join and move, proportions, printable details, finish. 3 to 12 features, "
        "each with why. These are "
        "what your `critique` is checked against. Call again to revise the list."),
    "input_schema": {"type": "object", "properties": {
        "features": {"type": "array", "items": {"type": "object", "properties": {
            "feature": {"type": "string"}, "why": {"type": "string"}},
            "required": ["feature", "why"]}}},
        "required": ["features"]}}

CRITIQUE_TOOL = {
    "name": "critique",
    "description": (
        "After LOOKING at the latest build (`look`, or `render`), judge it as a "
        "mechanical designer would: does it read as the object, are its proportions "
        "believable, does it have each feature from `intent`? List each issue you "
        "see and whether you fixed it (fix it, then look and critique again), or "
        "why it stays. `done` waits for a critique of the design as it stands."),
    "input_schema": {"type": "object", "properties": {
        "features": {"type": "array", "description": "Every `intent` feature: present or not, and if not, why",
                     "items": {"type": "object", "properties": {
                         "feature": {"type": "string"}, "present": {"type": "boolean"},
                         "why": {"type": "string"}}, "required": ["feature", "present"]}},
        "issues": {"type": "array", "description": "What still looks wrong; empty when nothing does",
                   "items": {"type": "object", "properties": {
                       "issue": {"type": "string"}, "why_it_stays": {"type": "string"}},
                       "required": ["issue", "why_it_stays"]}}},
        "required": ["features", "issues"]}}

_REVIEW_NOTE = """
DESIGN REVIEW
- Before the first build, call `intent`: what a real one of these has.
- After each build that matters, `look` at it and call `critique`: every intent
  feature present or not, and every issue you still see. Fix what you can and
  look again. `done` is refused until the latest build has been looked at and
  critiqued.
"""


_BUILD_ACTIONS = """- Build with the action tools. Each one is a single guarded operation: it either
  happens or it is refused and the part is unchanged, and a refusal says why.
  Copy body names exactly. Every length is mm. Give `why` (one short line) so the
  recipe reads as a plan.
"""

_BUILD_PROGRAM = """- Build with `program`: ONE FreeCAD `Part` program that makes the WHOLE design
  every time (every body, every part, every joint). Each call replaces the design
  with what the program builds, so to change anything, change the program and run
  it again. A program that raises (an assert, a fillet that does not fit) leaves
  the design as it was, and the error says why. Put the numbers a person might
  change in one top-level dict, `P = {"wall": 2.0, ...}`, and use `P[...]`
  everywhere: those are the design's parameters. Give `why` in one line.
- Build what a real one has, not the minimum that passes.
"""

_NO_ACTION = """- When NO action fits (a feature the catalog does not have), `script` runs
  kernel Python as one step. Declare the change it makes in `expect`, at least
  which way the volume moves: the kernel checks it, and a script that misses is
  rolled back with the numbers. Prefer an action when one fits; their guards
  are tuned to their operation.
"""


def system_text(mode: str | None = None) -> str:
    """The system prompt for the authoring mode in force."""
    mode = mode or authoring()
    note = _REVIEW_NOTE if design_review() else ""
    if mode == "actions":
        return SYSTEM + note
    return _program_system() + note


def _program_system() -> str:
    return (SYSTEM.replace(_BUILD_ACTIONS, _BUILD_PROGRAM).replace(_NO_ACTION, "")
            .replace("- To change a part that already exists, use `rewind` (numbers on the recipe, then\n"
                     "  a replay) rather than building a second copy.\n",
                     "- To change a part, run the changed program again; `rewind` changes a\n"
                     "  number in `P` with no model call.\n"))


# ─── the tools the model is shown ───────────────────────────────────────────

_NUMERIC = ("mm", "coord", "deg", "num")
_LISTS = ("namelist", "numlist", "toothlist")


def _slot_schema(slot) -> dict:
    """A JSON schema for one slot. Loose where the harness accepts more than one
    shape: a number slot takes a parameter's NAME as well as a number (the
    recipe keeps names so a replay re-reads them), and a list slot takes an
    array or a comma-separated string."""
    kind = slot.kind
    if kind in _NUMERIC:
        schema: dict = {"type": ["number", "string"]}
    elif kind in _LISTS or kind == "points":
        schema = {"type": ["array", "string"]}
    elif kind == "enum" and slot.choices:
        schema = {"type": "string", "enum": list(slot.choices)}
    else:
        schema = {"type": "string"}
    unit = {"mm": " (mm)", "coord": " (mm, any sign)", "deg": " (degrees)"}.get(kind, "")
    note = slot.describe + unit
    if not slot.required and slot.default is not None:
        note += f" [default {slot.default}]"
    schema["description"] = note
    return schema


def action_tools() -> list[dict]:
    """One tool per catalog action, in the catalog's own (stable) order."""
    tools = []
    for action in fusion_actions.available():
        props = {s.name: _slot_schema(s) for s in action.slots}
        props["why"] = {"type": "string",
                        "description": "One short line: what this step is for."}
        text = action.purpose + (f" AFTERWARDS: {action.expect}" if action.expect else "")
        tools.append({"name": action.id, "description": text,
                      "input_schema": {
                          "type": "object", "properties": props,
                          "required": [s.name for s in action.slots if s.required]}})
    return tools


def _object(**props) -> dict:
    return {"type": "object", "properties": props}


#: The machine tests `simulate` answers (`kernel/athena_kernel/mechanics.py`).
SIMULATE_QUERIES = ("sweep", "mass", "balance", "statics", "beam", "buckle", "stress",
                    "print", "motion", "drive", "modal", "buckling", "thrust", "drag",
                    "topology", "make")

#: The full arguments of the queries added with SIMULATION_DYNAMICS.md, answered
#: by `simulate` with `args: {"help": true}`: the tool description holds one line
#: each, inside its 5,200 characters. Their own notes are `docs/sim/*.md`.
SIMULATE_DETAIL = {
    "make": (
        "make: whether each made body can be made as stated (read-only). A body's process "
        "is add_body(..., process=printed | machined | cast | molded), or this call's "
        "`process`; a body with none is named, not judged. Args: body, process, pull (x, "
        "y, z, -z, ... or a vector; not stated: x, y and z each tried, the least undercut "
        "first), min_draft_deg + draft_source, tool_axes (the side each tool comes from, +z from above; default "
        "all six, a 3-axis machine with the part turned), tool_radius_mm + tool_source, time_limit_s (45) - molded and cast: the "
        "UNDERCUT area (a point whose line along the pull meets the body again) and the "
        "area under the draft stated (or in bands under 0.5, 1, 2, 3 deg), with places; "
        "machined: the area no tool axis reaches, sharp inside corners along a tool axis "
        "a round tool cannot cut (count, length, places), inside radii under the tool's. "
        "Printed: `print` slices it. Sampled: a feature narrower than the spacing (given) "
        "can be missed. Acceptance kinds make_undercut (max_mm2), make_draft (max_mm2 "
        "under min_draft_deg), make_unreachable (max_mm2), make_sharp_inside (max)"),
    "topology": (
        "topology: topology optimization (SIMP on a voxel grid; numbers only, no body; the "
        "same arguments to `topology(...)` in a program return the shape as a solid for "
        "add_body, and the run is kept, so it costs nothing again). Args: space (the "
        "region material may fill: a body's name; in a program also a Part solid), fixed "
        "(regions held: body names or \"Body:faces(...)\"), loads ([{at: region, force_n: "
        "[fx, fy, fz]}], the total force), keep (regions that stay solid: bosses, bolt "
        "faces, seats), avoid (regions that stay empty: clearances, mating parts), volume "
        "(fraction of the space to fill, default 0.3), min_feature_mm, cell_mm (default "
        "about 24,000 cells), E_gpa + E_source (only scale the compliance; the shape does "
        "not depend on them), poisson (0.3), process (printed | machined | cast | molded "
        "| any: recorded; no manufacturing constraint shapes the result), max_iterations "
        "(120), time_limit_s (240, at most 900) - iterations, why it stopped, the fill "
        "reached, the stiffness against the whole space solid, the fraction left grey, the "
        "grid, and its limits: stiffest for these loads only, stiffness not strength (run "
        "stress on the result). The cells at held and loaded regions stay solid; a load on "
        "no material is NOT MEASURED"),
    "motion": (
        "motion: time-stepped dynamics in MuJoCo (its own process) of the parts as "
        "rigid bodies: mass and centre from `mass`, inertia from each exact solid. "
        "Args: drive {joint: \"hold\" | {path: [[t_s, value], ...]} (minimum jerk "
        "between points) | {torque: v or [[t_s, v]], source} | {servo: {target, kp, "
        "kd, max_torque}} | \"free\"}, payload {body, mass_g, source, at}, duration_s "
        "(1), dt_s (0.0002), start {joint: value}, friction / damping {joint: {value, "
        "source}}, table_friction, base (auto | fixed | table), masses, extra, tip "
        "{body, at}, collisions, frame_acceleration, gravity, samples, time_limit_s "
        "(30, at most 120), load_case {joint, side, instant, faces, body, fixed}. "
        "Answers per joint start, end, range, peak speed, the load it must hold "
        "(statics' sign, gravity and inertia) with its peak and time, what its "
        "shaft carries, the drive's torque; each base's reaction and whether it "
        "lifts off; contacts re-judged on the exact solids; the energy balance; "
        "the full series as a file. status is measured only with a complete "
        "mass, not cut short and energy closing within 1 %; else INCOMPLETE, CUT "
        "SHORT or COARSE STEP. A figure that is your own estimate is used and "
        "named. Gear links are couplings, not teeth in contact.\n"
        "controller {file: \"controllers/<name>.py\" (RATE_HZ, setup(io), "
        "step(t, sensors, state) -> {actuator: command}; log(name, value) is in "
        "scope), rate_hz (wins over RATE_HZ), seed, step_limit_s (1, at most 30), "
        "sensors {name: {kind: encoder | tachometer, joint, counts_per_rev | "
        "counts_per_mm, source}}, actuators {name: {kind: torque, joint, max} | "
        "{kind: dc, joint, motor, transmission {reduction, efficiency, source}} | "
        "{kind: servo, joint, motor}}}: your code runs in a process of its own at "
        "its rate, its commands held between calls: {torque}, {duty: -1..1} or "
        "{volts}, {target_deg}. A motor is drive's figures or \"electrical:<id>\". "
        "A joint has a drive or one actuator. Answers per actuator its torque, the "
        "fraction of the run saturated and when it began, peak and mean current; "
        "every clipped or ignored command with its first time; the step count and "
        "step()'s time on this computer (not a microcontroller's); what was ideal. "
        "A controller that raises or hangs ends the run there, with the line or "
        "the limit; the sensors, commands and log() traces are in the series file."),
    "drive": (
        "drive: whether each joint's motor holds and lifts its load, static (no "
        "time). motors {joint: {type: servo | dc, stall_torque_nm | "
        "stall_torque_kgf_cm, sec_per_60deg | no_load_speed_rpm, voltage_v, "
        "supply_v, stall_current_a, no_load_current_a, kp_nm_per_rad, "
        "kd_nm_s_per_rad, count, transmission {reduction | travel_mm_per_rev, "
        "efficiency}, source} | an electrical.json component id | {body}}; and "
        "statics' pose, payload, force, masses, extra, or sweep (true), steps, "
        "mode to test every pose over the limits; tip {body, at, direction}. "
        "Answers each joint's demanded torque against the motor's stall torque "
        "through its transmission, the worst pose and its margin, the current "
        "to hold, and the force the tip can push with. Tracking needs the loop "
        "gains, which nobody publishes: built-in gains are named as a guess; your "
        "own figures are used and listed with their sources."),
    "modal": (
        "modal: natural frequencies and mode shapes, finite elements (*FREQUENCY). "
        "body, fixed and/or supports [{faces, directions}], bodies (bonded where "
        "they touch), materials {body: ...}, print_frame, modes (6, at most 30), "
        "E_gpa, poisson, density_g_cm3 (each sourced, or one source), mesh_mm, "
        "converge. Each mode's Hz and where it moves most; rigid-body modes of a "
        "free body listed apart. Each figure is used as stated; its source is "
        "listed."),
    "buckling": (
        "buckling: linear buckling load factors (*BUCKLE): body, fixed, loads (as "
        "stress), supports, bodies, materials, print_frame, modes (4), E_gpa, "
        "poisson (sourced). The lowest factor and critical load, each mode's "
        "shape; an UPPER BOUND (perfect shape, elastic only)."),
    "thrust": (
        "thrust: propellers from a static thrust table YOU state with its source: "
        "table {rows: [{throttle | rpm, thrust_g | thrust_n, current_a}], source, "
        "voltage_v, disc_diameter_mm}, motors [{name, body, at, axis (the way it "
        "pushes), faces, table}], setting, pose, masses, extra, "
        "air_density_kg_m3 + source. Thrust-to-weight, hover setting and current "
        "(interpolated, never extrapolated: outside the table is NOT MEASURED), "
        "each motor's force as a ready `stress` load; momentum theory's ideal "
        "hover power is a lower bound."),
    "drag": (
        "drag: 1/2 rho v^2 Cd A with A the MEASURED silhouette of the bodies "
        "along `direction` (the way the air moves). cd + cd_source, speed_m_s + "
        "speed_source, air_density_kg_m3 + source, bodies, pose. Without cd, "
        "speed or density: the area and NOT MEASURED."),
}

SIMULATE_HELP = (
    "Test a machine, from the exact solids and the joint records; reads and "
    "changes nothing (a pose is computed, never applied). Every answer is a "
    "number with its assumptions in words. A pose is {joint: degrees or mm}; "
    "joints not named are at 0 (as built); a pose past a joint's limits is "
    "refused. Give the figures you believe are right and say where each came "
    "from in `source`: brief | datasheet | measured | calculated | guess (your "
    "own estimate), then text; they are used and listed in the answer. A figure "
    "you are unsure of can be a range. Queries and their args:\n"
    "- sweep: joints (names or {joint, from, to}; default range the joint's "
    "limits), steps (default 24), mode (each | together), at, ignore "
    "([[part, part, reason]] for what is meant to touch), min_gap_mm, reach "
    "({body, from_point}) - the FIRST COLLISION per pair of parts (step, onset "
    "angle bisected to 0.05, shared volume), and a body's farthest point. A pair "
    "already overlapping at the start is said so; only growth is a collision. "
    "Tested at the steps, so a thin obstacle can be missed: the step is "
    "reported\n"
    "- mass: pose, masses ({body: {mass_g, source}} for a body with no "
    "material), extra ([{name, mass_g, source, body, at}]) - mass and centre of "
    "mass per body, part and assembly; a body with no mass is MISSING and the "
    "total INCOMPLETE. A bought body weighs what its maker says (`mass_g` with a "
    "source on `add_body`, or `masses`), never a density times its stand-in's "
    "volume\n"
    "- balance: pose, masses, extra, footprint - whether the centre of mass is "
    "over the grounded base (or a stated footprint) and the margin in mm\n"
    "- statics: pose, payload ({mass_g, source, body, at}: `at` is where it "
    "sits in the as-built pose and it moves with `body`), force, joints, masses, "
    "extra, ratings ({joint: {value, source}}) - the torque (N*m) or force (N) "
    "each joint must hold, every term with its lever, and what its shaft, "
    "bearing or guide carries besides (force across and along the axis, N; "
    "moment across it about the joint's origin, N*m). Joint-side and static "
    "only; INCOMPLETE if a body outboard has no mass\n"
    "- beam: case (cantilever_tip, cantilever_udl, supported_center, "
    "supported_udl, fixed_center, fixed_udl), section ({rect: [b, h]}, "
    "{circle: d}, {tube: [D, d]} or {body, axis, at, load_along} read from a "
    "body), length_mm, E_gpa, source, load_n or load_n_per_mm, yield_mpa, "
    "self_weight - deflection and nominal bending stress\n"
    "- buckle: section, length_mm, E_gpa, source, yield_mpa, end (pinned, "
    "fixed_free, fixed_pinned, fixed_fixed), load_n - Euler's critical load and "
    "whether it holds\n"
    "- stress: a real linear-static finite-element solve of ONE body (gmsh and ccx "
    "on a copy of the solid; seconds for a small part). body, fixed (face selectors "
    "held in place, e.g. faces(at=\"min x\"): a support or a bolt), loads ([{faces, "
    "force_n: [fx, fy, fz]} (the total, spread over the faces) or {faces, "
    "pressure_mpa} (positive pushes in)]) and/or gravity, E_gpa + E_source, poisson "
    "+ poisson_source, yield_mpa + yield_source (or one `source` for all), mesh_mm "
    "(default from the body's size, stated), converge (solves again at half the "
    "size and says how far each answer moved), away_mm, probes ([{point}]: the "
    "stress at the nearest node) - peak von Mises and where, max displacement, "
    "safety factor, the reaction against the load, mesh size and count. A peak at a "
    "fixed or loaded face's edge depends on the mesh and is NOT a yield "
    "prediction: judge `peak_away_from_constraints`. Isotropic, linear, no contact. "
    "A force at a POINT, a moment, a missing value or a solver that is not here "
    "is answered NOT MEASURED with the reason\n"
    "- print: a layer-by-layer slice of each made body (or `body`) at the stated "
    "printer: layer_mm, line_width_mm, perimeters, overhang_deg (from vertical), "
    "bridge_mm, nozzle_mm, each with `layer_source`, `line_width_source`, ... or one "
    "`source`; one left out comes from `[print]` in project.toml, and what a missing "
    "one decides is NOT MEASURED. bed_z, orientations (true: each of six axes up, "
    "side by side), time_limit_s (45, at most 100) - with places: what is narrower "
    "than a line, short of the perimeters, overhang, bridges and their span, "
    "islands, bed contact, volume. slicer: true adds time, filament, support. Acceptance kinds print_unprinted, print_overhang, print_islands: a cut slice "
    "can fail one, never pass it\n"
    "No modulus, yield, mass or torque rating is stored anywhere: give yours. "
    "Any number may be {\"range\": [low, high]}: the "
    "query runs at the ends (every combination, at most 4 ranges) and answers "
    "each end's numbers and, for statics ratings, sweep and balance, whether "
    "that holds at every end or depends on the value.\n"
    "Also: motion (dynamics over time: drives, or your controllers/*.py in the loop, "
    "payload, lift-off, contacts, loads), drive (do the motors hold and lift it; tip force), modal (natural "
    "frequencies), buckling (load factors), thrust (from a stated thrust table), drag (measured "
    "area), topology (stiffest shape; topology() builds it), make (draft, undercuts, tool "
    "reach by process). stress also takes bodies (bonded), supports, print_frame (layers "
    "weaker across) and infill. For these, args {\"help\": true} gives the full arguments.")


#: Every query this description states in a line of its own answers that line to
#: `args: {"help": true}` too, so a shorter description (the MCP server's core
#: set, `athena_mcp.CORE_DESCRIPTIONS`) can state a query in one line and point
#: there without losing an argument.
for _line in SIMULATE_HELP.split("\n- ")[1:]:
    _query = _line.split(":", 1)[0]
    if _query in SIMULATE_QUERIES:
        SIMULATE_DETAIL.setdefault(_query, _line.split("\n", 1)[0])
SIMULATE_DETAIL["print"] += (
    ". slicer: true also runs a slicer already on this computer (PrusaSlicer, OrcaSlicer "
    "or BambuStudio, found in Applications or on PATH, or AI_CAD_SLICER) on each body "
    "alone, as it stands: estimated print TIME, FILAMENT length and grams, and the "
    "SUPPORT material in it. Also takes infill_pct + infill_source, supports (true or "
    "false) + supports_source, density_g_cm3 (the filament's, for grams) + "
    "density_source, filament_mm (its diameter) + filament_source, slicer_time_limit_s "
    "(120, at most 300); each may come from `[print]` too. What is not stated is the "
    "slicer's own default and is listed as that, as are its speeds and machine. No "
    "slicer, a slicer that fails or times out, no layer_mm, grams with no density and "
    "support with `supports` not stated are NOT MEASURED")
SIMULATE_DETAIL["stress"] += (
    ". infill {percent, wall_mm (or perimeters and line_width_mm), E_gpa + E_source and "
    "yield_mpa + yield_source of the infill if known, pattern}: a printed body's points "
    "within wall_mm of its surface are solid, deeper ones the infill; the infill's modulus "
    "and strength not stated are ESTIMATED (Gibson-Ashby E x rho^2, 0.3 x yield x "
    "rho^1.5) and named so; the answer gives the wall's and the core's peak stress apart "
    "and the core's safety factor. One body; not with print_frame")
del _line, _query

STUDY_HELP = (
    "Try values of the design's numbers and compare the test results. `vary` "
    "names one or two numbers the program states in `P`, each with the values to "
    "try (two give every combination; the design as it is gets a row of its "
    "own). Each variant is the design rebuilt with that value in a CAD kernel of "
    "its own: the design, its file and its history are not changed and no model "
    "is called. `tests`: objects with an `id` and either `kind` (an acceptance "
    "item with `accept`'s fields: PASS, FAIL or NOT MEASURED) or `query` (a "
    "`measure` or `simulate` query) with its `args`; a query's cell shows its "
    "headline numbers, or the ones at the dotted paths in `read` (e.g. "
    "\"total_mass_g\"). With no `tests`: the acceptance list, with `held` where "
    "`check` adds it. A number in a test may be {\"range\": [low, high]}. The "
    "answer is one table (value, volume in mm3, each test, seconds), the values "
    "at which every judging test passed, and the total time. At most 40 "
    "variants; those not reached inside `time_limit_s` (default 300, at most "
    "900) are listed as not run. It measures what is asked and searches for "
    "nothing. Reads the design; for a design with a program.")


def core_tools() -> list[dict]:
    return [
        {"name": "state",
         "description": "Read the part as measured right now: bodies with sizes "
                        "and volumes, faces, parameters, the timeline.",
         "input_schema": _object()},
        {"name": "part",
         "description": "Look a real part up in the parts library: a screw, nut, "
                        "washer or hole size, by name and size (\"M3 socket head "
                        "cap screw\", \"M4 hex nut\", \"M3 clearance hole\"). "
                        "Returns its dimensions as numbers with tolerances, where "
                        "each was read, and whether two kinds of source agree. "
                        "Several matches come back as a list to choose from; no "
                        "match says so. Read-only.",
         "input_schema": {"type": "object", "properties": {
             "query": {"type": "string",
                       "description": "a part, a standard, a size"}},
             "required": ["query"]}},
        {"name": "measure",
         "description": "Measure the part as it stands, from its exact solids; "
                        "reads and changes nothing. A target is a body name, a "
                        "point [x, y, z], or a face: {\"body\": \"Case\", "
                        "\"face\": \"+z\"} (the flat face reaching furthest "
                        "that way; top/bottom too) or its index. Queries and "
                        "their args:\n"
                        "- distance: a, b (two targets) - the gap and the "
                        "nearest points\n"
                        "- clearance: a, b (bodies; b optional = every other "
                        "body), required_mm - the gap with a verdict\n"
                        "- interference: a, b (bodies, both optional) - the "
                        "volume they share\n"
                        "- wall_thickness: body, min_mm, region - the thinnest "
                        "wall and where (sampled: it can read a wall thicker "
                        "than it is, never thinner)\n"
                        "- section: plane ({\"z\": 10} or {\"point\": [...], "
                        "\"normal\": [...]}), bodies - area and outline\n"
                        "- fit: body (a placed library part), "
                        "min_engagement_mm, min_clearance_mm",
         "input_schema": {"type": "object", "properties": {
             "query": {"type": "string", "enum": [
                 "distance", "clearance", "interference", "wall_thickness",
                 "section", "fit"]},
             "args": {"type": "object",
                      "description": "the query's arguments, as listed"}},
             "required": ["query"]}},
        {"name": "simulate",
         "description": SIMULATE_HELP,
         "input_schema": {"type": "object", "properties": {
             "query": {"type": "string", "enum": list(SIMULATE_QUERIES)},
             "args": {"type": "object",
                      "description": "the query's arguments, as listed"}},
             "required": ["query"]}},
        {"name": "study",
         "description": STUDY_HELP,
         "input_schema": {"type": "object", "properties": {
             "vary": {"type": "object",
                      "description": "{name in P: [values]}, one or two names"},
             "tests": {"type": "array", "items": {
                 "type": "object",
                 "properties": {"id": {"type": "string"},
                                "kind": {"type": "string",
                                         "enum": list(acceptance.KINDS)},
                                "query": {"type": "string"},
                                "args": {"type": "object"},
                                "read": {"type": "array", "items": {"type": "string"}}},
                 "required": ["id"]}},
             "time_limit_s": {"type": "number"}},
             "required": ["vary"]}},
        {"name": "look",
         "description": "A shaded picture of the part as it stands, from one "
                        "side. For what only an eye judges; read numbers from "
                        "`state` and `measure`.",
         "input_schema": {"type": "object", "properties": {
             "view": {"type": "string", "enum": ["iso", "front", "right", "top"],
                      "description": "default iso"}}}},
        {"name": "accept",
         "description": "Declare the ACCEPTANCE LIST: what the part must be, as "
                        "items the harness measures. Call it before building, "
                        "and again to add an item; an item with an id you "
                        "already used replaces it (and is reported as revised). "
                        "Items are never removed: an item that cannot be met is "
                        "given up at `done`. A number may be {\"range\": [low, "
                        "high]} (its source where that number's source goes): the "
                        "item passes only if it passes at every end. A `guess` is used and "
                        "named. Kinds:\n"
                        + "\n".join(
                            f"- {k}: {v}" for k, v in acceptance.KINDS.items()),
         "input_schema": {"type": "object", "properties": {
             "items": {"type": "array", "items": {
                 "type": "object",
                 "properties": {
                     "id": {"type": "string",
                            "description": "short name: lower-case, digits, - _"},
                     "says": {"type": "string",
                              "description": "what it asks for, one sentence, "
                                             "in the person's words"},
                     "kind": {"type": "string", "enum": list(acceptance.KINDS)}},
                 "required": ["id", "says", "kind"]}}},
             "required": ["items"]}},
        {"name": "script",
         "description": "Escape hatch: run kernel Python as ONE guarded step when "
                        "no action fits. It runs in a transaction; afterwards "
                        "the kernel checks what you declared in `expect`, and "
                        "a miss rolls the whole script back with the numbers.\n"
                        + guarded_script.EXPECT_HELP,
         "input_schema": {"type": "object", "properties": {
             "code": {"type": "string", "description": "Python, millimetres."},
             "expect": {"type": "object",
                        "description": "The change this script makes; see above. "
                                       "`volume` is required."},
             "why": {"type": "string",
                     "description": "One short line: what this step is for."}},
             "required": ["code", "expect"]}},
        {"name": "check",
         "description": "Measure the part as it stands and list the findings "
                        "with numbers, then the acceptance list item by item, "
                        "then what it measured unasked: bodies that share volume "
                        "as built and each made body's thinnest wall, with where.",
         "input_schema": _object()},
        {"name": "rewind",
         "description": "Change the part built so far by changing its recipe "
                        "(the numbered actions), then replay it with no model "
                        "call. All or nothing: a change that does not build "
                        "leaves the part as it was.\n" + rewind_edit.REWIND_PROTOCOL,
         "input_schema": {"type": "object", "properties": {
             "changes": {"type": "array", "items": {"type": "object"},
                         "description": "At most 6 changes; see the protocol."}},
             "required": ["changes"]}},
        {"name": "ask_user",
         "description": "Ask the person one question and wait for the answer. "
                        "When the answer is one of a few, pass them as `options` "
                        "(2 to 6 short choices): the person taps one, or types "
                        "something else.",
         "input_schema": {"type": "object", "properties": {
             "question": {"type": "string"},
             "options": {"type": "array", "items": {"type": "string"}}},
             "required": ["question"]}},
        {"name": "done",
         "description": "End the run. Refused while a measured acceptance item "
                        "fails. State plainly "
                        "what was built and anything that is not as asked; the "
                        "harness adds each item's measured result.",
         "input_schema": {"type": "object", "properties": {
             "summary": {"type": "string"},
             "give_up": {"type": "array", "description":
                         "Items you could not meet, each with the reason. The "
                         "run then ends as not done.",
                         "items": {"type": "object", "properties": {
                             "id": {"type": "string"},
                             "why": {"type": "string"}},
                             "required": ["id", "why"]}}},
             "required": ["summary"]}},
    ]


PROGRAM_HELP = (
    "Build the WHOLE design as one FreeCAD Part program; it replaces the design "
    "every call (a program that raises changes nothing); to change a few lines of "
    "it, `program_edit`. Millimetres, Z up. Names: "
    "`App`, `Part`, `V(x, y, z)`, `math`; it may import `numpy`, `scipy`, `re`, "
    "`random` (seed it: an unseeded draw is said, since the design would differ "
    "each build), `statistics`, `fractions`, `decimal`, `itertools`, `functools`, "
    "`collections`, `heapq`, `bisect`, `operator`, `copy`, `string`, `dataclasses`, "
    "`enum`, `typing`, `json`, and nothing that reads or writes a file, runs a "
    "program or reaches the network (numpy's and scipy's file functions are "
    "refused). `add_body(name, shape)` puts a solid in "
    "the design, `body(name)` reads one back. Parts and joints, nothing defaulted: "
    "`make_part(name, [bodies], grounded=)`, `joint(name, moving=, fixed=, kind=, "
    "origin=, axis=, range=(lo, hi))` (positive turns `moving` right-handed about "
    "`axis`; exactly one grounded part); `link(name, driver, driven, ratio)` ties "
    "joints that turn together (meshed gears: link each pair, ratio negative for "
    "an outside pair, -12/36 for a 12-tooth pinion on a 36-tooth gear; unlinked, "
    "a meshed gear turned alone hits its neighbour); `frame(name, origin, x=, z=)`, "
    "`direction('+X')`. Read-only measurements by body name: `bbox volume overlap "
    "clearance diametral(shaft, bore) farthest(name) angle_from(point, toward) wall "
    "sweep(joint, lo, hi)`, for `assert`s. Finishing, each returns a new shape: "
    "`round_edges(shape, r, which)` and `chamfer_edges(shape, d, which)` (which: "
    "outside, vertical, top, bottom, all), `boss(at, d, h, hole_d=None, axis='+Z')`, "
    "`rib(start_xy, end_xy, h, t, base_z)`, `hole(shape, at, d, depth=None, "
    "axis='-Z')`, `counterbore(shape, at, d, cb_d, cb_depth, depth=None, "
    "axis='-Z')`. State the numbers a person might change in a top-level "
    "`P = {\"name\": number, ...}`: they become the design's parameters. "
    "SAY WHAT EACH BODY IS: `add_body(name, shape, kind=)`: `made` (the default: you "
    "design it and it is manufactured), `bought` (a servo, motor, board, bearing: one "
    "purchased unit; its walls are the maker's, its mass the maker's number), `hardware` "
    "(a standard screw, nut, washer), `stock` or `reference`. A stand-in for a library "
    "part says what it stands for, `add_body(name, shape, kind=\"bought\", library=id, "
    "mass_g=, mass_source=\"datasheet: ...\")`, and is told how far its size is from "
    "the part; a bought mass with no `mass_g` is MISSING, never a density guess. "
    "`mount(body, on=, by=[screws])` says what carries a bought body and what holds it: "
    "it is its own part (an assembly's `use` gives it back in `.mounted`), moves with "
    "its carrier, and `held` reads the screws, so a joint a mounted body drives names "
    "that body's part. `library_part(id)` is a real part from the library (find its "
    "id with `part`): `.shape` in its own frame, `.interfaces` (such as shaft or seat: "
    "origin, axis), `.at(origin, x='+X', z='+Z')` the solid placed there, "
    "`.point(name, ...)` / `.axis(name, ...)` an interface after the same move. Screws "
    "and nuts too: `library_part(\"iso-4762-m2\", length_mm=8).at(...)` given straight to "
    "`add_body` is a library fastener, which `held` takes as held by its thread "
    "(a copy, fuse or cut of it is not). The kernel's ready-made operations "
    "(involute gears that mesh, gear trains, hinges, threads, shells, patterns, "
    "text; `catalog` lists them and their slots) are `ops.<id>(slot=value, ...)` "
    "on bodies by name, and `ops.set_material(material, [bodies])` gives bodies "
    "a material. `import_step(\"imports/motor.step\", name=, kind=, at=, rotate=, "
    "part=)` brings in a STEP (or an STL / 3MF mesh) another CAD wrote, from the "
    "project's folder, as bodies (one per solid, named after the file's parts) and "
    "returns their names; the harness reads the file, the program never does. No "
    "imports beyond math; no other files.")


def program_tool() -> dict:
    return {"name": program_recipe.ACTION,
            "description": PROGRAM_HELP,
            "input_schema": {"type": "object", "properties": {
                "code": {"type": "string",
                         "description": "The whole program, millimetres."},
                "why": {"type": "string",
                        "description": "One short line: what this version changes."}},
                "required": ["code"]}}


PROGRAM_EDIT = "program_edit"


def program_edit_tool() -> dict:
    return {"name": PROGRAM_EDIT,
            "description": (
                "Change part of the program `program` last built, instead of sending it "
                "all again: each edit replaces `old` (copied exactly from the program, "
                "and found exactly once) with `new`, in order, and the whole edited "
                "program then runs as `program` does (a program that raises changes "
                "nothing). Use `program` for a rewrite."),
            "input_schema": {"type": "object", "properties": {
                "edits": {"type": "array", "minItems": 1, "items": {
                    "type": "object", "properties": {
                        "old": {"type": "string",
                                "description": "Text in the program, exactly, occurring once."},
                        "new": {"type": "string", "description": "What replaces it."}},
                    "required": ["old", "new"]}},
                "why": {"type": "string",
                        "description": "One short line: what this version changes."}},
                "required": ["edits"]}}


def apply_edits(code: str, edits) -> tuple[str | None, str]:
    """(the edited program, '') or (None, why not). Each edit's `old` must
    occur exactly once in the program as the earlier edits left it."""
    if not isinstance(edits, list) or not edits:
        return None, "`edits` is a list of {old, new}"
    for n, e in enumerate(edits, 1):
        if not isinstance(e, dict) or not isinstance(e.get("old"), str) \
                or not isinstance(e.get("new"), str):
            return None, f"edit {n} needs `old` and `new`, both text"
        old = e["old"]
        if not old:
            return None, f"edit {n}: `old` is empty"
        count = code.count(old)
        if count != 1:
            head = " ".join(old.split())[:60]
            return None, (f"edit {n}: `old` ({head!r}) occurs {count} times in the "
                          f"program; it must occur exactly once"
                          + (" (copy it exactly, spaces and line breaks included)"
                             if count == 0 else " (include more of the lines round it)"))
        code = code.replace(old, e["new"], 1)
    return code, ""


def tools(mode: str | None = None) -> list[dict]:
    """The whole tool list. Deterministic, so the cached prefix is stable.

    `program` (the default authoring mode): the core tools without `script`,
    plus `program`. `actions`: the core tools plus one tool per catalog action,
    as before 2026-11-27."""
    mode = mode or authoring()
    review = [INTENT_TOOL, CRITIQUE_TOOL] if design_review() else []
    ported = list(agent_tools.SPECS)
    if mode == "actions":
        return core_tools() + review + ported + action_tools()
    return ([t for t in core_tools() if t["name"] != "script"] + review + ported
            + [program_tool(), program_edit_tool()])


# ─── the run ────────────────────────────────────────────────────────────────

def _clip(text, n: int = RESULT_CHARS) -> str:
    text = str(text or "")
    return text if len(text) <= n else "…" + text[-(n - 1):]


class Sized(str):
    """A tool's WHOLE answer that can also say itself in fewer characters
    (FULL_ANSWERS.md §1). A handler returns its whole text; only the caller
    sizes a reply: over MCP `athena_mcp._fit` (20,000 characters, then a file),
    and a caller with a limit through `fit`, which asks `shorter(n)` for the form the
    answer had when its handler cut it itself (the summary kept, the numbers
    cut). Any string operation on it gives a plain `str`, the whole text."""

    def __new__(cls, text, shorter):
        made = super().__new__(cls, str(text))
        made.shorter = shorter
        return made


def fit(text, n: int, shorter_n: int | None = None) -> str:
    """*text* sized to *n* characters for a caller with a limit (the app's
    loop and its workers until 2026-12-08; now the tests' scripted loop,
    `tests/_tool_driver.py`): whole when it fits, else its own shorter form if it has
    one (`Sized`, asked for *shorter_n* characters, else *n*), clipped from
    the front at *n* as every result is."""
    if isinstance(text, Sized) and len(text) > n:
        return _clip(text.shorter(shorter_n or n), n)
    return _clip(text, n)


def _failed(head: str, error) -> Sized:
    """A failed operation's answer: the whole error; its shorter form is the
    one the app's loop had (the error's END, where a traceback says what)."""
    error = str(error or "")
    return Sized(head + error, lambda n: head + _clip(error))


def _ok(stdout, tail: str, notes=()) -> Sized:
    """A built operation's answer: everything the program printed, whole, then
    what the kernel said of it (*notes*, never cut), then *tail*; its shorter
    form keeps the last 600 characters printed, as before."""
    out = str(stdout or "ok")
    said = "".join(f"\n{n}" for n in notes or ())
    return Sized(f"OK. {out}{said}{tail}", lambda n: f"OK. {_clip(out, 600)}{said}{tail}")


def _pairs(args: dict) -> list[tuple[str, float]]:
    """(name, value_mm) from a `user_parameters` call's slots."""
    def items(v):
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return list(v) if isinstance(v, (list, tuple)) else []
    out = []
    for name, value in zip(items(args.get("names")), items(args.get("values_mm"))):
        try:
            out.append((str(name), float(value)))
        except (TypeError, ValueError):
            continue
    return out


def part_answer(args) -> tuple[str, bool]:
    """`part`'s answer. It needs no run, so the MCP server answers it without
    opening one (and so without the kernel)."""
    text = parts_library.part(args.get("query"), runtime._project_folder,
                              research=False)
    if text.startswith("No part in the library"):
        known = agent_tools.board_or_connector(str(args.get("query") or ""))
        if known:
            return known, False
    return text, False


def measure_answer(args) -> tuple[str, bool]:
    """`measure`'s answer. It needs no run: the design reviewer asks it too."""
    query = str(args.get("query") or "").strip()
    given = args.get("args") or {}
    if not isinstance(given, dict):
        return "`args` is an object of the query's arguments.", True
    try:
        answer = llm.measure(query, **given)
    except llm.PipelineCancelled:
        raise
    except llm.PipelineError as exc:
        return f"Could not measure: {exc}", True
    return json.dumps(answer, default=str), False


def simulate_answer(args) -> tuple[str, bool]:
    """`simulate`'s answer, likewise."""
    query = str(args.get("query") or "").strip()
    if query not in SIMULATE_QUERIES:
        return f"`query` is one of {', '.join(SIMULATE_QUERIES)}.", True
    given = args.get("args") or {}
    if not isinstance(given, dict):
        return "`args` is an object of the query's arguments.", True
    if given.get("help") is True:
        return SIMULATE_DETAIL.get(
            query, f"{query}: its arguments are in this tool's description."), False
    llm.note_progress(f"simulate {query}: running in the CAD kernel")
    try:
        answer = llm.measure(query, **given)
    except llm.PipelineCancelled:
        raise
    except llm.PipelineError as exc:
        return f"Could not simulate: {exc}", True
    return Sized(simulate_text(answer), lambda n: simulate_text(answer, n)), False


class _Run:
    """What one turn holds: the pipeline module, the context and the counters."""

    # Defaults for a run built without `__init__` (a test does): no head start,
    # nothing measured ahead. `spawn` None means `_now`.
    spawn = None
    precomputed: dict = {}
    pending: dict = {}
    _taken = None

    def __init__(self, pl, ctx, run, sess):
        self.pl, self.ctx, self.run, self.sess = pl, ctx, run, sess
        self.calls = self.actions = self.failures = 0
        # what the last program printed and what the kernel said of it
        # (`notes`: an unseeded random draw, an operation caught), for
        # `build` over MCP, which answers in a shape of its own
        self.printed, self.notes = "", []
        self.summary = ""
        self.finished = False
        self.refusals = 0
        self.picture = None
        # The design review (`design_review()`): how many builds have
        # succeeded, which one was last looked at and last critiqued.
        self.intent: list[dict] | None = None
        self.builds = self.looked_at = self.critiqued_at = 0
        self.critique_record: dict | None = None
        self.settled: list = []
        #: Each acceptance item's deep result, kept by the design it was
        #: measured on and the item (`results`); the last call's counts.
        self._kept: dict = {}
        #: Answers measured ahead, on copies, while the model thought
        #: (`precompute.py`), by the same keys as `_kept`; taken, never counted
        #: as reused.
        self.precomputed: dict = {}
        #: key -> an Event, set when the head start measuring it is done: a
        #: call that needs the same thing waits for it rather than measure it
        #: a second time beside it.
        self.pending: dict = {}
        #: `spawn(fn)` starts *fn* and returns a function that gives its value.
        #: The MCP server sets it to run a check's independent measurements at
        #: once; unset, it runs *fn* now, in order, as it always did.
        self.spawn = _now
        self._taken = None
        self.reused_items = self.measured_items = 0
        #: The acceptance list, the same list object the context and the
        #: session hold, so what is declared is what is saved.
        self.items = ctx.acceptance
        if ctx.plan is None:
            ctx.plan = {"parameters": [], "steps": [], "design_intent": {}}
        ctx.plan.setdefault("parameters", [])
        ctx.plan.setdefault("steps", [])
        #: The ported tools' state (`agent_tools.py`): pages fetched this run
        #: for the quote check, facts checked, chats started; `client_asks` is
        #: set by the MCP server, whose client asks the person itself.
        self.sources: list = []
        self.facts: list = []
        self.chats_started = 0
        self.client_asks = False
        #: Set by the MCP server (owner, 2026-11-29: "only report and let
        #: Claude Code decide"): `done` reports what is failing, unmeasured
        #: or given up and ENDS the run; it never refuses and never keeps
        #: the run open. A research arm leaves it False.
        self.client_decides = False
        #: The design's file, when the MCP server named one (`project_files.py`,
        #: ENGINEERING_MCP.md section 4): the program is the FILE's text, and
        #: `program`, `program_edit`, `undo` and `rewind` write it back. None
        #: for a scratch design and in a research arm.
        self.file = None
        self.history: list = []

    # each handler returns (text, is_error)

    def state(self, _args):
        self.ctx.refresh_state()
        return self.ctx.state_text, False

    def measure(self, args):
        return measure_answer(args)

    def simulate(self, args):
        query = str(args.get("query") or "").strip()
        given = args.get("args")
        if query in SIMULATE_QUERIES and isinstance(given, dict) and ranges.has(given):
            return self._simulate_ranged(query, given)
        return simulate_answer(args)

    def _simulate_ranged(self, query, given):
        """`simulate` at every end of the ranges in its arguments (`ranges.py`)."""
        try:
            found = ranges.checked(given)
        except ValueError as exc:
            return str(exc), True
        rows, warnings = [], []
        for end in ranges.ends(found):
            at = ranges.label(end)
            llm.note_progress(f"simulate {query} at {at}")
            try:
                answer = llm.measure(query, **ranges.at(given, end))
            except llm.PipelineCancelled:
                raise
            except llm.PipelineError as exc:
                rows.append((at, None, f"could not simulate: {exc}"))
                continue
            rows.append((at, ranges.verdict_of(query, answer),
                         ranges.headline(query, answer)))
            warnings += [w for w in (answer.get("warnings") or []) if w not in warnings]
        return Sized(ranges.report(query, rows, warnings, given),
                     lambda n: ranges.report(query, rows, warnings, given, n)), False

    def study(self, args):
        """Values of `P` against test results, on copies (`study.py`)."""
        return study.handle(self, args, measure=_measure, held=held_gate())

    def look(self, args):
        view = str(args.get("view") or "iso").strip().lower()
        if view not in LOOK_VIEWS:
            return f"view is one of {', '.join(LOOK_VIEWS)}.", True
        if not (self.ctx.state or {}).get("bodies"):
            return "There is nothing to look at yet: the design has no body.", True
        path = llm.LOG_DIR / f"look-{self.calls}-{view}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        try:
            reply = llm.send_request_to_fusion("render", render={view: str(path)},
                                               timeout=LOOK_SECONDS)
        except llm.PipelineCancelled:
            raise
        except llm.PipelineError as exc:
            return f"No picture: {exc}", True
        if not path.exists():
            return f"No picture: {reply.get('error') or 'the CAD drew none'}", True
        self.picture = path
        self.saw_picture()
        return f"The part from the {view}, as it stands.", False

    def saw_picture(self):
        """The latest build has been looked at (`look`, or the MCP `render`)."""
        self.looked_at = self.builds

    def built(self):
        self.builds += 1

    def intent_(self, args):
        features = args.get("features")
        if not isinstance(features, list) or not 3 <= len(features) <= 12 or not all(
                isinstance(f, dict) and str(f.get("feature") or "").strip()
                and str(f.get("why") or "").strip() for f in features):
            return ("`intent` takes 3 to 12 features, each {feature, why}: what a real "
                    "one of these has."), True
        self.intent = [{"feature": " ".join(str(f["feature"]).split()),
                        "why": " ".join(str(f["why"]).split())} for f in features]
        self.run.log(AGENT, {"tool": "intent"}, {"features": self.intent})
        return ("Intent noted: " + "; ".join(f["feature"] for f in self.intent)
                + ". Build it, look at it, and critique it against this list."), False

    def critique(self, args):
        if not self.builds:
            return "There is nothing built to critique yet.", True
        if self.looked_at != self.builds:
            return ("Look at the design as it stands first (`look`): the critique is "
                    "of what you see, after your last build."), True
        features, issues = args.get("features"), args.get("issues")
        if not isinstance(features, list) or not isinstance(issues, list):
            return "`critique` takes `features` and `issues` (lists).", True
        said = {" ".join(str(f.get("feature") or "").split()).lower(): f
                for f in features if isinstance(f, dict)}
        missing = [f["feature"] for f in (self.intent or [])
                   if f["feature"].lower() not in said]
        if missing:
            return ("Say for every intent feature whether it is present: missing "
                    + "; ".join(missing) + "."), True
        absent = [k for k, f in said.items() if f.get("present") is False
                  and not str(f.get("why") or "").strip()]
        if absent:
            return ("A feature that is not present needs `why`: " + "; ".join(absent)
                    + ". Or build it and look again."), True
        if any(not isinstance(i, dict) or not str(i.get("issue") or "").strip()
               or not str(i.get("why_it_stays") or "").strip() for i in issues):
            return "Each issue needs `issue` and `why_it_stays`.", True
        self.critiqued_at = self.builds
        self.critique_record = {"features": features, "issues": issues, "build": self.builds}
        self.run.log(AGENT, {"tool": "critique"}, self.critique_record)
        present = sum(1 for f in features if isinstance(f, dict) and f.get("present"))
        return (f"Critique noted: {present}/{len(features)} intent features present, "
                f"{len(issues)} issue(s) left. Fix what you can; `done` accepts this "
                f"critique until the next build."), False

    def take_picture(self):
        """The picture `look` just drew, once: it goes into that tool result."""
        picture, self.picture = self.picture, None
        return picture

    def part(self, args):
        return part_answer(args)

    def findings(self):
        return design_checks.physical_findings(self.ctx.state)

    def results(self, deep: bool, found=None):
        """The acceptance list against the part as it stands. *deep* also asks
        the kernel the geometric questions (a gap, an overlap, a wall), which
        take a moment; the cheap pass is arithmetic over the state."""
        if not deep:
            return acceptance.evaluate(self.items, self.ctx.state, measure=None,
                                       held=False)
        # Each item's measurement is kept against the design it was made on:
        # the same design and the same item give the same answer. A `done`
        # straight after a `check` (every exp5 run), a second `check` with
        # nothing built between, and a `check` after an `accept` that changed
        # one item (exp6) measured everything again: 41% of exp5's kernel
        # time in check and done measured a design that had not changed.
        out: list = []
        design = design_hash(self.ctx.state)
        units = list(self.items)
        if held_gate() and not any(i["kind"] == "held" for i in units):
            units.insert(0, None)            # the harness's own `held` item
        reused = 0
        plan, started = [], {}
        for n, unit in enumerate(units, 1):
            llm.note_progress(
                f"check: item {n} of {len(units)} "
                f"({'held and take-apart' if unit is None else unit.get('id', '?')})",
                n - 1, len(units))
            key = unit_key(design, unit)
            if key in self._kept:
                reused += 1
                plan.append((key, self._kept[key], None))
            elif self._take_precomputed(key) is not None:
                # measured while the model was thinking (`precompute.py`): the
                # same measurement, counted as measured now, as it was
                plan.append((key, self._taken, None))
            elif key in started:
                reused += 1                  # the same item twice: measured once
                plan.append((key, None, started[key]))
            else:
                state = self.ctx.state
                started[key] = (self.spawn or _now)(
                    lambda unit=unit, state=state: acceptance.evaluate(
                        [] if unit is None else [unit], state, measure=_measure,
                        held=unit is None))
                plan.append((key, None, started[key]))
        for key, got, join in plan:
            if join is not None:
                got = join()
            if key not in self._kept:
                if len(self._kept) > 512:
                    self._kept.clear()
                self._kept[key] = got
            out += got
        self.reused_items, self.measured_items = reused, len(units) - reused
        return out

    def _take_precomputed(self, key):
        """A measurement a head start made (or is making: wait for it); the
        value is left in `_taken` and returned, None when there is none."""
        wait = self.pending.get(key)
        with timing.waiting("precompute"):
            while wait is not None and not wait.wait(0.25):
                llm.raise_if_cancelled()
        self._taken = self.precomputed.pop(key, None)
        if self._taken is not None:
            timing.note("precomputed")
        return self._taken

    def acceptance_line(self) -> str:
        """One line after an operation, once there is a list to report on."""
        if not self.items:
            return ""
        return "\n" + acceptance.digest(self.results(deep=False))

    def check(self, _args):
        self.ctx.refresh_state()
        # With a `spawn` (the MCP server's), the unasked facts are measured
        # beside the acceptance items, not after them; the answer is the same.
        ahead = (self.spawn(self.unasked_facts) if self.spawn not in (None, _now) else None)
        found = self.findings()
        lines = [f"note {f.code}: {f.text}" for f in found]
        out = llm.state_digest(self.ctx.state) + ("\n" + "\n".join(lines) if lines else "")
        if self.items:
            out += "\n" + acceptance.report(self.items, self.results(deep=True))
            if self.reused_items and not self.measured_items:
                out += ("\n(Nothing has changed since the last check, so these "
                        "are its measurements.)")
            elif self.reused_items:
                out += (f"\n({self.reused_items} item(s) were measured before on "
                        f"this same design and are reused; {self.measured_items} "
                        f"measured now.)")
        else:
            out += ("\nThere is no acceptance list yet: declare it with "
                    "`accept` before `done`.")
        facts = ahead() if ahead is not None else self.unasked_facts()
        if facts:
            out += ("\nMEASURED WITHOUT BEING ASKED (facts, no verdict):\n"
                    + "\n".join(f"- {line}" for line in facts))
        return out, False

    def unasked_facts(self) -> list[str]:
        """`design_checks.measured_facts` for the design as it stands, kept
        against that design so a second `check` with nothing built between
        measures nothing again (`AI_CAD_FACTS`, `design_checks.facts_on`)."""
        if not design_checks.facts_on() or not (self.ctx.state or {}).get("bodies"):
            return []
        design = design_hash(self.ctx.state)
        key = (design, "unasked facts")
        if key not in self._kept:
            llm.note_progress("check: shared volume and the thinnest walls", 0, 1)
            if self._take_precomputed(key) is not None:
                self._kept[key] = self._taken
            else:
                self._kept[key] = design_checks.measured_facts(self.ctx.state, _measure)
        return self._kept[key]

    def accept(self, args):
        merged, _, notes = acceptance.merge(self.items, args.get("items"))
        self.items[:] = merged
        self.ctx.refresh_state()
        out = (f"The acceptance list holds {len(self.items)} item(s)."
               + ("".join(f"\n{n}" for n in notes)))
        if self.items and all(i["kind"] == "stated" for i in self.items):
            out += ("\nNo item has a number the harness can measure, so "
                    "nothing will be checked at `done`.")
        return out + "\n" + acceptance.digest(self.results(deep=False)), False

    def ask_user(self, args):
        question = str(args.get("question") or "").strip()
        if not question:
            return "ask_user needs a `question`.", True
        options = runtime.clean_options(args.get("options"))
        return (runtime.ask_user(question, options) if options
                else runtime.ask_user(question)), False

    def done(self, args):
        said = str(args.get("summary") or "").strip() or "Done."
        give_up, bad = acceptance.parse_give_up(args.get("give_up"))
        notes: list[str] = []
        if bad:
            if not self.client_decides:
                return "`done` REFUSED: " + "; ".join(bad) + ".", True
            notes.append("Not used (`give_up`): " + "; ".join(bad) + ".")
        if (design_review() and self.builds and self.critiqued_at != self.builds
                and not self.client_decides):
            self.refusals += 1
            return ("`done` REFUSED: the design as it stands has not been critiqued. "
                    "`look` at it, then `critique` it against your `intent` list."
                    if self.intent else
                    "`done` REFUSED: state what a real one has with `intent`, then "
                    "`look` at the design and `critique` it."), True
        if self.actions and not self.items:
            if not self.client_decides:
                return ("`done` REFUSED: this turn built the part and declared no "
                        "acceptance list. Call `accept` with the numbers the "
                        "request asked for, check the part against them, then call "
                        "`done` again."), True
            notes.append("No acceptance list was declared, so nothing was measured "
                         "against the request.")
        self.ctx.refresh_state()
        results = self.results(deep=True)
        why = acceptance.refusal(results, give_up)
        if why:
            if not self.client_decides:
                self.refusals += 1
                return why, True
            known = {r.id for r in results} | {r.id.split(":", 1)[0] for r in results}
            gone = {g["id"] for g in give_up}
            failing = [r.id for r in results if r.status == acceptance.FAIL
                       and r.id not in gone and r.id.split(":", 1)[0] not in gone]
            if failing:
                notes.append(f"{len(failing)} measured item(s) fail: "
                             + ", ".join(failing) + ". The run ends as not done and "
                             "records that; nothing was held back.")
            strays = [g["id"] for g in give_up if g["id"] not in known]
            if strays:
                notes.append("Not on the list (ignored): " + ", ".join(strays) + ".")
        settled = acceptance.settle(results, give_up)
        self.settled = settled
        if not self.ctx.recipe:
            said += " (Nothing was built.)"
        block = acceptance.report(self.items, settled)
        unmeasured = [r.id for r in settled if r.status == acceptance.UNMEASURED]
        if unmeasured and self.client_decides:
            notes.append("Not measured (no verdict either way): "
                         + ", ".join(unmeasured) + ".")
        self.summary = said + ("\n\n" + block if block else "")
        self.finished = True
        return "Run ended." + "".join("\n" + n for n in notes), False

    def rewind(self, args):
        ctx = self.ctx
        changes = args.get("changes")
        if not ctx.recipe:
            return "There is nothing built to rewind: build with the actions.", True
        rewound = rewind_edit.apply(ctx.recipe, ctx.plan, changes)
        if isinstance(rewound, str):
            return (f"REFUSED: {rewound} Keep every change that was right and "
                    f"fix only what this names."), True
        base_plan = json.loads(json.dumps(ctx.plan))
        base_recipe = [dict(e) for e in ctx.recipe]
        ok, why = recipe_runs.build_rewind(ctx, base_plan, base_recipe, rewound)
        if not ok:
            return f"DID NOT BUILD: {why}", True
        self.actions += len(rewound.changed)
        self.built()
        wrote = ""
        if self.file is not None:
            program = next((e["args"].get("code") for e in ctx.recipe
                            if e.get("action") == program_recipe.ACTION), None)
            wrote = self.write_file(program) if program else ""
        return ("Changed the part: " + "; ".join(rewound.lines[:6])
                + ". " + llm.state_digest(ctx.state)
                + (f"\n{wrote}" if wrote else "") + self.acceptance_line()), False

    def action(self, action_id, args):
        pl, ctx = self.pl, self.ctx
        action = fusion_actions.get(action_id)
        slots = {k: v for k, v in args.items() if k != "why"}
        why = " ".join(str(args.get("why") or "").split())
        args = recipe_runs._resolve_slot_names(
            action, fusion_actions.normalise_args(action, dict(slots)), ctx)
        try:
            script = fusion_actions.render(action, args)
        except fusion_actions.ActionError as exc:
            return f"REFUSED: {exc}", True
        script, _ = llm.normalise_script(script)
        problem = llm.check_script(script)
        if problem:
            return f"REFUSED before the CAD: {problem}", True
        runtime.emit("tool", agent="geometryAgent", tool="run_action", step=self.calls)
        runtime.emit("script", agent="geometryAgent", code=script)
        before_len = llm.timeline_len(ctx.state)
        before_params = recipe_runs._param_names(ctx.state)
        response = pl.run_script_in_fusion(script)
        status = response.get("status", "failure")
        ctx.state = response.get("state") or ctx.state
        ctx.state_text = llm.format_state_for_prompt(ctx.state)
        error = response.get("error")
        runtime.emit("script_result", ok=status == "success",
                stdout=response.get("stdout", ""), error=error)
        runtime.emit("state", state=ctx.state, state_text=ctx.state_text)
        if response.get("render_updated"):
            runtime.emit("render")
        self.run.log(AGENT, {"tool": "action", "action": action_id,
                             "args": slots, "why": why},
                     {**response, "script": script})
        if status != "success":
            self.failures += 1
            return _failed("FAILED, and the part is unchanged: ", error), True
        self.actions += 1
        self.built()
        steps = ctx.plan["steps"]
        steps.append(f"[{action_id}] {why or action.purpose}")
        number = len(steps)
        seq = ctx.build_seq
        ctx.build_seq += 1
        ctx.recipe.append({"seq": seq, "action": action_id,
                           "args": recipe_runs._recipe_args(action_id, slots),
                           "timeline_before": before_len,
                           "params_before": before_params, "plan_step": number})
        if before_len is not None:
            ctx.rewind_points[number] = (before_len, before_params, seq)
        if action_id == "user_parameters":
            known = {p.get("name"): p for p in ctx.plan["parameters"]}
            for name, value in _pairs(slots):
                if name in known:
                    known[name]["value_mm"] = value
                else:
                    ctx.plan["parameters"].append(
                        {"name": name, "value_mm": value, "description": ""})
        tail = f"\n{llm.state_digest(ctx.state)}" + self.acceptance_line()
        return _ok(response.get("stdout"), tail, response.get("notes")), False

    def script(self, args):
        """A free-form kernel script, guarded by what it declares (MAX-45)."""
        pl, ctx = self.pl, self.ctx
        code, expect = str(args.get("code") or ""), args.get("expect")
        why = " ".join(str(args.get("why") or "").split())
        problem = guarded_script.check_declaration(expect)
        if problem:
            return f"REFUSED: {problem}", True
        code, _ = llm.normalise_script(code)
        problem = llm.check_script(code)
        if problem:
            return f"REFUSED before the CAD: {problem}", True
        runtime.emit("tool", agent="geometryAgent", tool="run_script", step=self.calls)
        runtime.emit("script", agent="geometryAgent", code=code)
        before_len = llm.timeline_len(ctx.state)
        before_params = recipe_runs._param_names(ctx.state)
        response = pl.run_script_guarded(code, expect)
        ok = response.get("status") == "success"
        ctx.state = response.get("state") or ctx.state
        ctx.state_text = llm.format_state_for_prompt(ctx.state)
        runtime.emit("script_result", ok=ok, stdout=response.get("stdout", ""),
                error=response.get("error"))
        runtime.emit("state", state=ctx.state, state_text=ctx.state_text)
        if response.get("render_updated"):
            runtime.emit("render")
        post = response.get("postconditions") or {}
        self.run.log(AGENT, {"tool": "script", "why": why, "expect": expect,
                             "shape": guarded_script.shape(code)},
                     {**response, "script": code})
        guarded_script.log(llm.LOG_DIR, run=self.run.run_dir.name, code=code,
                           expect=expect, violated=post.get("violated"),
                           outcome=("ok" if ok else "rolled_back" if post.get("violated")
                                    else "error"))
        text, bad = guarded_script.result_text(response, clip=lambda s, n=0: str(s or ""))
        text = Sized(text, lambda n, r=response: guarded_script.result_text(r)[0])
        if not ok:
            self.failures += 1
            return text, True
        self.actions += 1
        self.built()
        steps = ctx.plan["steps"]
        steps.append(f"[{guarded_script.ACTION}] {why or 'a guarded script'}")
        number = len(steps)
        seq = ctx.build_seq
        ctx.build_seq += 1
        ctx.recipe.append({"seq": seq, "action": guarded_script.ACTION,
                           "args": {"code": code, "expect": expect},
                           "timeline_before": before_len,
                           "params_before": before_params, "plan_step": number})
        if before_len is not None:
            ctx.rewind_points[number] = (before_len, before_params, seq)
        tail = ("".join(f"\n{n}" for n in response.get("notes") or ())
                + f"\n{llm.state_digest(ctx.state)}" + self.acceptance_line())
        return Sized(text + tail, lambda n, s=text.shorter: s(n) + tail), False

    def program(self, args, keep_history=True):
        """The whole design as one FreeCAD Part program (`program_recipe.py`).
        *keep_history*: the program it replaces is kept for `undo`."""
        pl, ctx = self.pl, self.ctx
        code = str(args.get("code") or "")
        why = " ".join(str(args.get("why") or "").split())
        if not code.strip():
            return "`program` needs the whole program as `code`.", True
        if design_review() and self.intent is None:
            return ("REFUSED: first say what a real one of these has with `intent`; "
                    "then build it."), True
        try:
            stated = program_recipe.params(code)
            program_recipe.library_calls(code)          # it parses
        except program_recipe.ProgramError as exc:
            return f"REFUSED: {exc}", True
        runtime.emit("tool", agent="geometryAgent", tool="run_program", step=self.calls)
        runtime.emit("script", agent="geometryAgent", code=code)
        before_len = llm.timeline_len(ctx.state)
        before_params = recipe_runs._param_names(ctx.state)
        try:
            response = program_recipe.run(code, pl.run_script_in_fusion)
        except program_recipe.ProgramError as exc:
            return f"REFUSED: {exc}", True
        ok = response.get("status") == "success"
        ctx.state = response.get("state") or ctx.state
        ctx.state_text = llm.format_state_for_prompt(ctx.state)
        error = response.get("error")
        runtime.emit("script_result", ok=ok, stdout=response.get("stdout", ""), error=error)
        runtime.emit("state", state=ctx.state, state_text=ctx.state_text)
        if response.get("render_updated"):
            runtime.emit("render")
        self.run.log(AGENT, {"tool": "program", "why": why, "params": stated},
                     {**response, "script": code})
        if not ok:
            self.failures += 1
            return _failed("FAILED, and the design is as it was: ",
                           str(error or "").replace("<fusion_script>", "<harness>")), True
        self.actions += 1
        self.built()
        st = ctx.state or {}
        parts = [c.get("name") for c in st.get("components") or []]
        joints = [j.get("name") for j in st.get("joints") or []]
        line = f"[{program_recipe.ACTION}] {why or 'the whole design'}"
        if parts:
            line += (f" (an assembly of separate parts: {', '.join(map(str, parts))}"
                     + (f"; joints: {', '.join(map(str, joints))})" if joints else ")"))
        steps = ctx.plan["steps"]
        steps.append(line)
        number = len(steps)
        seq = ctx.build_seq
        ctx.build_seq += 1
        # The program replaces the design, so it is the whole recipe: the
        # entries before it built nothing that is still there.
        replaced = next((e["args"].get("code") for e in ctx.recipe
                         if e.get("action") == program_recipe.ACTION), None)
        if keep_history and replaced:
            agent_tools.remember_program(self.sess, replaced)
        ctx.recipe[:] = [{"seq": seq, "action": program_recipe.ACTION,
                          "args": {"code": code},
                          "timeline_before": before_len,
                          "params_before": before_params, "plan_step": number}]
        ctx.plan["parameters"] = [{"name": k, "value_mm": v, "description": "P"}
                                  for k, v in stated.items()]
        if before_len is not None:
            ctx.rewind_points = {number: (before_len, before_params, seq)}
        wrote = self.write_file(code)
        tail = (f"\n{llm.state_digest(ctx.state)}"
                + (f"\n{wrote}" if wrote else "") + self.acceptance_line())
        self.printed = str(response.get("stdout") or "")
        self.notes = [str(n) for n in response.get("notes") or ()]
        return _ok(response.get("stdout"), tail, self.notes), False

    def write_file(self, code: str) -> str:
        """Make the design's file hold *code* (it just built). A sentence for
        the answer, or '' when there is no file or it already says this."""
        if self.file is None:
            return ""
        return self.file.save(code)

    def program_edit(self, args):
        """Part of the program changed: exact replacements on the program the
        recipe holds, then the whole program runs as `program` does. The agent
        sent the whole program for every change before (3.3k characters a
        call in exp5, 2026-11-28)."""
        base = None
        if self.file is not None:
            # The FILE is the program: the person or the client may have edited
            # it since the last build, and the edits are made on what it says.
            base, why_file = self.file.text()
            if base is None and not (self.ctx.recipe or []):
                return why_file, True
        if base is None:
            last = next((e for e in reversed(self.ctx.recipe or [])
                         if e.get("action") == program_recipe.ACTION), None)
            if last is None:
                return ("There is no program yet to edit: build the design with "
                        "`program` first."), True
            base = str(last["args"].get("code") or "")
        code, why_not = apply_edits(base, args.get("edits"))
        if code is None:
            return (f"REFUSED, and nothing ran: {why_not}. The program is the one "
                    f"`program` last built; `program` with the whole code also "
                    f"works."), True
        text, bad = self.program({"code": code, "why": args.get("why")})
        n = len(args.get("edits") or [])
        return (f"Edited {n} place(s). " + text), bad

    def dispatch(self, call):
        handler = {"state": self.state, "part": self.part, "check": self.check, "accept": self.accept,
                   "measure": self.measure, "simulate": self.simulate,
                   "study": self.study,
                   "look": self.look,
                   "script": self.script, "program": self.program,
                   PROGRAM_EDIT: self.program_edit,
                   "intent": self.intent_, "critique": self.critique,
                   "rewind": self.rewind, "ask_user": self.ask_user,
                   "done": self.done}.get(call.name)
        try:
            if handler is not None:
                return handler(call.input)
            if call.name in agent_tools.HANDLERS:
                return agent_tools.HANDLERS[call.name](self, call.input)
            if fusion_actions.get(call.name) is not None:
                return self.action(call.name, call.input)
        except (llm.PipelineCancelled, llm.PipelineError):
            raise
        except Exception as exc:    # noqa: BLE001 — a tool's bug is the model's result
            return f"{call.name} failed: {type(exc).__name__}: {exc}", True
        return f"There is no tool `{call.name}`.", True


#: A simulate answer is clipped from the FRONT by the result limit (the end of
#: a tool result is what usually matters), so its own text puts the summary and
#: the assumptions first and holds the whole under it.
SIMULATE_CHARS = 1700
#: A print check speaks of every made body of a design with places, so it has more.
PRINT_CHARS = 3600


def simulate_text(answer, limit: int | None = None) -> str:
    """A machine-test answer for the model: the summary, the assumptions, then
    every number. With no *limit* (the handler's answer) it is WHOLE; a caller
    with a limit (`fit`: SIMULATE_CHARS, PRINT_CHARS) gets the summary
    and assumptions whole and the numbers cut to fit, so nothing is clipped off
    the top."""
    if not isinstance(answer, dict):
        text = json.dumps(answer, default=str)
        return text if limit is None else text[:limit]
    if limit is None:
        limit = float("inf")
    head = [str(answer.get("summary") or "")]
    keep = ["summary", "assumptions"]
    if "measured" in answer and answer.get("warnings"):
        # a finite-element answer: what it cannot be trusted for goes in the head,
        # where the front-clipping cannot take it
        head.append("Warnings: " + "; ".join(answer["warnings"]))
        keep.append("warnings")
    if answer.get("assumptions"):
        head.append("Assumptions: " + "; ".join(answer["assumptions"]))
    probes = answer.get("probes") if isinstance(answer.get("probes"), list) else None
    if probes:
        keep.append("probes")   # read back below the cut numbers, in full
    detail = {k: v for k, v in answer.items() if k not in keep}
    body = json.dumps(detail, default=str, separators=(",", ":"))
    text = "\n".join(h for h in head if h)
    room = limit - len(text) - 20
    if room < 200:
        text = text[:limit - 220].rstrip() + "..."
        room = 180
    if len(body) > room:
        body = body[:room] + "...(numbers cut)"
    out = f"{text}\nNumbers: {body}"
    if probes:
        out += "\n" + _probe_lines(probes)
    return out


def _probe_lines(probes) -> str:
    """The readings a stress query was asked for (`probes`), one line each, so the
    cut that bounds the numbers never takes them: a model that asks for the stress
    at a point has no other way to read it."""
    lines = ["Probes (nearest node; von Mises and tensor in MPa, displacement in mm):"]
    for n, p in enumerate(probes):
        if not isinstance(p, dict):
            lines.append(f"  {n}: {p}")
            continue
        tensor = " ".join(f"{k[2:4]}={p[k]}" for k in ("s_xx_mpa", "s_yy_mpa", "s_zz_mpa",
                                                      "s_xy_mpa", "s_yz_mpa", "s_zx_mpa") if k in p)
        far = "" if p.get("near", True) else f" (nearest node {p.get('node_distance_mm')} mm away)"
        lines.append(f"  {p.get('label') or n} at {p.get('point_mm')}: von Mises "
                     f"{p.get('von_mises_mpa')}, {tensor}, displacement "
                     f"{p.get('displacement_mm')}{far}")
    return "\n".join(lines)


def _now(fn):
    """The default `spawn`: run *fn* here and now."""
    value = fn()
    return lambda: list(value) if isinstance(value, list) else value


def design_hash(state) -> str:
    """The key a measurement is kept by: the design's state."""
    return hashlib.sha256(json.dumps(state, sort_keys=True,
                                     default=str).encode()).hexdigest()


def unit_key(design: str, unit) -> tuple:
    """What an acceptance item's measurement is kept against: the design, the
    item, and for a print item the printer settings it was read with."""
    key = (design, json.dumps(unit, sort_keys=True, default=str))
    if unit is not None and unit.get("kind") in acceptance.PRINT_KINDS:
        key += (print_settings.signature(),)
    return key


def _measure(query: str, **args):
    """`llm.measure` for the acceptance list."""
    return llm.measure(query, **args)


def begin_turn(pl, user_input: str, sess, reference_image=None):
    """The context for a turn, before the run opens: `(ctx, new_design)`.

    Shared with the MCP server (`athena_mcp.py`), which opens the same run
    around tool calls that arrive from a client instead of from this loop.
    """
    before = (sess.sync, sess.plan)
    runtime.sync_session(sess)
    if (sess.sync, sess.plan) != before:
        runtime._save_between_runs(sess)
    recipe_runs._heal_recipe_labels(sess)

    new_design = not sess.recipe
    if new_design:
        kind = sess.image_kind
        sess.start_new_design(user_input)
        ctx = runtime.PipelineContext(brief=user_input, reference_image=reference_image,
                                 image_kind=kind, notes=sess.pending_notes())
    else:
        ctx = runtime._context_from_session(sess, sess.brief or user_input,
                                       reference_image)
    ctx.entry, ctx.instruction = "geometry", "" if new_design else user_input
    return ctx, new_design


def start_stage(pl, ctx) -> None:
    ctx.stage = runtime.STAGES[4]
    runtime.emit("stage", label="Working on the part", agent="geometryAgent")


def conclude(pl, state, ctx) -> None:
    """What a turn records once its tools are done: how it ended, the outcome."""
    _end_word(state, ctx)
    ctx.stage = runtime.STAGES[7]
    ctx.attempts.append(runtime.BuildOutcome(
        phase="geometry", ended="done" if state.finished else "cap",
        summary=state.summary, steps_used=state.calls,
        scripts_run=state.actions + state.failures,
        failures=state.failures, actions_run=state.actions))
    ctx.build_outcome = ctx.attempts[-1]
    ctx.refresh_state()


def _end_word(state, ctx) -> None:
    """Decide how the run ends, from the acceptance results.

    `done` accepted: the settled results (an item given up reads as given up).
    No `done` after building: the results as they stand, and the summary says
    so, with every item's number, instead of "completed".
    """
    built = bool(state.actions)
    if state.finished:
        results = state.settled
    elif built:
        try:
            ctx.refresh_state()
            results = state.results(deep=True)
        except (llm.PipelineCancelled, llm.PipelineError):
            raise
        except Exception:    # noqa: BLE001 — an epitaph never costs the run
            results = []
        block = acceptance.report(state.items, results)
        if block:
            state.summary += "\n\n" + block
    else:
        results = []
    ctx.acceptance_tally = acceptance.tally(results) if results else {}
    word = acceptance.ended_word(results, finished=state.finished, built=built)
    ctx.ended_word = "" if word == "completed" else word

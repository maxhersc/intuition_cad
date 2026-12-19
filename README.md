# Intuition CAD

Describe a part in plain English and get real CAD back: parametric solids in
Intuition CAD's own kernel, not a mesh.

Intuition CAD is a local MCP server. Your own MCP client (Claude Code, Claude
Desktop, any other) drives it on your own Claude login, with **no API key**:
the client's model writes the design as a program, builds it in the kernel,
reads back what it made (sizes, volumes, pictures, measurements,
simulations), and keeps going until the numbers you asked for are met. The
server calls no model itself.

(The Mac app and the terminal UI were removed on 2026-12-08; `MCP_ONLY.md`
says what went and what stayed.)

---

## How it works

```
you, in Claude Code (your project folder)
     │
     ▼
the client's model              plans, writes parts/<name>.py with its own file tools
     │
     ▼
athena_mcp.py (stdio)           Intuition CAD's tools, each in a metered run, no model call
     ├── build / program / program_edit   one FreeCAD Part program that IS the design
     ├── catalog                  gears, hinges, threads, shells, patterns... as ops.<id>() in the program
     ├── state / render           what was built, and pictures of it
     ├── measure / simulate       distances, walls, fits; mass, balance, joint loads, sweeps, beams, stress
     ├── accept / check / done    the numbers the design must meet, measured by the harness
     ├── part / search / fetch / facts / photo   real dimensions, each with a checked source
     ├── project / interfaces / integrate / bom / electrical   the project around the part
     └── recipe / undo / rewind   the program back, the previous one, a change with no model call
```

What holds it together:

- **A design is a program.** One FreeCAD `Part` program, with its numbers in a
  top-level `P = {...}`. Changing a number edits `P` and rebuilds, with no
  model call.
- **A build happens or it doesn't.** Each program runs inside a kernel
  transaction, so one that raises changes nothing.
- **The harness measures, the model decides.** The agent states what the
  design must meet (a gap, a wall, a reach, a mass, a load); `check` and `done`
  measure each item against the real solid. An item that could not be
  measured says NOT MEASURED and why, and is never counted as passed.
- **It checks that a design holds together**: every body is held in its part,
  and the assembly can be taken apart.
- **No number from memory.** A dimension comes from you, from the parts library
  (every value cites a source), or from a fetched page whose quote contains it.

---

## Quick start

1. **Python 3.14** and the dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. **The CAD kernel.** Unpack FreeCAD 1.1's `FreeCAD.app` under
   `~/Library/Application Support/Athena/kernel`, or set `AI_CAD_KERNEL` to its
   `freecadcmd` (on Linux, `tools/cloud_setup.sh`; `docs/LINUX.md`). Intuition
   CAD starts and stops it itself; nothing is opened.
3. **Check it and register it:**
   ```bash
   python3 athena_mcp.py doctor      # Python, packages, the CAD kernel, gmsh/ccx, the project folder
   python3 athena_mcp.py install     # register it with every MCP client found here, and say which
   python3 athena_mcp.py try         # build a sample part through the real server: time, files
                                        # --tools all lists every tool, not only the core set
   # by hand, for Claude Code alone:
   claude mcp add -s user athena -- python3 "$PWD/athena_mcp.py" serve   # from this checkout
   ```

An installed copy sends anonymous usage counts (which tools, how often, whether they
failed), never designs, prompts or file names; `uvx intuition-cad telemetry off` stops
it, and [PRIVACY.md](PRIVACY.md) says exactly what is in them. A checkout sends none.

No API key is needed. From the packaged release the same commands are
`uvx intuition-cad install`, `uvx intuition-cad try` (from PyPI,
`PACKAGING.md`), and `install` downloads the kernel first when there is none.

**Which clients.** `install` with no `--client` (or `--client auto`) looks for each
client below, registers with every one it finds, and ends with the list. Or name one:

| `--client` | What it writes | `--scope project` |
|---|---|---|
| `claude-code` | `claude mcp add -s user` | `claude mcp add -s project` (the project's `.mcp.json`) |
| `cursor` | `~/.cursor/mcp.json`, `mcpServers` | `<project>/.cursor/mcp.json` |
| `vscode` | `~/.copilot/mcp-config.json` (`$COPILOT_HOME`), `mcpServers` with `"type": "stdio"`: the Copilot file VS Code's docs now name; never the deprecated `.vscode/mcp.json` | `<project>/.mcp.json` |
| `windsurf` | `~/.codeium/windsurf/mcp_config.json`, `mcpServers` | none |
| `codex` | `~/.codex/config.toml` (`$CODEX_HOME`), `[mcp_servers.athena]` | none |

Claude Desktop is not supported: Intuition CAD is for coding harnesses, which write
the project's design files with their own tools (`--client claude-desktop` says so and
writes nothing; `uninstall` still removes an entry an earlier version wrote).
| `print` | prints the entry for any other client | |

Every file is MERGED: it is parsed first (one that does not parse is refused and left
exactly as it is), only this server's entry is added or replaced, every other server
and setting is kept, and the old file stays beside it as `.bak`; Codex's TOML is edited
as text so its comments survive. `uninstall` takes the entry out of the same places.
Where each file and schema was read, and which were not re-read, is in `mcp_clients.py`.

**`try`** starts the real server over stdio in a fresh project folder (default: one
under the support folder; `--project DIR` names it), writes the bundled sample
`parts/bracket.py` (a 60 x 30 x 40 mm angle bracket with two M5 holes), and calls
`build`, `accept` (two through-holes, 60 mm long, walls of at least 3 mm), `check`,
`render` and `export` (the STEP, `build/export/parts-bracket.step`). It prints each step
with its time, and where the design, the picture and the STEP are. About 15 s on a
warm kernel here (Linux, 4 cores); it downloads the kernel first when there is none
(`--no-kernel` says how instead).

---

## Using it from Claude Code, or any MCP client

Open Claude Code in the folder of your project: **the folder the server is started in
is the project** (its `ATHENA.md`, `parts/`, `assemblies/`, `interfaces.json`,
`electrical.json`, `project.toml` and `build/`). Cursor, VS Code, Windsurf and Codex are
registered the same way; for another coding harness, paste the `--client print` config
into it. `doctor` also
says whether `gmsh` and `ccx` are present (only `simulate stress` needs them; without
them it answers NOT MEASURED and nothing else changes) and whether the folder has `parts/`.

The server is the agent's own toolset with the model taken out: the client's
model is the intelligence, so it runs on your Claude login with **no API key**,
and no tool calls a model. Nothing is a workflow: the tools are primitives, each
description says what it reads, writes and measures, and the client (its planning,
its subagents, its own file tools and git) decides the order.

- Each tool's rules are in its own description, because Claude Code cuts a
  server's instructions at about 2,000 characters.
- **A design is a file** in your project: `parts/base.py` (a Python program,
  `P = {...}` for the numbers you may change, then FreeCAD `Part` code). The
  client writes and edits it with its own file tools and calls `build`;
  `project` says which files are fresh or stale and what the last `check`
  failed; `init` lays the folder out. Renders and long answers land in the
  project's `build/` (gitignored). Every design-level tool takes an optional
  `design` (a path, or a name that means `parts/<name>.py`); `session` still
  works as a name for a scratch design with no file.
- **An assembly is a file too**: `assemblies/arm.py` places other designs with
  `use("parts/shoulder.py", at=(0, 0, 40), name="Shoulder")` and joins them with
  `joint(...)`. `build` builds (or finds, by content hash) each part it places and
  says which it rebuilt; edit a part's file and `project` shows every assembly
  above it stale, and a `build` of the assembly rebuilds only that part.
  `simulate`, `measure`, `check` and `render` take the assembly as a `design`.
- **Interfaces between parts** are a file too, `interfaces.json`: who owns each
  (a gap to keep, a shaft in its bore), who builds to it, and a spec of numbers;
  `interfaces` declares and changes them (the owner's change applies, anyone
  else's is held for the owner; edits from several agents never overwrite each
  other), `envelope` gives a part the box it may occupy, and `integrate` measures
  a built assembly against all of it: every pair of parts, each envelope, each
  interface. What it cannot measure it says so, it never guesses a pass.
- **The whole project checked, and a bill of materials.** `project.toml` may hold
  requirements (`[[requirement]]` tables: an id, a sentence, the `design` it is
  measured on and the fields of an `accept` item, e.g. `kind = "mass"`,
  `max_g = 400`). `check` with `scope` = `project`, `assembly:assemblies/arm.py` or a
  design path builds what is stale first (and says so), measures the requirements
  and each design's own `accept` items, writes one table to `build/check.md` and
  answers with the counts and every item that is not a pass, with its number. It
  never refuses; a measurement that could not be made is NOT MEASURED, never a
  pass. `bom` lists a built assembly's bodies, identical ones grouped, with
  material, mass and the source of each number (a library part names its library
  entry; a body with no material has its mass MISSING and the total reads
  INCOMPLETE), in `build/bom.md` and `build/bom.csv`.
- **A real stress check.** `simulate` with `stress` solves one body by finite elements
  (`gmsh` and `ccx`, run as separate programs on a copy, so the design is untouched):
  fixed faces and face loads by selector, the modulus, Poisson's ratio and yield stress
  each with a source. It answers the peak von Mises stress and where, the displacement,
  the safety factor and whether the reaction equals the load, and says that a peak at a
  support's edge is the mesh, not a prediction (judge the stress away from it). A force at
  a point, a missing number or a missing solver reads NOT MEASURED with the reason; a number
  that is your own estimate is solved and named in the answer.
- **The electrical record** is a file too, `electrical.json` (a record to check: no
  schematic, no PCB, no circuit simulation). Components (kind, library part, ratings,
  pins, the body each is seated on), nets, power rails (voltage, supply, loads) and a
  harness (wires, connector mates); every number carries a source (`datasheet`, `brief`,
  `measured`, `calculated`, `guess`), and the parts library holds no electrical rating, so
  they are yours. `electrical` edits it (safe with several agents writing), `electrical_show`
  reads it; `power` sums each rail's loads against its supply (peak and average, margin,
  watts, a battery's run time) and says INCOMPLETE, never a pass, for a missing current or
  rating, and uses a guessed or unsourced number, naming it as your own estimate; `harness` gives each wire's straight-line length (a lower
  bound on the real wire), flags a stated route that is impossibly short, compares gauge to
  current only if you gave an ampacity, and lists connector mates; `integrate` checks each
  component sits on its body, and `bom` lists the electrical components beside the bodies.
- The server answers calls **concurrently**: calls on different designs run at
  once, each in a CAD kernel process of its own (`AI_CAD_KERNEL_POOL`, default
  5); calls on one design run in order. Tools
  that only read say so (`readOnlyHint`), so Claude Code runs its own parallel
  reads together; long calls send progress, and a cancelled call stops being
  waited for (the kernel finishes what it was given).
- `done` over MCP only reports: it lists what fails or could not be measured,
  ends the run and records it as not done, and leaves the decision to the client.
- `serve --workspace DIR` gives a server its own kernel settings, logs and
  renders, for running many at once; `swarm --root DIR --count N` writes one
  config per worker. See `SWARM.md`.
- **The core set by default.** A server lists 15 tools: `project`, `build`, `import`,
  `state`, `render`, `measure`, `simulate`, `accept`,
  `check`, `done`, `part`, `catalog`, `bom`, `review` and `export`. `serve --tools all` (or
  `AI_CAD_TOOLS=all`, or `install --tools all`) also lists the contract between parts
  (`contract`, `interfaces`, `envelope`, `integrate`), the electrical record
  (`electrical`, `electrical_show`, `power`, `harness`), `study`, `rewind`, `undo`,
  `recipe`, `search`, `fetch`, `facts`, `photo`, `component`, and `program`,
  `program_edit` and `init` (a coding harness writes `parts/<name>.py` itself and calls `build`); the core instructions
  and `project` say so in one line. Why each is where it is: `TOOL_SURFACE.md`.
- `serve --dev` adds the research tools: the held briefs, the benchmark's own
  scorer, the run ledger, run logs and the test suite. It lists every tool, as
  `--run-dir` (a benchmark runner) and `swarm`'s configs do.
- Git, notes and documents are the client's own tools; the server offers none of them.
- `rewind`, `undo` and `recipe` are kept for clients that work through the server rather than
  the files; for a design that is a file they are the same as editing `P`, `git checkout` and
  reading the file, and their descriptions say so.

The whole-project design is `ENGINEERING_MCP.md`. Built: designs as files, assemblies,
interfaces and `integrate`, the project-level `check` and `bom`, `simulate stress`, the
electrical record, the concurrent server and a kernel per design. Not yet run: a live
Claude Code session with subagents on a whole project.

---

## Examples

Five projects in [`examples/`](examples/), each a folder to copy and open in
Claude Code: designs in `parts/` and `assemblies/`, requirements in
`project.toml`, printer preferences in `ATHENA.md`, and a README saying what to
ask. Every requirement passes on the kernel (`tests/test_kernel_examples.py`
builds each one through the real server).

| | |
|---|---|
| ![](examples/wall-bracket/picture.png) [Wall shelf bracket](examples/wall-bracket/): a 100 N load checked by FEM, two brackets under a plank | ![](examples/gearbox/picture.png) [Two-stage gearbox](examples/gearbox/): 9:1, swept a full input turn with no collision |
| ![](examples/hinged-box/picture.png) [Hinged box](examples/hinged-box/): lid swept to 110 degrees, held, taken apart, print-checked | ![](examples/desk-robot-arm/picture.png) [Desk robot arm](examples/desk-robot-arm/): three SG90 servos, joint torque, balance, reach |
| ![](examples/pi-zero-case/picture.png) [Raspberry Pi Zero 2 W case](examples/pi-zero-case/): a snap-fit lid, sliced layer by layer | |

---

## Designs and projects

- **A project is a folder.** `ATHENA.md` in it holds your standing preferences
  (printer, nozzle, material, walls, "no supports") in your own words; `project`
  and `review` show it to the client. `ATHENA-answers.md` remembers your answers
  to standing questions.
- **A design is a file**, `parts/<name>.py` (above). The `.athena` files the
  app saved are still read by `design_store.py`, but nothing over MCP opens one
  (`MCP_ONLY.md`, For the owner).
- **Git is the client's**: commit `parts/` and `assemblies/` with your own git.
- **Components** are parts a project reuses (a board, a device): published to
  `<project>/components/` with their exact solid, and placed by their mounting
  faces.
- **Export**: the `export` tool writes the design as STEP, STL or 3MF under
  `build/export/` (since 0.3.1); a benchmark run folder also gets `part.step`
  (`serve --run-dir`).
- **No browser viewer** (removed 2026-12-16): the agent sees the design
  through `render`'s pictures, shown in the conversation, and a person opens
  the exported STEP, STL or 3MF in their own CAD or slicer.
- **Bring your own CAD.** Copy a STEP from Onshape, SolidWorks, Fusion or any
  other CAD into the project (e.g. `imports/motor.step`) and call
  `import {file}`: it writes `parts/motor.py` (one `import_step(...)` line) and
  builds it, so `check`, `measure`, `simulate` (stress, print, mass), `render`,
  `bom` and, in an assembly, `integrate` act on it with no program of yours.
  The answer gives the units the file states (every length is converted to mm),
  each body named after its part in the source CAD with its size and volume,
  and what is NOT a body and so NOT MEASURED (an invalid solid, a shell that is
  not closed, loose faces). To design AROUND a bought part, call
  `import_step("imports/motor.step", kind="bought", at=..., rotate=...)` in
  your own design: it returns the body names. The harness reads the file, never
  the program; the read is kept by the file's hash under `build/imports/`, and
  changing the file makes every design that imports it STALE. STL, 3MF and OBJ
  meshes come in as FACETED bodies (closed meshes of up to 20,000 triangles),
  labelled MESH everywhere: no exact cylinder, fillet or hole can be read on
  them. Not yet tried on a real Fusion, Onshape or SolidWorks export.

---

## Real dimensions

- **The parts library** (`parts/`) holds real screws, nuts, washers, bearings,
  boards and more. Every value cites a source (publisher, URL, date), and an
  entry is `verified` only with two sources of different kinds from two
  publishers. `python3 parts_library.py <query>` looks one up.
- **Research** is three tools: `search`, `fetch` a page, and `facts`, which
  marks a fact VERIFIED only when its quote is really in a page fetched in that
  run and its number is really in the quote (units converted, so "8.5 cm"
  supports 85 mm). Anything else is kept, marked as unverified. Private
  addresses are refused on the URL and every redirect.
- **`photo`** makes a fetched product picture the design's reference photo. A
  photograph has no scale, so no dimension is taken from one.
- Over MCP, the client's own web search is usually better than the built-in
  `search` (some search engines challenge automated clients); `fetch` and
  `facts` still do the checking.

---

## Checking a design

- **`measure`** reads and never writes: `distance`, `clearance`,
  `interference`, `wall_thickness` (a sample, which reads thicker than the
  truth when it misses, never thinner), `section` and `fit`.
- **`simulate`**: `mass` and `balance` (from the kernel's densities or your
  own, each with a tagged source), `statics` (the load each joint holds at a
  pose), `sweep` (joints driven through their limits, the first collision of
  each pair found to 0.05 degrees), `reach`, and `beam` / `buckle` (closed-form
  deflection, stress and buckling, with every assumption stated).
- **`held`** slides each body against the rest of its part and asks whether
  the assembly can be taken apart with the fasteners out.
- Strength values (E, yield) and ratings are always the caller's, with a
  source. No strength table exists in the repo, and none is invented.

---

## Configuration

Nothing has to be configured. To change a setting, put it in `.env` (see
`.env.example`, which says what reads each one today). The server calls no
model, so the **Models** settings below only name the configuration a run's
ledger row records (`providers.py`); `NVIDIA_*` settings likewise.

**Models** (recorded in the ledger; no call is made)

| Env var | Default | Description |
|---|---|---|
| `AI_CAD_EFFORT` | `low` | `low` / `medium` / `high`: names Haiku / Sonnet / Opus 5.5 from `providers.ANTHROPIC_MODELS` in the ledger row. |
| `AI_CAD_MODEL` | — | Names the model outright, over `AI_CAD_EFFORT`. |
| `AI_CAD_PROVIDER` | `anthropic` | The host recorded. `nvidia` names NVIDIA's endpoint and the `NVIDIA_*` settings. |
| `AI_CAD_VISION_MODEL` | `claude-sonnet-5-5` | The vision role of the removed model loop, recorded. |
| `AI_CAD_RESEARCH_MODEL` | `claude-haiku-5-5` | The research-extraction role of the removed research pass, recorded. |
| `AI_CAD_MODEL_RETRIES` | `2` | The removed model client's retries, recorded with the configuration. |
| `AI_CAD_GATEWAY_RETRY_WAITS` | `30,90` | The removed client's waits before retrying a transient refusal (429/5xx, no connection), recorded. |
| `AI_CAD_MODEL_TIMEOUT` | `300` (NVIDIA), `600` (Anthropic) | The removed client's per-attempt timeout, recorded. |

**The agent**

| Env var | Default | Description |
|---|---|---|
| `AI_CAD_AGENT` | `one` | A ledger label only: `tree` labels a row `T` (the tree went with the model loop, `MCP_ONLY.md`); `pipeline` names the removed ten-agent pipeline (`PIPELINE_REMOVAL.md`). Nothing in the server reads it to choose a runtime. |
| `AI_CAD_AUTHORING` | `program` | `program`: one Part program is the design. `actions`: the typed catalog tools and a guarded `script` instead. |
| `AI_CAD_HELD` | on (off in a research arm) | `0` stops `check` and `done` asking whether the design holds together and comes apart. |
| `AI_CAD_FACTS` | on (off in a research arm) | `0` stops `check` saying what it measured unasked: bodies sharing volume as built and each made body's thinnest wall, with where. |
| `AI_CAD_DESIGN_REVIEW` | — | `1` adds the `intent` and `critique` tools: the agent states what a real version of the object has and critiques the latest build (a research arm's `done` waits for the critique; over MCP `done` only reports). Off by default. |
| `AI_CAD_DELEGATE` | — | `1` labels a ledger row `B2` (the `delegate` tool went with the model loop, `MCP_ONLY.md`). |
| `AI_CAD_KERNEL_POOL` | `3` (`5` for the MCP server) | Kernel processes the pool holds: the MCP server gives each design one, and designs past the cap share a kernel. |
| `AI_CAD_READ_KERNELS` | `2` | Copies of a design the MCP server reads from beside its own kernel (0 = none); `AI_CAD_SPEEDUPS=0` turns all of `SPEED.md` off. |
| `AI_CAD_BUILD_RENDER` | unset | `1` draws the four views after every build again (into the run log); a build draws none since 2026-12-18 (`SPEED_BUILDS.md`). |
| `AI_CAD_PRECOMPUTE_DELAY_S` | `2` | Seconds a design waits after a write before measuring ahead what `check` and `render` will ask; a call sooner cancels it. |
| `AI_CAD_REQUEST_LOG` | unset | Opt-in timing: a file with one JSON line per tool call (waiting apart from work) and per kernel request. Names, times and sizes only. `python3 tools/profile_tools.py --summary <file or folder>` says where the wall clock went. |
| `AI_CAD_UPDATE_CHECK` | on (installed copy only) | `0` stops the installed server asking GitHub, at most once a day, whether a newer release exists (`updates.py`). |
| `AI_CAD_RELEASES_API` | GitHub's `releases/latest` | Another URL to ask for the latest release (the tests use a local file). |
| `AI_CAD_TELEMETRY` | on (installed copy only) | `0` stops the anonymous usage counts (`telemetry.py`, [PRIVACY.md](PRIVACY.md)); so does `DO_NOT_TRACK=1`, or `uvx intuition-cad telemetry off`. |
| `AI_CAD_TELEMETRY_URL` | PostHog, US | Another URL to send the counts to (the tests). |
| `AI_CAD_TELEMETRY_KEY` | the project's public key | Another project's key (the tests). |
| `AI_CAD_TOOLS` | `core` | `all` lists every tool, not only the 16 of the core set (`TOOL_SURFACE.md`); `serve --tools` wins over it, and `--dev`, `--run-dir` and a research arm list `all` whatever it says. |
| `AI_CAD_REVIEWER` | — | The MCP server's `review`, which prepares a packet for a reader that did not build the design (`DESIGN_REVIEW.md`), is listed unless this is `0`. |

**Runs and edits**

| Env var | Default | Description |
|---|---|---|
| `AI_CAD_MAX_RUN_SECONDS` | `5400` | Wall-clock budget for one run (90 min). Recorded with the run; over MCP no model call is made, so nothing stops on it (`MCP_ONLY.md`). `0` removes it. |
| `AI_CAD_MAX_RUN_TOKENS` | off | Token ceiling for one run; recorded, and never reached over MCP. |
| `AI_CAD_MAX_RUN_CALLS` | off | Model-call ceiling for one run; recorded, and never reached over MCP. |
| `AI_CAD_FAST_EDIT` | `1` | The parametric fast path ("make it 20 mm taller" as one number changed). Its caller went with the app, so the server does not reach it (`MCP_ONLY.md`). |
| `AI_CAD_FRESH_DOCUMENT` | `1` | Start a new design in a new, empty kernel document when the open one is not empty. Nothing is deleted. |
| `AI_CAD_RESEARCH` | `auto` | `off` / `auto` / `always`, read by `research.should_research`, the trigger of the research pass that went with the app; nothing in the server calls it (`search`, `fetch` and `facts` run when called). |
| `AI_CAD_SEARCH_URL` | DuckDuckGo lite, then its HTML endpoint, then Bing | The search endpoint, `{q}` the url-encoded query. Set it and only that one is tried. |
| `AI_CAD_RESEARCH_TIMEOUT` | `12` | Seconds allowed for one page fetch. |
| `AI_CAD_RESEARCH_IMAGES` | `1` | Read into `research.IMAGES`, which nothing reads since the research pass went; `photo` does not consult it. |
| `AI_CAD_LESSONS` | `1` | `lessons.py`, which counts failures that recurred across earlier runs' logs (the `--dev` `lessons` tool). `0` turns it off. |

**Files, logs and the kernel**

| Env var | Default | Description |
|---|---|---|
| `AI_CAD_KERNEL` | *(searched for)* | The kernel: a FreeCAD 1.1 `freecadcmd` or `FreeCAD.app`. Unset, it is looked for under `~/Library/Application Support/Athena/kernel`, then `/Applications`. |
| `AI_CAD_KERNEL_HOME` | Intuition CAD's support folder | Where the kernel keeps its FreeCAD settings; each server of a swarm gets its own. Read at import time. |
| `AI_CAD_BACKEND` | — | Nothing it says changes the CAD: the server sets it to `kernel` itself. Fusion was removed on 2026-11-11 (`CAD_BACKEND.md` §11). |
| `AI_CAD_LOG_DIR` | `self_correction_logs/` | Where per-run logs go. Read at import time. |
| `AI_CAD_RUNTIME_DIR` | the checkout; `~/Library/Application Support/Athena/run` in an app bundle | Where renders, the part's mesh and run logs are written. Read at import time. |
| `AI_CAD_LEDGER` | `1` | One row per run in `self_correction_logs/runs.jsonl`. |
| `AI_CAD_EDIT_STREAM` | `1` | One row per edit event in `self_correction_logs/edits.jsonl`. Local only; `python edit_stream.py` summarises it, `--delete` removes it. |
| `AI_CAD_CONDITION` | `B` | The benchmark condition a run is recorded as (`FRONTIER.md` §4.3); `benchmark_launch.py` sets `B-mcp`. |
| `AI_CAD_GIT` | (bundled, else system) | The git `git_repo.py` runs: this path, else `vendor/git/bin/git`, else the system's. Only the one agent's `git` tool reads it, and the server leaves that tool out. |
| `AI_CAD_FUSION_MCP_URL` | `http://127.0.0.1:27182/mcp` | Autodesk's local Fusion MCP, for the baseline runner `baseline_run.py` (condition A) only. |

Other limits, in the code:

| Setting | Default | Description |
|---|---|---|
| `RESULT_CHARS` | 1800 | The limit a caller WITH one clips a tool's answer to (`one_agent.fit`; only the tests' scripted loop now). Over MCP a handler answers whole, and an answer over 20,000 characters goes to `build/` (`FULL_ANSWERS.md`) |
| `RENDER_MAX_VIEWS` | 4 | Views one `render` call may draw (`athena_mcp.py`) |
| `MCP_LIMIT` | 1900 | Characters of server instructions kept for Claude Code; the rest is in the tool descriptions (`athena_mcp.py`) |
| `RESPONSE_TIMEOUT_SECONDS` | 90 | Longest wait for the kernel to answer one request (`llm.py`) |

---

## Logs and the ledger

Every run writes a folder in `self_correction_logs/` (`request.txt`,
`summary.txt` saying how it ended and what it cost, and each step's tool call,
response and render), and one row in `self_correction_logs/runs.jsonl`: how it
ended, its acceptance items passed and given up, seconds, tokens, and the model
and switches it ran with.

```bash
python ledger.py            # the rows grouped by configuration
python ledger.py --rows     # one line per run
```

It reports and does not conclude: a configuration with fewer than two runs is
marked `*` and never ranked, and the spread is shown beside the median.

---

## Troubleshooting

- **"Intuition CAD's CAD kernel was not found"**: unpack FreeCAD 1.1's
  `FreeCAD.app` under `~/Library/Application Support/Athena/kernel`, or set
  `AI_CAD_KERNEL` to its `freecadcmd`.
- **"Timed out ... waiting for the CAD kernel"**: usually a boolean over
  hundreds of faces; build it in smaller pieces. A Mac that sleeps freezes the
  kernel, so keep the lid open during long runs.
- **The part doesn't look right**: each step's render and the CAD's response
  are in `self_correction_logs/<run>/`.
- **Fusion**: it was removed as a CAD on 2026-11-11. Export a STEP file and
  open that. A leftover **Athena Action Runner** add-in in Fusion does nothing
  and can be removed from Fusion's Add-Ins panel.

---

## Brand

**Intuition CAD** is the product name.

**The mark** is an isometric solid with its top face resolved and the rest still
an open outline. It ships as `docs/brand/mark.svg` (white on ink, rounded
square). Its other uses, the app's favicon and the terminal UI's accent, went with
them on 2026-12-08.
Anything new carrying the mark should be checked at **16 px** before adoption: a
mark that reads well large can become an unrelated glyph at small size.

**Colour.** Warm paper ground, ink blue accent. The ink is `#1d3b5c`. Text colours
`--faint`, `--red` and `--green` carry 10–13 px text, so they must clear WCAG AA
4.5:1 against **every** surface, not just the background. The surface that decides
it is `--surface-2` (`#e7e3d9`).

**Type.** Prose in the system sans stack. The wordmark, and every measured value
(model name, dimensions, status metadata), in a monospace stack, because this is a
measuring instrument and its numbers should read like one.

**Names that stay.** The product was `ai_CAD`, then `Nurbs`, then `Athena`, and
is now `Intuition CAD`. Anything that would break an install or lose a person's
data kept its older name: the `AI_CAD_*` environment variables, the `Athena`
folders in `~/Library/Application Support` and `~/Documents`, the `.athena`
design-file extension, `ATHENA.md` in a project folder, and the bundle
identifier `com.athena.app`. `CLAUDE.md` lists them all.

---

## Development

- **`CLAUDE.md`** has the module layout and the rules, next to the code they
  describe; `docs/notes/` holds the history behind them.
- **Entry point**: `python3 athena_mcp.py` (`serve`, `install`, `uninstall`, `doctor`, `try`).
  `python pipeline.py` only says so.
- **Tests**: `python tests/run_tests.py` (or `run_tests.py <filter>`). Plain
  scripts, no pytest; each case is a failure that actually happened. Where a
  test needs a model's tool calls it scripts them; the kernel tests drive a real kernel and
  skip when none is installed. `test_contracts` checks that the prompts, the
  code and the docs agree, so a stale number in this README fails it: update
  the document, not the test.
- **Before you finish**: `python -m ruff check . --select F,E9`.
- When you add a check, break the thing on purpose and confirm the check
  fails. `python tests/vacuity_sweep.py --all` does that for every check in
  turn, slowly.

---

## Where to find it

- **The release**: the package
  [`intuition-cad` on PyPI](https://pypi.org/project/intuition-cad/), installed
  with `uvx intuition-cad install`; each version's wheel is also attached to
  this repository's [GitHub release](https://github.com/maxhersc/intuition-cad/releases).
- **Directories**: not listed anywhere yet. The files for each (the MCP
  Registry's `server.json`, a Smithery draft, a connectors-directory
  description and a pitch for the awesome lists) are in [`listing/`](listing/),
  and [`listing/CHECKLIST.md`](listing/CHECKLIST.md) says where each goes and
  what is blocked: the official MCP Registry needs a PyPI package or an MCPB
  bundle, and most lists want a public source repository.

---

## Licence

Intuition CAD is source-available under the
[PolyForm Shield License 1.0.0](LICENSE.md) (since 2026-12-16): anyone may use,
study, change and share it, at home or at work, but not to provide a product
that competes with it. It is not an OSI open-source licence.

FreeCAD (LGPL-2.1-or-later), gmsh and CalculiX (GPL) are not part of this
repository: Intuition CAD downloads FreeCAD from FreeCAD's own release and runs
all three as separate programs, each under its own licence
(`CAD_BACKEND.md` §2b).

---

## Roadmap

- [ ] Claude Code as a whole-project engineering environment: built (parts,
      assemblies, interfaces, electrical, a bill of materials, a concurrent
      server); a live run with subagents on a whole project is not made yet
      (`ENGINEERING_MCP.md`)
- [x] A stress analysis (FEA) query beside the beam formulas
      (`GENERATIVE.md` §5)
- [ ] A live Claude Code session driving the server since the MCP-only change
      (`MCP_ONLY.md`)
- [ ] Finish verifying the kernel (`CAD_BACKEND.md` §10)
- [ ] STEP import, so a part can come back from another CAD

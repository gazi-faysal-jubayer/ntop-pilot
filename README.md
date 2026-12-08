# ntop-pilot

A local stdio MCP server that lets Claude Code design and run nTop notebooks on this machine.
Built and verified against **nTop 5.26.2** on Windows.

- **Design**: create or edit a parametric `.ntop` notebook from one compact spec.
- **Run**: headless with `ntopcl`, including sweeps in a single nTop process.
- **GUI**: open a notebook in nTop, only when you ask.

## Install

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Register it with Claude Code (adjust the paths; `NTOP_PILOT_SCAN` is optional, see Block catalog):

```powershell
claude mcp add ntop-pilot --scope user -e NTOP_PILOT_SCAN=D:\research -- D:\code\ntop-pilot\.venv\Scripts\python.exe -m ntop_pilot
```

The official docs server is a useful companion for "how do I model X" questions:

```powershell
claude mcp add --transport http --scope user ntop-docs https://docs.ntop.com/mcp
```

| Variable | Default | Purpose |
|---|---|---|
| `NTOP_DIR` | `C:\Program Files\nTopology\nTopology` | Folder with `ntopcl.exe` and `ntop.exe` |
| `NTOP_DATA` | `C:\ProgramData\nTopology` | Offline docs, examples, toolkits |
| `NTOP_PILOT_SCAN` | none | Extra folders of your notebooks to harvest block signatures from, `;`-separated |
| `NTOP_PILOT_HOME` | `%LOCALAPPDATA%\ntop-pilot` | Catalog cache and job folders |

## Tools

| Tool | What it does |
|---|---|
| `search_blocks(query, refresh?)` | Top matches with exact signature, input names and types, output type, enum ids |
| `outline(notebook, section?)` | Inputs, sections, one line per block; a section name gives full depth |
| `inspect(notebook)` | Inputs with type, default, min, max; output; whether it is open in nTop |
| `apply(notebook, spec, run?)` | Create or edit in one all-or-nothing call, test-run before anything is written |
| `run(notebook, inputs \| sweep, mode?, fresh?, wait?)` | Headless run or sweep; returns results or a job id |
| `job(id, action, filter?)` | `status`, `cancel`, or a filtered `log` |
| `mesh_check(file)` | Bounding box, volume, area, watertight for STL and OBJ |

All tools return compact JSON. Problems come back as `{"errors": [{section, block, cause, fix, candidates?}]}`,
all of them at once. Results may also carry `warnings` (nTop's own, located to section and block) and
`notes` (what was corrected automatically).

## What it handles by itself

The rule: it may normalise and retry, but it never guesses. Anything it changes is reported.

| Situation | What happens |
|---|---|
| Several mistakes in one spec | All returned in one call, in well under a second, without starting nTop. Items that only fail because an earlier one failed are not repeated. |
| A name or property that differs only by case, spaces or underscores, with one possible match | Accepted, and listed under `notes`. |
| Unknown block, input, property, or wrong number of inputs | The error carries the real candidates: signatures with their inputs, valid names, valid properties. |
| One run of a sweep fails | `ntopcl` would return nothing for the whole sweep, so the other runs are rerun once in the same call. You get their results plus a located error for the bad run under `failed_runs`. |
| nTop exits without any message | One automatic retry. |
| nTop warns about something | Returned under `warnings` with section and block. |
| nTop calls a block version deprecated | Remembered. On a quick build (under 45 s) `apply` asks nTop to judge candidate signatures for the version it named, and switches only if the rebuilt notebook has no warning and the same nominal output. Only blocks the spec itself created are switched, and only when a numeric output depends on them; a deprecated block already in your notebook is reported and left alone. The verified signature is then used from the start next time. |

## Only what exists in your nTop

- Every block `apply` writes has a signature that nTop itself saved or accepted in a probe run.
- `name.property` is checked against the type's real properties, taken from the docs installed with
  your nTop and from your own notebooks.
- `search_blocks` returns the ribbon location (for example `Modeling > Operations`) and the output
  type's properties from those same docs, and flags deprecated versions.
- A how-to question to `search_blocks` (for example "section cut") returns pages from the installed,
  version-matched docs rather than from memory. If those docs do not cover it, nothing is returned
  (the shipped Hot Keys page, for one, is empty).
- nTop property names are case-sensitive (`volume` works, `Volume` is "Invalid Property"), which is
  why a wrong-case property is corrected and noted rather than passed through.
- The server tells Claude to mention a block, input, property, location or UI step only if a tool
  returned it, and to say so when it could not verify something.

## The apply spec

```json
{
  "inputs": [
    {"name": "length", "value": "60 mm", "min": "40 mm", "max": "100 mm", "desc": "Box length"},
    {"name": "out_path", "type": "file_path", "value": "D:/out/box.stl"}
  ],
  "blocks": {
    "padded_box": {
      "inputs": [{"name": "side", "value": "10 mm"}, {"name": "pad", "value": "1 mm"}],
      "items": [{"name": "side_p", "expr": "side + 2*pad"},
                {"name": "body", "block": "box", "in": [null, "side_p", "side_p", "side_p"]}],
      "output": "body"
    }
  },
  "sections": {
    "1": [{"name": "half_length", "expr": "length / 2"}, {"name": "density", "value": "1 kg/m^3"}],
    "2": [{"name": "body", "block": "padded_box", "in": ["length", "half_length"]}],
    "5": [{"name": "props", "block": "mass_properties", "in": ["body", "density", null]},
          {"name": "volume", "expr": "props.volume"}]
  },
  "output": "volume",
  "remove": ["old_block"]
}
```

- **inputs** are real notebook inputs, so `ntopcl` can drive them. Types: `real` (with units),
  `integer`, `bool`, `text`, `file_path`. `min`/`max` are stored in the input description as
  `[min 40 mm, max 100 mm]`, because the file format has no field for them.
- **sections** `"1"` to `"6"` are Derived parameters, Base geometry, Features, Shell / lattice /
  field-driven design, Checks, Export. They are created in that order and only when used.
- An **item** is a named top-level variable: `block` (a catalog block or a custom block),
  `expr` (compiled to add/subtract/multiply/divide blocks), or `value` (a named constant,
  section 1 only).
- An **input value** is a name, `name.property`, `null` for the block default, `true`/`false`,
  an enum id or label, a list, a nested `{block, in}`, `{expr}`, or `{text}`.
- **blocks** defines custom blocks for logic used more than once. Each is embedded in the
  notebook and called by name.
- **output** is the notebook output. **remove** deletes inputs or blocks that nothing uses.
- Re-using an existing name redefines that block and keeps everything wired to it.

Rules `apply` enforces: no number may be typed into a block input (make it an input or a derived
parameter), names must be unique, a custom block must be used, a block still in use cannot be
removed, and a property must exist on its type.

`run: "limits"` runs nominal, all-minimum and all-maximum in one nTop process.

## Safety

- Files are never overwritten. Editing `part.ntop` writes `part_v2.ntop`, then `part_v3.ntop`.
- `apply` refuses a notebook that is open in nTop (matched by file name in the window title).
- The candidate file is run by `ntopcl` in a scratch folder first. If it fails to load, or any
  block fails at nominal values, nothing is written. With `run: "limits"`, a failure at the
  minimum or maximum set is reported as `limit_errors` and the file is still written, because
  that is a finding about the limits, not a broken file.
- If the build is still running after 150 s but nTop has loaded the file without errors, the
  file is written and a job id is returned.
- Everything `apply` does not touch is kept byte for byte: blocks, values, imported CAD and mesh
  data, existing inputs, embedded custom blocks and per-block display state. A no-op edit of all
  295 notebooks on the development machine reproduced every such chunk exactly.
- Two things are reset in the new version: the result cache (results of the old graph would be
  stale; the original keeps its cache) and the expand/collapse state of blocks.
- `ntopcl --save` is never used: it rewrites input defaults to the last values run.

## Block catalog

nTop publishes no list of block signatures (for example `box<point,real,real,real>` or
`implicit_to_mesh<implicit,real,real,bool,bool>[2.5.0]`). The exact strings exist only inside
notebooks nTop has saved, so the catalog is harvested from:

- the examples and toolkits shipped with nTop, and
- your own notebooks under `NTOP_PILOT_SCAN`.

The offline docs add input names, descriptions and enum ids. A block that has a docs page but
has never appeared in a scanned notebook comes back with `sig: null`. Where a signature could only
be matched to its docs page by input types, the result says the input names are unverified. To add it, place the block
once in nTop, save that notebook under a scanned folder, and call
`search_blocks(query, refresh=true)`. Signatures seen only in pre-5.0 notebooks carry a warning.

## Performance

- Each `ntopcl` process spends about 8 to 16 s on licence and load, then seconds per run. A sweep
  is always one process.
- `ntopcl` stops a sweep at the first run whose output cannot be built and returns no results
  for any run, so failed runs are dropped and the rest rerun automatically (up to three times).
- A block that fails off the output path (an export, say) does not fail the run. Its error is
  still returned under `errors`, and only files written by that job are listed under `files`.
- Results are cached by notebook content and inputs. `fresh=true` forces a rerun.
- `run` waits up to `wait` seconds (default 60), then returns a job id.
- Reading a notebook skips its result cache chunk: `inspect` plus `outline` on a 694 MB notebook
  took 0.03 s.

## File format notes

`.ntop` is a binary container of named chunks holding JSON: `main` (block graph and literal
values), `inpN` (one per notebook input), `sfN` (embedded custom blocks), `sections`, and GUI
state. `ntop_pilot/container.py` round-trips every shipped notebook byte-exact. A notebook written
by `apply` and re-saved by nTop comes back with an identical main graph; nTop recomputes block
units and input metadata itself.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest -q
```

Two tests drive the real `ntopcl` (under a minute in total) and are skipped when it is not
installed.

## Limits

- Notebooks last saved by nTop older than 5.0 can be read but not edited; re-save them in
  current nTop first.
- Custom blocks cannot call other custom blocks, and are embedded rather than exported as
  separate `.ntop` files.
- `mesh_check` reads STL and OBJ, not 3MF.
- New notebooks open with nothing shown in the viewport until you make a block visible in nTop.
- A notebook without an output still runs (exports happen), but there is no value to report.
- `apply` creates inputs of type real, integer, bool, text and file_path. Other input types in
  existing notebooks are kept and can be referenced, but not created.
- Results are reported in mm (and mm^2, mm^3) for lengths, degrees for angles, SI otherwise.

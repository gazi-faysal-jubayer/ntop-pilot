<p align="center"><img src="assets/logo.svg" alt="ntop-pilot" width="440"></p>

A local stdio MCP server that lets Claude Code design and run nTop notebooks on this machine.
Built and verified against **nTop 5.26.2** on Windows.

- **Design**: create or edit a parametric `.ntop` notebook from one compact spec.
- **Run**: headless with `ntopcl`, including sweeps in a single nTop process.
- **GUI**: open a notebook in nTop, only when you ask.

<p align="center">
  <a href="https://youtu.be/C7xn3F948og"><img src="assets/video-thumbnail.jpg" alt="Watch the ntop-pilot video on YouTube" width="640"></a><br>
  <a href="https://youtu.be/C7xn3F948og">▶ Watch the 25-second video</a>
</p>

## Install

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Register it with Claude Code (adjust the paths; `NTOP_PILOT_SCAN` is optional, see [Block catalog](docs/catalog.md)):

```powershell
claude mcp add ntop-pilot --scope user -e NTOP_PILOT_SCAN=D:\research -- D:\code\ntop-pilot\.venv\Scripts\python.exe -m ntop_pilot
```

The official docs server is a useful companion for "how do I model X" questions:

```powershell
claude mcp add --transport http --scope user ntop-docs https://docs.ntop.com/mcp
```

Paths and scan folders can be changed with [environment variables](docs/catalog.md#environment-variables).

## Tools

| Tool | What it does |
|---|---|
| `search_blocks(query, refresh?)` | Top matches with exact signature, input names and types, output type, enum ids |
| `outline(notebook, section?)` | Inputs, sections, one line per block; a section name gives full depth |
| `inspect(notebook)` | Inputs with type, default, min, max; output; whether it is open in nTop; this PC's RAM and threads |
| `apply(notebook, spec, run?)` | Create or edit in one all-or-nothing call, test-run before anything is written |
| `run(notebook, inputs \| sweep, mode?, fresh?, wait?, heavy?)` | Headless run or sweep; returns results or a job id. Meshing and export blocks are left for you to run in nTop |
| `job(id, action, filter?)` | `status`, `cancel`, or a filtered `log` |
| `mesh_check(file)` | Bounding box, volume, area, watertight and number of separate parts for STL and OBJ |

All tools return compact JSON. Problems come back as `{"errors": [{section, block, cause, fix, candidates?}]}`,
all of them at once. Results may also carry `warnings` (nTop's own, located to section and block) and
`notes` (what was corrected automatically).

## Documentation

| Page | What is in it |
|---|---|
| [The apply spec](docs/apply-spec.md) | The spec format, the parametric rules, sections |
| [Behaviour](docs/behaviour.md) | What it handles by itself, only what exists in your nTop, safety, performance |
| [Block catalog and settings](docs/catalog.md) | Where block signatures come from, rescanning, environment variables |
| [Internals](docs/internals.md) | `.ntop` file format notes, tests, limits |
| [Example: gyroid sandwich specimen](docs/example-gyroid-sandwich.md) | A full worked example, from spec to checked STL files |

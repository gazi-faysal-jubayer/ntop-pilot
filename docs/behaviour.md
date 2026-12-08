# Behaviour

Part of [ntop-pilot](../README.md). What the server does on its own, what it refuses to do, and what to expect for speed.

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

## Safety

- Files are never overwritten. Editing `part.ntop` writes `part_v2.ntop`, then `part_v3.ntop`.
- Exports follow the same rule. A path wired into an export block that already exists is written as
  `name_v2.stl`, `name_v3.stl`; the real path is listed under `files`. A missing export folder is created.
  Repeating a finished run is still a cache hit and exports nothing new.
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

## Performance

- Each `ntopcl` process spends about 8 to 16 s on licence and load, then seconds per run. A sweep
  is always one process.
- `ntopcl` stops a sweep at the first run whose output cannot be built and returns no results
  for any run, so failed runs are dropped and the rest rerun automatically (up to three times).
- A block that fails off the output path (an export, say) does not fail the run. Its error is
  still returned under `errors`, and only files written by that job are listed under `files`.
- Every run executes every block, meshing and export included. Check and calibrate first, and add
  the Export section last.
- Results are cached by notebook content and inputs. `fresh=true` forces a rerun.
- `run` waits up to `wait` seconds (default 60), then returns a job id.
- Reading a notebook skips its result cache chunk: `inspect` plus `outline` on a 694 MB notebook
  took 0.03 s.

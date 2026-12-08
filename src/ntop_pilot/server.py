"""ntop-pilot MCP server (stdio): seven tools, compact JSON out, file paths instead of content."""
import asyncio
import copy
import functools
import json
import re
import shutil
import uuid
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import PilotError, catalog, runner
from .mesh import mesh_check as _mesh_check
from .catalog import parse_sig
from .notebook import Notebook, next_version, slot

mcp = MCPServer("ntop-pilot", version="0.1.0", instructions="""Design and run nTop notebooks on this machine.
DESIGN (build or edit): 1) search_blocks for every block you plan to use; never guess a signature.
2) Show the user a short table of parameters (name, nominal, min, max, units) and sections, and wait for OK.
3) One apply(notebook, spec, run="limits") builds it and test-runs nominal, min and max.
Rules: every driving dimension is a notebook input with units and min/max; no numbers inside blocks;
derived values are expr items in section 1; sections in order 1 Derived parameters, 2 Base geometry,
3 Features, 4 Shell / lattice / field-driven design, 5 Checks, 6 Export (skip unused); name blocks by
purpose (wall_thickness); logic used more than once goes in spec.blocks as a custom block.
Notebook inputs are the Inputs section; spec.output is the Output section.
HEAVY WORK IS THE USER'S: meshing, FE, analysis, optimisation and export blocks are written in Manual Run Mode and
are left out of every run and of apply's test run (listed under "manual"); the user runs them in nTop. Pass
run(heavy=true) only when the user asks for that in their message. Never pick a mesh tolerance from memory:
inspect gives this PC's RAM and threads; measure a small sample (one unit cell, output = mesh "face count")
at a few tolerances, scale to the part, and keep the tolerance a notebook input.
New notebooks show their last geometry block; spec.show names other blocks to make visible.
RUN (default for existing notebooks): inspect, then run(notebook, inputs | sweep). Long runs return a job id.
GUI: run(notebook, mode="gui") only when the user asks to look at it.
Files are never overwritten: edits save name_v2.ntop, name_v3.ntop. Values are SI unless a unit is shown.
ONLY WHAT EXISTS: tell the user about a block, input, property, ribbon location or nTop UI step only if a tool
returned it (search_blocks also answers how-to questions from the installed docs); otherwise say it is unverified.
Results may carry notes (what was auto-corrected), warnings (from nTop) and errors (all of them at once).""")


def tool(fn):
    """Register a blocking function as a tool: runs off the event loop, returns compact JSON,
    and turns PilotError into {"errors": [{section, block, cause, fix, candidates?}, ...]}."""
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            res = await asyncio.to_thread(fn, *args, **kwargs)
        except PilotError as e:
            res = {"errors": e.all}
        except (OSError, ValueError, KeyError, StopIteration) as e:
            res = {"errors": [{"cause": f"{type(e).__name__}: {e}"[:300], "fix": "check the file is a valid, closed .ntop notebook"}]}
        return json.dumps(res, ensure_ascii=False, separators=(",", ":"))
    return mcp.tool(structured_output=False)(wrapper)


def locate_type_errors(errors, suspects):
    """nTop reports a type error at load without section or block; apply's own type check knows where it is."""
    for e in errors:
        e["cause"] = e["cause"].split("support team. | ")[-1]
        m = re.search(r"expected of type (\w+).*?but is (?:of type )?(\w+)", e["cause"])
        hit = m and [s for s in suspects if (s["expected"], s["got"]) == m.groups()]
        if hit:
            e.update(section=hit[0]["section"], block=hit[0]["block"], cause=f"input {hit[0]['input']} expects {m.group(1)} but got {m.group(2)}")
    return errors


def _path(notebook, must_exist=True):
    p = Path(notebook).expanduser()
    if p.suffix.lower() != ".ntop":
        raise PilotError(f"{p.name} is not an .ntop file", "pass the full path of a notebook")
    if must_exist and not p.is_file():
        raise PilotError(f"{p} does not exist", "check the path")
    return p.resolve()


@tool
def search_blocks(query: str, refresh: bool = False):
    """Find nTop blocks or enums by name: exact signature, input names:types, output type and its properties, ribbon
    location, deprecation. A how-to question returns pages of the installed nTop docs. refresh=true rescans (slow)."""
    return catalog.search(query, refresh=refresh)


@tool
def outline(notebook: str, section: str | None = None):
    """Compact tree of a notebook: inputs, sections, one line per block. Pass section ("2" or its name) for full depth."""
    return Notebook.open(_path(notebook)).outline(section)


@tool
def inspect(notebook: str):
    """Inputs (type, default, min, max) and output of a notebook, whether it is open in nTop, and this PC's RAM/threads."""
    p = _path(notebook)
    return {**Notebook.open(p).inspect(), "open_in_ntop": runner.is_open(p), "machine": runner.machine()}


def _preflight(nb, sets, name, seconds=150):
    """Run a candidate notebook from a scratch folder -> (job, finished, status, the exact bytes nTop ran)."""
    data = nb.to_bytes()
    tmp = runner.JOBS / "_preflight" / uuid.uuid4().hex[:8] / name
    tmp.parent.mkdir(parents=True)
    tmp.write_bytes(data)
    job, done, st = runner.execute(nb, sets, notebook=tmp, seconds=seconds)
    if done:
        shutil.rmtree(tmp.parent, ignore_errors=True)
    return job, done, st, data


def _nominal(st):
    return st.get("out") or (st.get("runs") or [{}])[0].get("out")


def _same(a, b, tol=0.01):
    """Two reported outputs agree: numbers within `tol`, anything else identical."""
    num = [re.match(r"-?[\d.]+(?:e-?\d+)?", str(x)) for x in (a, b)]
    if all(num):
        x, y = (float(m.group()) for m in num)
        return abs(x - y) <= tol * max(abs(x), abs(y), 1e-30)
    return a == b


def _upgrade(nb, cat, warn, sets, before):
    """nTop called a block version deprecated. Let nTop judge candidate signatures for the version it asked
    for, then keep one only if the rebuilt notebook has no such warning and the same nominal output.
    -> (upgraded bytes, note, job, status) or (None, note, None, None). Nothing is guessed: nTop decides.
    Only blocks this spec created are touched, and only when a numeric output depends on them, because that
    number is the evidence that the new version does the same job."""
    base, new_ver = warn["deprecated"], warn["update_to"]
    feeds = nb.upstream(nb.fn["output"]) if nb.fn.get("output") in nb.by_id else set()
    olds = [b for b in nb.fn["code"] if parse_sig(b["func"])[0] == base and catalog.is_deprecated(cat, b["func"])
            and b["id"] >= nb.created_from and b["id"] in feeds]
    if not olds or not re.match(r"-?[\d.]", str(before)):
        return None, None, None, None
    types = parse_sig(olds[0]["func"])[1]
    known = [s for s in catalog.overloads(cat, base) if not catalog.is_deprecated(cat, s) and len(parse_sig(s)[1]) == len(types)]
    if not known:  # same inputs under the new version, with each scalar also tried as a field
        reals = [i for i, t in enumerate(types) if t == "real"][:3]
        cands = [f"{base}<{','.join('real_field' if i in reals and mask >> reals.index(i) & 1 else t for i, t in enumerate(types))}>[{new_ver}]"
                 for mask in range(2 ** len(reals))]
        probe = copy.deepcopy(nb)
        for k, sig in enumerate(cands):  # off the output path, so an unknown one only logs "Unknown block"
            probe.root["inputs"].append(slot(probe.clone(olds[0]["id"], func=sig, name=f"_probe_{k}")))
        job = _preflight(probe, [{}], "probe.ntop", 120)[0]
        lines = runner.log(job, r"_probe_\d+ complete")["shown"]
        known = [sig for k, sig in enumerate(cands) if any(f"_probe_{k} complete" in x for x in lines)]
    ids = {o["id"] for o in olds}
    for sig in known[:2]:
        new = copy.deepcopy(nb)
        for b in new.fn["code"]:
            if b["id"] in ids:
                b["func"] = sig
        job, done, st, data = _preflight(new, sets, nb.path.name, 120)
        clean = done and st["state"] == "done" and not st.get("errors") and not st.get("failed_runs")
        if clean and not any(w.get("deprecated") == base for w in st.get("warnings", [])) and _same(before, _nominal(st)):
            catalog.add_verified(cat, sig, olds[0]["type"])
            return data, (f"{olds[0]['func']} is deprecated in your nTop; upgraded to {sig}, which nTop accepted "
                         f"(no warning, nominal output {before} -> {_nominal(st)})"), job, st
    return None, (f"nTop reports this {base} version as deprecated, and no replacement could be verified. "
                  "Place the block once in nTop, save, then search_blocks(query, refresh=true)"), None, None


@tool
def apply(notebook: str, spec: dict, run: str = "nominal"):
    """Create a notebook (new path) or edit one (saves name_vN.ntop) in one all-or-nothing call. Every spec problem
    is returned at once. The result is test-run in nTop first; if it fails to load or build at nominal, nothing is written.
    Heavy blocks (mesh, FE, analysis, export) are written in Manual Run Mode and NOT test-run: see "manual" in the result.
    run: "nominal" or "limits" (nominal, all-min, all-max; a failed min/max is reported, the file is still written).
    spec = {inputs:[{name, value:"60 mm", min, max, desc, type?}], sections:{"1".."6":[item]}, output:name, remove:[name],
            blocks:{custom_name:{inputs:[...], items:[item], output:name}}, show:[name]}  (blocks = reusable custom blocks; show = visible in viewport)
    item = {name, block:id|signature|custom_name, in:[v,...] | {input name:v}, manual?:bool} | {name, expr:"a + 2*b"} | {name, value:"1 kg/m^3"} (section 1)
    v = "name" | "name.property" | null (default) | true/false | enum id or label | [v,...] | {block,in} | {expr} | {text}"""
    path = _path(notebook, must_exist=False)
    cat = catalog.get()
    if path.exists():
        if runner.is_open(path):
            raise PilotError(f"{path.name} is open in nTop", "save and close it in nTop, then retry")
        nb, target = Notebook.open(path), next_version(path)
    else:
        if not path.parent.is_dir():
            raise PilotError(f"folder {path.parent} does not exist", "create it or choose another path")
        nb, target = Notebook(path, cat["ntop"]), path
    changed = nb.apply(spec, cat)  # raises with every spec problem; nTop is not started for those
    nb.path = target
    sets = runner.input_sets(nb, sweep="limits" if run == "limits" else None)
    job, done, st, data = _preflight(nb, sets, target.name)
    notes = nb.notes + st.get("notes", [])
    lines = runner.log(job, r"Notebook started|\[E\]")["shown"]
    loaded = any("Notebook started" in x for x in lines) and not any("[E]" in x for x in lines)
    errs = locate_type_errors(st.get("errors", []), nb.suspects) + st.get("failed_runs", [])
    nominal_bad = [e for e in errs if e.get("run", 0) == 0] or (st["state"] == "failed" and not errs)
    if nominal_bad or not (done or loaded):
        return {"written": False, "job": job, "errors": errs or [{
            "cause": f"nTop exited with code {st.get('exit')} without an error message" if done else "nTop did not finish loading in time",
            "fix": f"job('{job}', 'log'), then retry"}]}
    warn = st.get("warnings", [])
    dep = next((w for w in warn if w.get("deprecated")), None)
    if dep and done and not errs and st["s"] <= 45:  # cheap enough to let nTop find the current version now
        new, note, job2, st2 = _upgrade(nb, cat, dep, sets, _nominal(st))
        if note:
            notes.append(note)
        if new:
            data, job, st = new, job2, st2
            warn = st.get("warnings", [])
    with open(target, "xb") as f:  # "x": never overwrite; exactly the bytes nTop just ran
        f.write(data)
    out = {"file": str(target), "changed": changed, "job": job}
    out.update({k: st[k] for k in ("state", "s", "output", "out", "runs", "files", "last", "note", "manual", "manual_note") if k in st})
    if errs:  # nominal passed; these are min/max runs that failed: a design finding, not a file problem
        out["limit_errors"] = errs
    if warn:
        out["warnings"] = warn
    if notes:
        out["notes"] = notes
    return out


@tool
def run(notebook: str, inputs: dict | None = None, sweep: dict | list | str | None = None, mode: str = "run",
        fresh: bool = False, wait: int = 60, heavy: bool = False):
    """Run a notebook headless. inputs {name:"70 mm"}; sweep "limits" | {name:[values]} (grid) | [{name:value}] (sets):
    one nTop process for all runs; a run that fails is reported and the others still return. Returns results, or a job
    id if still running after `wait` s. Results are cached; fresh=true reruns. mode="gui" opens it in nTop (only when asked).
    Meshing, analysis and export blocks are skipped and listed under "manual"; heavy=true runs them (only when the user asks)."""
    p = _path(notebook)
    if mode == "gui":
        return runner.gui(p)
    nb = Notebook.open(p)
    return runner.execute(nb, runner.input_sets(nb, inputs, sweep), fresh, seconds=wait, heavy=heavy)[2]


@tool
def job(id: str, action: str = "status", filter: str | None = None):
    """action: "status" | "cancel" | "log" (errors, warnings, progress; or lines matching regex `filter`)."""
    if action == "log":
        return runner.log(id, filter)
    if action == "cancel":
        return runner.cancel(id)
    src = Path(runner._meta(id)["notebook"])
    return runner.status(id, Notebook.open(src) if src.is_file() else None)


@tool
def mesh_check(file: str):
    """Bounding box, volume, area, watertightness and number of separate parts of an exported STL or OBJ."""
    return _mesh_check(file)


def main():
    mcp.run()


if __name__ == "__main__":
    main()

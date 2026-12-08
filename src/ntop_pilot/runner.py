"""Run notebooks headless with ntopcl as background jobs; sweeps, result cache, log filter.

ntopcl spends ~16 s on licence and load per process, then seconds per run, so a sweep is always
ONE process fed "values" arrays. A job's folder name is the hash of notebook content + inputs,
which makes the folder the result cache as well.
"""
import csv
import ctypes
import hashlib
import itertools
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import DATA, NTOP, NTOPCL, PilotError, catalog
from .catalog import parse_sig
from .notebook import limits, quantity, show

JOBS = DATA / "jobs"
MAX_RUNS = 200
_procs = {}
_launched = {}  # notebook path -> time we started nTop on it; its window title takes seconds to appear
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_FIXES = [("Unknown block", "this block signature is not valid in your nTop; search_blocks for the current one"),
          ("expected of type", "an input has the wrong type; compare the block's inputs with search_blocks"),
          ("is None but not optional", "a required input is unset; give it a value"),
          ("out of range", "this run's input value is outside what the block accepts; tighten the input's min/max"),
          ("unable to load", "the file is not loadable; nothing was written"),
          ("Output block is unbuilt", "an upstream block failed; fix that one first")]


def is_open(path):
    """True if an nTop window shows this notebook (matched by file name in the window title)."""
    try:
        out = subprocess.run(["tasklist", "/v", "/fo", "csv", "/nh", "/fi", "imagename eq ntop.exe"],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL, creationflags=_NOWIN, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(row and Path(path).name.lower() in row[-1].lower() for row in csv.reader(out.splitlines()))


def gui(path):
    if is_open(path) or time.time() - _launched.get(str(path), 0) < 90:
        return {"opened": False, "note": "already open (or still opening) in nTop"}
    _launched[str(path)] = time.time()
    subprocess.Popen([str(NTOP), str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=_NOWIN)
    return {"opened": True, "file": str(path)}


def input_sets(nb, inputs=None, sweep=None):
    """-> list of {name: value}. sweep: 'limits' | {name: [values]} (grid) | [{...}, ...] (explicit)."""
    info = {d["name"]: d for d in nb.input_info()}
    if sweep is None:
        sets = [dict(inputs or {})]
    elif sweep == "limits":
        lim = {n: d for n, d in info.items() if "min" in d}
        if not lim:
            raise PilotError("no input has min/max limits", "set them with apply: inputs [{name, min, max}]")
        sets = [{}, {n: d["min"] for n, d in lim.items()}, {n: d["max"] for n, d in lim.items()}]
        sets = [{**(inputs or {}), **s} for s in sets]
    elif isinstance(sweep, dict):
        keys = list(sweep)
        sets = [{**(inputs or {}), **dict(zip(keys, combo))} for combo in itertools.product(*(sweep[k] for k in keys))]
    else:
        sets = [{**(inputs or {}), **s} for s in sweep]
    if not 0 < len(sets) <= MAX_RUNS:
        raise PilotError(f"sweep has {len(sets)} runs", f"keep it between 1 and {MAX_RUNS}")
    unknown = {k for s in sets for k in s} - set(info)
    if unknown:
        raise PilotError(f"unknown inputs {sorted(unknown)}", f"inputs are: {list(info)}")
    used = [n for n in info if any(n in s for s in sets)]
    # an input given in only some sets takes its default in the others; notebook order keeps the cache key stable
    sets = [{n: s.get(n, info[n].get("default")) for n in used} for s in sets]
    if len(sets) > 1:  # exports must not overwrite each other across runs
        for name, d in info.items():
            vals = [s.get(name, d.get("default")) for s in sets]
            if d["type"] == "file_path" and vals[0] and len(set(vals)) == 1:
                p = Path(vals[0])
                for i, s in enumerate(sets):
                    s[name] = str(p.with_name(f"{p.stem}_{i}{p.suffix}")).replace("\\", "/")
    return sets


def free_exports(nb, sets):
    """Never export onto an existing file: a path wired into an export block that is taken (on disk or by
    an earlier run of this sweep) becomes name_v2, _v3, ... A missing folder is created, so the export cannot fail on that."""
    info = {d["name"]: d for d in nb.input_info()}
    names = [it["name"] for it in nb.inputs]
    exports = {names[s["modelInputIdx"]] for b in nb.fn["code"] if parse_sig(b.get("func") or "")[0].startswith("export")
               for s in b["inputs"] if 0 <= s.get("modelInputIdx", -1) < len(names)}
    out, taken = [dict(s) for s in sets], set()
    for name in sorted(exports):
        for s in out:
            want = s.get(name) or info[name].get("default")
            if not want:
                continue
            p, n = Path(want), 1
            while p.exists() or str(p).lower() in taken:
                n += 1
                p = Path(want).with_name(f"{Path(want).stem}_v{n}{Path(want).suffix}")
            taken.add(str(p).lower())
            p.parent.mkdir(parents=True, exist_ok=True)
            s[name] = str(p).replace("\\", "/")
    keys = [n for n in names if any(n in s for s in out)]  # every run needs the same inputs, in notebook order
    return [{n: s.get(n, info[n].get("default")) for n in keys} for s in out]


def _payload(nb, sets):
    types = {d["name"]: d["type"] for d in nb.input_info()}
    out = []
    for name in sets[0]:
        vals, entry = [s[name] for s in sets], {"name": name, "type": types[name]}
        if types[name] == "real":
            for v in vals:
                quantity(v)  # same validation as apply, raises on a bad number or unit
            parsed = [re.fullmatch(r"\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*(.*?)\s*", str(v)) for v in vals]
            units = {m.group(2) for m in parsed}
            if len(units) > 1:
                raise PilotError(f"input '{name}' mixes units {sorted(units)}", "use the same unit in every run")
            vals = [float(m.group(1)) for m in parsed]
            if units != {""}:
                entry["units"] = units.pop()
        entry.update({"value": vals[0]} if len(sets) == 1 else {"values": vals})
        out.append(entry)
    return {"inputs": out}


def _key(path, payload):
    path, h = Path(path), hashlib.sha256()
    st = path.stat()
    h.update(path.read_bytes() if st.st_size < 64_000_000 else f"{path}|{st.st_size}|{st.st_mtime_ns}".encode())
    h.update(json.dumps(payload, sort_keys=True).encode())
    return h.hexdigest()[:12]


def _meta(job, **update):
    f = JOBS / job / "meta.json"
    if not f.exists():
        raise PilotError(f"no job '{job}'", "use the id returned by run or apply")
    m = json.loads(f.read_text(encoding="utf-8"))
    if update:
        m.update(update)
        f.write_text(json.dumps(m), encoding="utf-8")
    return m


def machine():
    """What this PC offers a heavy block: RAM, cores, and whether nTop's own GPU acceleration is switched on."""
    class Mem(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(k, ctypes.c_ulonglong) for k in "total free a b c d e".split()]
    m = Mem(size=ctypes.sizeof(Mem))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    out = {"ram_gb": round(m.total / 2 ** 30, 1), "free_gb": round(m.free / 2 ** 30, 1), "threads": os.cpu_count()}
    try:  # read only; this is nTop's own settings file
        gpu = Path(os.environ["APPDATA"]) / "nTopology" / "settings" / "store" / "d_gpu.json"
        out["ntop_gpu_acceleration"] = bool(json.loads(gpu.read_text(encoding="utf-8")).get("enable_gpu"))
    except (OSError, KeyError, ValueError):
        pass
    return out


def start(nb, sets, fresh=False, notebook=None, heavy=False):
    """Start (or reuse) a job; returns its id. `notebook` overrides the file to run (apply's preflight copy).
    Unless `heavy`, meshing, analysis and export blocks are left out of the run: they are the user's to run."""
    path = Path(notebook or nb.path)
    lite, manual = nb.run_copy(heavy)
    payload = _payload(nb, sets)
    job = _key(path, {**payload, "heavy": True} if heavy else payload)
    d = JOBS / job
    if job in _procs and _procs[job].poll() is None:
        return job  # the same run is already in progress
    if not fresh and (d / "meta.json").exists() and _meta(job).get("exit") == 0 and (d / "out.json").exists():
        _meta(job, cached=True)
        return job
    d.mkdir(parents=True, exist_ok=True)
    for f in ("out.json", "log.txt"):
        (d / f).unlink(missing_ok=True)
    sets = free_exports(lite, sets)  # after the cache lookup, so repeating a finished run is still a cache hit
    payload = _payload(nb, sets)
    (d / "in.json").write_text(json.dumps(payload), encoding="utf-8")
    if lite is not nb:  # run the copy, never the user's file
        path = d / "run.ntop"
        path.write_bytes(lite.to_bytes())
    cmd = [str(NTOPCL), "-v", "2"] + (["-j", "in.json"] if payload["inputs"] else []) + ["-o", "out.json", str(path)]
    if not NTOPCL.exists():
        raise PilotError(f"ntopcl not found at {NTOPCL}", "set NTOP_DIR to your nTop install folder")
    log = open(d / "log.txt", "wb")
    p = _procs[job] = subprocess.Popen(cmd, cwd=d, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=_NOWIN)
    (d / "meta.json").write_text(json.dumps({"notebook": str(nb.path), "sets": sets, "t0": time.time(), "pid": p.pid, "manual": manual}), encoding="utf-8")

    def reap():
        code = p.wait()
        log.close()
        if _meta(job).get("state") != "cancelled":
            _meta(job, exit=code, t1=time.time())

    threading.Thread(target=reap, daemon=True).start()
    return job


def wait(job, seconds):
    """Block up to `seconds`; True when the job has finished."""
    p, end = _procs.get(job), time.time() + seconds
    if p is not None:
        try:
            p.wait(max(0, seconds))  # wakes the moment nTop exits
        except subprocess.TimeoutExpired:
            return False
    while time.time() < end:  # the exit code is written by the reaper thread a moment later
        if "exit" in _meta(job) or _meta(job).get("state") == "cancelled":
            return True
        time.sleep(0.05)
    return "exit" in _meta(job)


def execute(nb, sets, fresh=False, notebook=None, seconds=60, heavy=False):
    """Run until finished or `seconds` -> (job, finished, status). Two things are handled here, not by the caller:
    nTop dying without a message is retried once; and a sweep run that fails is dropped and the rest rerun,
    because ntopcl returns no results at all for a sweep with one failed run."""
    sets, index, failed, notes, end, retried = list(sets), list(range(len(sets))), [], [], time.time() + seconds, False
    while True:
        job = start(nb, sets, fresh, notebook, heavy)
        done = wait(job, max(1, end - time.time()))
        st = status(job, nb)
        for e in st.get("errors", []):
            if "run" in e:
                e["run"] = index[e["run"]]  # report the position in the sweep that was asked for
        errs = st.get("errors", [])
        if not done or st["state"] != "failed":
            break
        if not errs and not retried:
            retried, fresh = True, True
            notes.append("nTop exited without a message; retried once")
            continue
        if not errs or "run" not in errs[0] or len(sets) < 2 or len(failed) >= 3:
            break
        at = index.index(errs[0]["run"])
        failed.append(errs[0])
        del sets[at], index[at]
    if failed:
        st["failed_runs"] = failed
        notes.append("failed runs were dropped and the others rerun; their exports were written again")
        if "runs" not in st and "out" in st:  # one survivor: keep the same shape as a sweep
            st["runs"] = [{"in": {}, "out": st.pop("out")}]
    if notes:
        st["notes"] = notes
    return job, done, st


def _log(job):
    f = JOBS / job / "log.txt"
    return f.read_text(encoding="utf-8", errors="replace").splitlines() if f.exists() else []


def errors(job, nb=None):
    """[{section, block, cause, fix, run?}] parsed from the ntopcl log; `run` is the index in a sweep."""
    out, lines, run = [], _log(job), 0
    many = len(_meta(job).get("sets", [])) > 1
    for i, line in enumerate(lines):
        it = re.search(r"Running iteration (\d+)", line)
        run = int(it.group(1)) if it else run
        m = re.search(r"\[E\]:\s*(.*)", line)
        if not m:
            continue
        msg = m.group(1)
        for extra in lines[i + 1:i + 3]:  # untimestamped continuation lines carry the detail
            if re.match(r"\d\d:\d\d:\d\d \[", extra):
                break
            msg += " | " + extra.strip()
        name, _, rest = msg.removeprefix("Fatal error: ").partition(": ")
        e = {"cause": msg[:300], "fix": next((f for k, f in _FIXES if k in msg), "see job(id, 'log') and outline(notebook, section)")}
        hit = nb and rest and next((b for b in nb.fn["code"] if b["name"] == name), None)
        if hit:
            sec, top = nb.where(hit["id"])
            e = {"section": sec, "block": top or name, "cause": rest[:300], "fix": e["fix"]}
        if many:
            e["run"] = run
        out.append(e)
    primary = [e for e in out if "unbuilt" not in e["cause"]]
    return (primary or out)[:8]


def warnings(job, nb=None):
    """nTop's own warnings, deduplicated: [{section?, block?, warning}]. A deprecation is also recorded in
    the catalog, so the next search_blocks and apply know that version is outdated."""
    out, seen, cat = [], set(), catalog.get()
    for line in _log(job):
        m = re.search(r"\[W\]:\s*(.*)", line)
        if not m or m.group(1) in seen or "can't find output" in m.group(1):
            continue
        seen.add(m.group(1))
        name, _, rest = m.group(1).partition(": ")
        w = {"warning": (rest or name)[:240]}
        dep = re.search(r"([\d.]+) is deprecated\. Update to .*?(\d[\d.]*\d)", rest)
        base = catalog.note_deprecated(cat, name, dep.group(1), dep.group(2)) if dep else catalog.base_of_title(cat, name)
        if dep and base:
            w.update(deprecated=base, update_to=dep.group(2))
        if nb:  # nTop names its own block type ("Shell") in some warnings, the notebook's block in others
            hit = next((b for b in nb.fn["code"] if b["name"] == name), None) or next(
                (b for b in nb.fn["code"] if base and parse_sig(b["func"])[0] == base and (not dep or catalog.is_deprecated(cat, b["func"]))), None)
            if hit:
                w["section"], w["block"] = nb.where(hit["id"])
        out.append(w)
    return out[:6]


def status(job, nb=None):
    m = _meta(job)
    out = {"job": job, "state": m.get("state") or ("running" if "exit" not in m else "done" if m["exit"] == 0 else "failed")}
    if out["state"] == "running" and job not in _procs:
        out["state"] = "lost"  # started by an earlier server process
    out["s"] = round(m.get("t1", time.time()) - m["t0"], 1)
    if m.get("manual"):
        out["manual"] = m["manual"]
        out["manual_note"] = "not run: heavy or export blocks, left for the user to run in nTop"
    lines = _log(job)
    if out["state"] == "running":
        out["last"] = lines[-1][:160] if lines else ""
        out["runs_done"] = max(0, sum("Running iteration" in x for x in lines) - 1)
        return out
    if m.get("cached"):
        out["cached"] = True
    res = JOBS / job / "out.json"
    if out["state"] == "done" and res.exists():
        runs = []
        is_file = lambda v: isinstance(v, str) and re.search(r"[\\/].*\.\w{2,5}$", v)
        for s, r in zip(m["sets"], json.loads(res.read_text(encoding="utf-8"))):
            v = r.get("value")
            val = show(v["val"], v.get("units")) if isinstance(v, dict) and "val" in v else f"<{r.get('type')}>"  # geometry has no short value
            # paths are listed once under "files", in run order
            runs.append({"in": {k: x for k, x in s.items() if not is_file(x)}, "out": val} if len(m["sets"]) > 1 else {"out": val})
            out["output"] = r.get("name")
        out.update(runs[0] if len(runs) == 1 else {"runs": runs})
        # only files this job wrote: an export that failed must not be reported through an older file
        files = [v for s in m["sets"] for v in s.values() if is_file(v) and Path(v).is_file() and Path(v).stat().st_mtime >= m["t0"] - 2]
        if files:
            out["files"] = files
        errs = errors(job, nb)
        if errs:  # ntopcl exits 0 when a block off the output path fails (an export, say)
            out["errors"] = errs
        warn = warnings(job, nb)
        if warn:
            out["warnings"] = warn
    elif out["state"] == "done":
        out["note"] = "the notebook has no output, so there is no value to report; set one with apply(notebook, {output: name})"
    elif out["state"] == "failed":
        out.update(exit=m["exit"], errors=errors(job, nb))
    return out


def log(job, pattern=None, limit=40):
    """Errors, warnings and iteration markers by default, or lines matching `pattern`; capped."""
    lines = _log(job)
    rx = re.compile(pattern or r"\[E\]|\[W\]|iteration|successfully|^\D", re.I)
    hits = [x[:200] for x in lines if rx.search(x)]
    return {"job": job, "lines": len(lines), "shown": hits[-limit:], "path": str(JOBS / job / "log.txt")}


def cancel(job):
    p = _procs.get(job)
    if p is None or p.poll() is not None:
        return status(job)
    _meta(job, state="cancelled", t1=time.time())
    subprocess.run(["taskkill", "/pid", str(p.pid), "/t", "/f"], capture_output=True, stdin=subprocess.DEVNULL, creationflags=_NOWIN)
    return status(job)

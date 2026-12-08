"""Notebook model: read (outline, inspect) and edit (apply) the block graph of an .ntop file.

Field shapes were copied from nTop 5.26.2's own output: a notebook written here and re-saved by
ntopcl comes back with an identical main graph. nTop recomputes block units and input
metadata on load, so those are written empty.
"""
import ast
import copy
import difflib
import json
import math
import re
import time
import uuid
from pathlib import Path

from . import PilotError
from .catalog import describe, input_names, is_deprecated, overloads, parse_sig, search
from .container import PAD, dump, empty_cache, enc, jchunk, load, read_blob, read_fn, write_fn

SECTIONS = ["1. Derived parameters", "2. Base geometry", "3. Features",
            "4. Shell / lattice / field-driven design", "5. Checks", "6. Export"]
DEF = {  # key set of a notebook authored by nTop 5.26.2
    "description": "", "displayname": "", "function": "", "inputs": [],
    "newSystemOutput": {"type": ""}, "output": {"default_type": "", "type": ""},
    "outputBaseUnits": {}, "releasestage": 2, "runaspects.defaultname": "",
    "runaspects.disablelistprocessing": False, "runaspects.embeddable": False,
    "runaspects.implicitparam": 0, "runaspects.iterative": False,
    "runaspects.overloadpriority": 0, "runaspects.progstages": -1, "runaspects.rons": 1,
    "runaspects.searchable": True, "runaspects.security": False,
    "runaspects.sideeffects": False, "runaspects.startvisible": True,
    "unitsVariadicMultiplier": [0, 1],
}
_L, _M, _T = {"length": 1}, {"mass": 1}, {"time": 1}
_F, _P = {"length": 1, "mass": 1, "time": -2}, {"length": -1, "mass": 1, "time": -2}
UNITS = {  # name -> (factor to SI, dimensions); dimension names as nTop stores them
    "m": (1, _L), "mm": (1e-3, _L), "cm": (1e-2, _L), "um": (1e-6, _L), "in": (0.0254, _L), "ft": (0.3048, _L),
    "rad": (1, {"angle": 1}), "deg": (math.pi / 180, {"angle": 1}),
    "kg": (1, _M), "g": (1e-3, _M), "s": (1, _T), "K": (1, {"temp": 1}),
    "N": (1, _F), "kN": (1e3, _F), "Pa": (1, _P), "kPa": (1e3, _P), "MPa": (1e6, _P), "GPa": (1e9, _P),
}
_SI = {"length": "m", "mass": "kg", "time": "s", "temp": "K", "angle": "rad"}
_ufn = lambda: "user_func_" + str(uuid.uuid4()).replace("-", "_")


def quantity(text):
    """'60 mm' -> (0.06, {'length': 1}); '0.3' -> (0.3, {}); 'kg/m^3' style units work too."""
    m = re.fullmatch(r"\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*(.*?)\s*", str(text))
    if not m:
        raise PilotError(f"'{text}' is not a number with units", "write it like '60 mm', '45 deg' or '0.3'")
    val, dims = float(m.group(1)), {}
    for part in re.split(r"(?=[*/])", m.group(2)) if m.group(2) else []:
        sign = -1 if part.startswith("/") else 1
        name, _, power = part.lstrip("*/ ").partition("^")
        if name not in UNITS:
            raise PilotError(f"unknown unit '{name}' in '{text}'", f"use one of: {', '.join(UNITS)}")
        k, d = UNITS[name]
        p = sign * int(power or 1)
        val *= k ** p
        for dim, e in d.items():
            dims[dim] = dims.get(dim, 0) + e * p
    return val, {k: v for k, v in dims.items() if v}


def show(val, dims):
    """SI value + nTop dimensions -> short text. Lengths in mm and angles in deg, the rest SI."""
    dims = dims or {}
    if not isinstance(val, (int, float)):
        return str(val)
    if set(dims) == {"length"}:
        p = dims["length"]
        return f"{val * 1e3 ** p:.6g} mm" + (f"^{p}" if p != 1 else "")
    if dims == {"angle": 1}:
        return f"{math.degrees(val):.6g} deg"
    unit = " ".join(_SI.get(k, k) + (f"^{v}" if v != 1 else "") for k, v in sorted(dims.items()))
    return f"{val:.6g} {unit}".strip()


def slot(ref=0, *, inp=-1, expr="", default=False, name="", prop=()):
    return {"instanceId": -1 if inp >= 0 else ref, "meta": {"expression": expr, "is_default": default, "name": name},
            "modelInputIdx": inp, "propchain": list(prop)}


def block(id, name, func, type, inputs=(), units=None, autoc=False, qual=0, desc=""):
    return {"autoc": autoc, "bldst": 0, "func": func, "id": id, "inputs": list(inputs),
            "meta": {"desc": desc, "import": 0}, "name": name, "optional": False, "paust": 0,
            "qual": qual, "type": type, "units": units or {}, "unitsKnown": True}


def _leaf_value(type, value):
    """Python value -> the JSON shape nTop stores for a literal of this type."""
    if type == "real":
        v, d = value if isinstance(value, tuple) else quantity(value)
        return {"isFinite": True, "units": d, "val": v}
    if type == "text":
        return {"string": str(value)}
    if type == "unit_length_enum":
        return {"id": str(value)}
    if type.endswith("_enum"):
        return {"enum": int(value)}
    if type == "bool":
        return {"val": bool(value)}
    if type == "integer":
        return {"val": int(value)}
    return {"val": value}  # file_path


def limits(desc):
    """'Wall [min 1 mm, max 3 mm]' -> ('Wall', '1 mm', '3 mm')"""
    m = re.search(r"\s*\[min (.+?), max (.+?)\]\s*$", desc or "")
    return ((desc[:m.start()].strip(), m.group(1), m.group(2)) if m else ((desc or "").strip(), None, None))


class Cascade(PilotError):
    """An item depends on something that already failed; it is skipped, not reported a second time."""


_loose = lambda s: re.sub(r"[\s_]+", "", str(s)).lower()  # names equal up to case, spaces and underscores


_fn_block = lambda b: bool(b.get("func")) and not b["func"].startswith("core.")
VIEW = {"attributes": [{"id": 11, "name": "display_mode", "type": 2, "value": 0},  # one visible block, as nTop 5.26 stores it
                       {"id": 13, "name": "color", "type": 5, "value": [0.7239000201225281, 0.7239000201225281, 0.7239000201225281, 1.0]},
                       {"id": 14, "name": "transparency", "type": 1, "value": 0}, {"id": 15, "name": "opacity", "type": 3, "value": 50}],
        "modelId": -1, "opacity": 0.5, "transparent": False, "visible": True, "wireframe": False}


def is_heavy(b):
    """Meshing, FE meshing, analysis and optimisation: the blocks nTop's own notebooks keep in Manual Run Mode
    (stored as paust 1). A block the user put in that mode counts too."""
    return _fn_block(b) and (b["type"] in ("mesh", "fe_mesh") or b["type"].endswith("_result") or b.get("paust") == 1)


def is_export(b):
    return parse_sig(b.get("func") or "")[0].startswith("export")


class Notebook:
    def __init__(self, path, ver=(5, 26, 2)):
        self.path, self.ver = Path(path), list(ver)
        root = block(100, "root", "core.group<any>", "group", qual=2)
        self.fn = {"code": [root], "def": {**DEF, "displayname": self.path.stem, "function": _ufn()},
                   "dependencies": [], "fninf": None, "output": -1}
        self.leaves, self.inputs = [], []
        self.sections = {"decorations": [], "poles": [0]}
        self.chunks = [["JSON", "turhe", PAD, b""], ["ntopfn", "main", PAD, b""], empty_cache(), jchunk("view", []),
                       jchunk("open", []), jchunk("viewport", {"currentPositions": [], "savedPositions": []}),
                       jchunk("sections", {})]
        self.res, self.gap = 0, PAD
        self.blob = b""          # binary values of the main graph (imported parts, meshes); kept verbatim
        self.out_changed = True  # False for an opened notebook until the spec sets a new output
        self.sig_changed = True  # likewise for the set of inputs
        self.subs = {}        # custom blocks by display name: {k, func, names, types, out, defaults}
        self.new_chunks = []  # sfK chunks of custom blocks defined in this session
        self.cat, self.errors, self.notes, self.failed, self.suspects = {}, [], [], set(), []
        self.show = []  # top-level block ids to make visible in the viewport

    @classmethod
    def open(cls, path):
        path = Path(path)
        if not path.is_file():
            raise PilotError(f"{path} does not exist", "check the path")
        nb = cls(path)
        nb.res, nb.gap, nb.chunks = load(path, lambda t, n, size: n != "cache")  # cached results can be 100s of MB
        by = {c[1]: c for c in nb.chunks}
        nb.ver = json.loads(by["turhe"][3])["turver"]
        nb.fn, nb.leaves = read_fn(by["main"][3])
        nb.blob = read_blob(by["main"][3])
        nb.out_changed = nb.sig_changed = False
        nb.sections = json.loads(by["sections"][3]) if "sections" in by else {"decorations": [], "poles": [0]}
        for i, d in enumerate(nb.fn["def"].get("inputs", [])):
            t = d["type"]["type"] if isinstance(d["type"], dict) else d["type"]
            item = {"name": d["name"], "type": t, "desc": d.get("description", ""), "chunk": None, "value": None, "expr": "", "def": d}
            if f"inp{i}" in by:
                item["chunk"] = by[f"inp{i}"][3]
                fn, leaves = read_fn(item["chunk"])
                var = next((b for b in fn["code"] if b["id"] == fn.get("output")), None)
                src = var and var["inputs"] and var["inputs"][0]
                leaf = src and next((x for x in leaves if x["id"] == str(src["instanceId"])), None)
                if leaf:
                    item.update(value=leaf.get("value"), expr=src["meta"].get("expression", ""))
            nb.inputs.append(item)
        for c in nb.chunks:  # embedded custom blocks, so they can be called by name
            m = re.fullmatch(r"sf(\d+)", c[1])
            if not m:
                continue
            d = read_fn(c[3])[0]["def"]
            ins, defaults = d.get("inputs", []), {}
            for i in range(len(ins)):
                lv = read_fn(by[f"sf{m.group(1)}inp{i}"][3])[1] if f"sf{m.group(1)}inp{i}" in by else []
                if len(lv) == 1 and "value" in lv[0]:
                    defaults[str(i)] = {"type": lv[0]["type"], "value": lv[0]["value"], "units": (lv[0]["value"].get("units") if isinstance(lv[0]["value"], dict) else None)}
            typ = lambda t: t["type"] if isinstance(t, dict) else t
            nb.subs[d.get("displayname") or c[1]] = {"k": int(m.group(1)), "func": d["function"], "names": [i["name"] for i in ins],
                                                    "types": [typ(i["type"]) for i in ins], "out": typ(d.get("output") or ""), "defaults": defaults}
        return nb

    # ---- graph helpers -------------------------------------------------------------------
    @property
    def by_id(self):
        return {b["id"]: b for b in self.fn["code"]}

    @property
    def root(self):
        return next(b for b in self.fn["code"] if b["func"] == "core.group<any>" and (b.get("qual") == 2 or b["name"] == "root"))

    def top(self):
        return [s["instanceId"] for s in self.root["inputs"]]

    def section_of(self, index):
        poles, decs = self.sections.get("poles", [0]), self.sections.get("decorations", [])
        return next((decs[i]["name"] for i in range(len(decs)) if poles[i] <= index < poles[i + 1]), None)

    def where(self, block_id):
        """(section, top-level block name) that contains a block, for error messages."""
        owner = {s["instanceId"]: b["id"] for b in self.fn["code"] if b is not self.root for s in b["inputs"]}
        top, by = self.top(), self.by_id
        while block_id not in top and block_id in owner:
            block_id = owner[block_id]
        return (self.section_of(top.index(block_id)), by[block_id]["name"]) if block_id in top else (None, None)

    def find(self, name):
        """Top-level block by name."""
        by = self.by_id
        hits = [i for i in self.top() if by[i]["name"] == name]
        if len(hits) > 1:
            raise PilotError(f"{len(hits)} top-level blocks are named '{name}'", "rename one in nTop so names are unique")
        return hits[0] if hits else None

    def upstream(self, block_id):
        """Ids of every block that feeds this one, directly or not."""
        by, out, todo = self.by_id, set(), [block_id]
        while todo:
            for s in by[todo.pop()]["inputs"]:
                if s["instanceId"] in by and s["instanceId"] not in out:
                    out.add(s["instanceId"])
                    todo.append(s["instanceId"])
        return out

    def _subtree(self, block_id):
        """Blocks nested under a top-level block (not other top-level blocks)."""
        top, by, out, todo = set(self.top()), self.by_id, set(), [block_id]
        while todo:
            for s in by[todo.pop()]["inputs"]:
                i = s["instanceId"]
                if i in by and i not in top and i not in out:
                    out.add(i)
                    todo.append(i)
        return out

    def _drop(self, ids):
        self.fn["code"] = [b for b in self.fn["code"] if b["id"] not in ids]
        self.leaves = [x for x in self.leaves if int(x["id"]) not in ids]

    def _cut(self, i):
        """Take a top-level block and everything nested under it out of the notebook."""
        at = self.top().index(i)
        sub = self._subtree(i) | {i}
        del self.root["inputs"][at]
        self.sections["poles"] = [p - (p > at) for p in self.sections["poles"]]
        self._drop(sub)
        if self.fn.get("output") == i:
            self.fn["output"], self.out_changed = -1, True

    def run_copy(self, heavy=False):
        """What a headless run executes -> (notebook, names left out). Heavy blocks and exports, with whatever
        depends on them, are left out unless `heavy`; they are the user's to run in nTop. A heavy block the
        output needs stays. Manual Run Mode is cleared in the copy, so what stays is sure to build."""
        by, top = self.by_id, self.top()
        need = self.upstream(self.fn["output"]) | {self.fn["output"]} if self.fn.get("output") in by else set()
        parts = {t: self._subtree(t) | {t} for t in top}
        cut = set() if heavy else {t for t in top if t not in need and any(is_heavy(by[i]) or is_export(by[i]) for i in parts[t])}
        grew = True
        while grew:  # and every block fed by one that is left out
            more = {t for t in top if t not in cut and any(s["instanceId"] in cut for i in parts[t] for s in by[i]["inputs"])}
            grew, cut = bool(more), cut | more
        if not cut and not any(b.get("paust") for b in self.fn["code"]):
            return self, []
        nb = copy.copy(self)
        nb.fn, nb.leaves, nb.sections, nb.show = copy.deepcopy(self.fn), list(self.leaves), copy.deepcopy(self.sections), []
        names = [by[t]["name"] for t in top if t in cut]
        for t in cut:
            nb._cut(t)
        for b in nb.fn["code"]:
            if b.get("paust"):
                b["paust"] = 0
        return nb, names

    def _new_id(self):
        self._id = max([getattr(self, "_id", 0)] + [b["id"] for b in self.fn["code"]]) + 1
        return self._id

    def _add(self, name, func, type, inputs=(), **kw):
        b = block(self._new_id(), name, func, type, inputs, **kw)
        self.fn["code"].append(b)
        return b["id"]

    def clone(self, block_id, **change):
        """Copy a block with everything nested under it (references to inputs and top-level blocks are kept);
        returns the new id."""
        top, by = set(self.top()), self.by_id

        def go(i):
            b = copy.deepcopy(by[i])
            b["id"] = self._new_id()
            for s in b["inputs"]:
                if s["instanceId"] in by and s["instanceId"] not in top:
                    s["instanceId"] = go(s["instanceId"])["id"]
            self.fn["code"].append(b)
            leaf = next((x for x in self.leaves if x["id"] == str(i)), None)
            if leaf:
                self.leaves.append({**copy.deepcopy(leaf), "id": str(b["id"])})
            return b

        new = go(block_id)
        new.update(change)
        return new["id"]

    def _literal(self, type, value, units=None, default=False, expr=""):
        i = self._add(type, "", type, units=units, autoc=True)
        self.leaves.append({"id": str(i), "type": type, "value": value})
        return slot(i, default=default, expr=expr)

    # ---- reading -------------------------------------------------------------------------
    def input_info(self):
        out = []
        for it in self.inputs:
            d = {"name": it["name"], "type": it["type"]}
            v = it["value"]
            if isinstance(v, dict) and "val" in v:
                d["default"] = (it["expr"].strip() or show(v["val"], v.get("units"))) if it["type"] == "real" else v["val"]
            elif isinstance(v, dict) and "string" in v:
                d["default"] = v["string"]
            text, lo, hi = limits(it["desc"])
            if lo:
                d["min"], d["max"] = lo, hi
            if text:
                d["desc"] = text
            out.append(d)
        return out

    def _render(self, s, depth):
        prop = "".join(f".{p}" for p in s.get("propchain") or [])
        meta = s.get("meta") or {}
        if s.get("modelInputIdx", -1) >= 0 and s["modelInputIdx"] < len(self.inputs):
            return self.inputs[s["modelInputIdx"]]["name"] + prop
        b = self.by_id.get(s.get("instanceId"))
        if b is None or meta.get("is_default"):
            return "·"  # default
        if b["id"] in self.top():
            return b["name"] + prop
        if not b["func"]:
            v = next((x.get("value") for x in self.leaves if x["id"] == str(b["id"])), None)
            if (meta.get("expression") or "").strip():
                return meta["expression"].strip()
            if isinstance(v, dict):
                if "val" in v:
                    return show(v["val"], v.get("units")) if b["type"] == "real" else json.dumps(v["val"])
                return json.dumps(v.get("string", v.get("enum", v.get("id", "?"))))
            return f"<{b['type']}>"
        return self._call(b, depth) + prop

    def _call(self, b, depth):
        base = next((n for n, s in self.subs.items() if s["func"] == b["func"]), None) or parse_sig(b["func"])[0]
        if base == "core.list":
            return "[" + ", ".join(self._render(s, depth) for s in b["inputs"]) + "]"
        if depth <= 0:
            return f"{base}(…)"
        return f"{base}({', '.join(self._render(s, depth - 1) for s in b['inputs'])})"

    def line(self, block_id, depth):
        b = self.by_id[block_id]
        if b["func"].startswith("core.var") and b["inputs"]:
            body = self._render(b["inputs"][0], depth)
        elif not b["func"]:  # a bare literal placed at top level
            body = f"<{b['type']} literal>"
        else:
            body = self._call(b, depth)
        return f"{b['name']}: {b['type']} = {body}"

    def outline(self, section=None):
        top, decs, poles = self.top(), self.sections.get("decorations", []), self.sections.get("poles", [0])
        out = {"file": str(self.path), "ntop": ".".join(map(str, self.ver))}
        names = [d["name"] for d in decs]
        if section is not None:
            hit = [n for n in names if n == section or n.lower().startswith(str(section).lower())]
            if not hit:
                raise PilotError(f"no section '{section}'", f"sections: {names}")
            i = names.index(hit[0])
            out["section"] = hit[0]
            out["blocks"] = [self.line(b, 6) for b in top[poles[i]:poles[i + 1]]]
            return out
        out["inputs"] = [f"{d['name']}: {d['type']} = {d.get('default', '?')}"
                         + (f" [{d['min']} .. {d['max']}]" if "min" in d else "") for d in self.input_info()]
        out["sections"] = {n: [self.line(b, 1) for b in top[poles[i]:poles[i + 1]]] for i, n in enumerate(names)}
        loose = top[:poles[0]] + top[poles[-1]:]
        if loose:
            out["unsectioned"] = [self.line(b, 1) for b in loose]
        o = self.by_id.get(self.fn.get("output"))
        out["output"] = o["name"] if o else None
        if self.subs:
            out["custom_blocks"] = [f"{n}({', '.join(f'{a}:{t}' for a, t in zip(s['names'], s['types']))}) -> {s['out']}" for n, s in self.subs.items()]
        return out

    def inspect(self):
        o = self.by_id.get(self.fn.get("output"))
        poles = self.sections.get("poles", [0])
        return {"file": str(self.path), "ntop": ".".join(map(str, self.ver)), "inputs": self.input_info(),
                "output": {"name": o["name"], "type": o["type"]} if o else None,
                "sections": {d["name"]: poles[i + 1] - poles[i] for i, d in enumerate(self.sections.get("decorations", []))}}

    # ---- editing -------------------------------------------------------------------------
    def _ref(self, text, sec=None, blk=None):
        """'name' or 'name.property.path' -> (slot, type or None). A name that differs from exactly one real
        name only by case, spaces or underscores is accepted and noted; anything else is an error with candidates."""
        parts, by = str(text).split("."), self.by_id
        names = {it["name"]: ("in", i) for i, it in enumerate(self.inputs)}
        names.update({by[i]["name"]: ("top", i) for i in self.top() if by[i]["name"] not in names})
        for n in range(len(parts), 0, -1):
            name, prop = ".".join(parts[:n]).strip(), [int(p) if p.isdigit() else p.strip() for p in parts[n:]]
            if name in self.failed:
                raise Cascade(f"'{name}' failed earlier", "fix that first", sec, blk)
            near = [name] if name in names else [k for k in names if _loose(k) == _loose(name)]
            if len(near) != 1:
                continue
            if near[0] != name:
                self.notes.append(f"'{name}' read as '{near[0]}'")
            kind, i = names[near[0]]
            if kind == "top":
                self.find(near[0])  # raises when two blocks share the name
            type_ = self.inputs[i]["type"] if kind == "in" else by[i]["type"]
            if prop and isinstance(prop[0], str):
                prop[0] = self._prop(type_, prop[0], near[0], sec, blk)
            return (slot(inp=i, prop=prop) if kind == "in" else slot(i, prop=prop)), None if prop else type_
        close = difflib.get_close_matches(parts[0].strip(), list(names), 3, 0.5)
        fix = f"did you mean {close}? " if close else f"known names: {sorted(names)[:25]}. "
        raise PilotError(f"'{text}' is not an input or a named block", fix + "Define it earlier in the spec if it is new.", sec, blk)

    def _prop(self, type_, prop, owner, sec, blk):
        """Check a property against what this type really has (docs of the installed nTop plus names seen in
        notebooks). Types without a known list pass through to nTop's own check."""
        known = self.cat.get("props", {}).get(type_)
        if not known or prop in known:
            return prop
        near = [k for k in known if _loose(k) == _loose(prop)]
        if len(near) == 1:
            self.notes.append(f"property '{prop}' read as '{near[0]}'")
            return near[0]
        close = difflib.get_close_matches(prop.lower(), known, 3, 0.5)
        raise PilotError(f"'{owner}' ({type_}) has no property '{prop}'", f"use one of: {close or known[:15]}", sec, blk)

    def _expr(self, text, cat, owner, sec):
        """Compile 'a + 2*b' into math blocks; returns the slot of the result."""
        ops = {ast.Add: "add", ast.Sub: "subtract", ast.Mult: "multiply", ast.Div: "divide"}
        count = [0]

        def math_block(base, args):
            sig = next((s for s in overloads(cat, base) if parse_sig(s)[1] == ["real"] * len(args)), None)
            if sig is None:
                raise PilotError(f"no math block '{base}' taking {len(args)} scalars is known", "search_blocks for the block and use it directly", sec, owner)
            count[0] += 1
            return slot(self._add(f"_{owner}_{count[0]}", sig, "real", args))

        def go(n):
            if isinstance(n, ast.BinOp) and type(n.op) in ops:
                return math_block(ops[type(n.op)], [go(n.left), go(n.right)])
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
                if isinstance(n.operand, ast.Constant):
                    return go(ast.Constant(-n.operand.value))
                return math_block("multiply", [go(ast.Constant(-1)), go(n.operand)])
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
                return self._literal("real", _leaf_value("real", (float(n.value), {})), expr=str(n.value))
            if isinstance(n, (ast.Name, ast.Attribute)):
                return self._ref(ast.unparse(n), sec, owner)[0]
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
                return math_block(n.func.id, [go(a) for a in n.args])
            raise PilotError(f"cannot use '{ast.unparse(n)}' in an expression", "use + - * /, numbers, names and math block calls like sqrt(x)", sec, owner)

        try:
            tree = ast.parse(str(text), mode="eval").body
        except SyntaxError:
            if re.fullmatch(r"[\w .]+", str(text)):  # a plain reference whose property has spaces: props.center of gravity
                return self._ref(text, sec, owner)[0]
            raise PilotError(f"'{text}' is not a valid expression", "example: core_thk + 2*face_thk", sec, owner) from None
        return go(tree)

    def _value(self, v, want, cat, owner, sec, sig=None, i=0, strict=True):
        """One block input from the spec -> (slot, source type or None)."""
        label = f"input {i + 1} of '{owner}'"
        if v is None:
            e = cat["sigs"].get(sig, {})
            d = e.get("defaults", {}).get(str(i))
            if d:
                return self._literal(d["type"], d["value"], d.get("units"), default=True), want
            if i in e.get("opt", []):
                return slot(0, default=True), want
            raise PilotError(f"{label} ({want}) has no known default", "give it a value", sec, owner)
        if isinstance(v, bool):
            return self._literal("bool", _leaf_value("bool", v)), "bool"
        if isinstance(v, (int, float)):
            if want.endswith("_enum") and want != "unit_length_enum":
                return self._literal(want, _leaf_value(want, v)), want
            if strict:
                raise PilotError(f"{label} is the hard-coded number {v}", "make it a named input or derived parameter and reference that name", sec, owner)
            return self._literal("real", _leaf_value("real", (float(v), {})), expr=str(v)), "real"
        if isinstance(v, list):
            elem = re.fullmatch(r"list<(.*)>", want)
            elem = elem.group(1) if elem else "any"
            items = [self._value(x, elem, cat, owner, sec)[0] for x in v]
            return slot(self._add(f"_{owner}_list", f"core.list<{elem}>", f"list<{elem}>", items)), f"list<{elem}>"
        if isinstance(v, dict):
            if "text" in v:
                t = "file_path" if want == "file_path" else "text"
                return self._literal(t, _leaf_value(t, v["text"])), t
            if "expr" in v:
                return self._expr(v["expr"], cat, owner, sec), "real"
            if "block" in v:
                b = self._block(v, cat, f"_{owner}_{self._new_id()}", sec, owner)
                return slot(b), self.by_id[b]["type"]
            raise PilotError(f"{label}: unknown value {json.dumps(v)}", "use a name, true/false, an enum id, {text}, {expr} or {block,in}", sec, owner)
        if want == "unit_length_enum" and v in UNITS:
            return self._literal(want, {"id": v}), want
        labels = {lab.lower(): k for k, lab in cat["enums"].get(want, {}).items()}
        if str(v).lower() in labels:
            return self._literal(want, _leaf_value(want, labels[str(v).lower()])), want
        if re.match(r"\s*[-+]?\.?\d", str(v)):
            raise PilotError(f"{label} is the hard-coded value '{v}'", "make it a named input or derived parameter and reference that name", sec, owner)
        return self._ref(v, sec, owner)

    def _block(self, item, cat, name, sec, owner):
        """Build one function block from {'block': id or signature, 'in': [...] | {...}}; returns its id.
        `owner` is the named top-level block this belongs to, used in error messages."""
        want, args = item["block"], item.get("in", [])
        if want in self.failed:
            raise Cascade(f"custom block '{want}' failed earlier", "fix that first", sec, owner)
        want = self.subs[want]["func"] if want in self.subs else want
        base = parse_sig(want)[0]
        cands = [want] if "<" in want else overloads(cat, base)
        cands = [s for s in cands if s in cat["sigs"]]
        if "<" not in want:  # a deprecated version is used only when nothing current is known
            cands = [s for s in cands if not is_deprecated(cat, s)] or cands
        if not cands:
            ids = {parse_sig(k)[0] for k in cat["sigs"]}
            guess = difflib.get_close_matches(base, sorted(ids), 2, 0.6)  # a typo of a real block id
            near = [{"block": g, "sig": overloads(cat, g)[0], "inputs": describe(cat, overloads(cat, g)[0])} for g in guess]
            near += [{k: r[k] for k in ("block", "sig", "inputs")} for r in search(str(item["block"]).replace("_", " "), limit=3, pages=False) if r.get("sig")]
            raise PilotError(f"no exact signature is known for block '{item['block']}'",
                             "use a candidate's block id, or search_blocks; if it shows sig null, place the block once in nTop and rescan",
                             sec, owner, candidates=near)
        if isinstance(args, dict):  # by input name, needs the docs to know the names
            for s in cands:
                names = [n.lower() if n else None for n in self._names(cat, s)]
                if set(k.lower() for k in args) <= set(names):
                    low = {k.lower(): v for k, v in args.items()}
                    cands, args = [s], [low.get(n) for n in names]
                    break
            else:
                raise PilotError(f"input names {list(args)} do not match block '{base}'", f"use a list in signature order, or these names: {self._names(cat, cands[0])}", sec, owner)
        fit = [s for s in cands if len(parse_sig(s)[1]) == len(args)]
        if not fit:
            raise PilotError(f"block '{base}' does not take {len(args)} inputs", "give the inputs of one of the candidates, in order",
                             sec, owner, candidates=[{"sig": c, "inputs": [n or t for n, t in zip(self._names(cat, c), parse_sig(c)[1])]} for c in cands[:4]])
        conv = {tuple(c) for c in cat["conv"]}  # type conversions nTop itself was seen to accept
        mark = len(self.fn["code"]), len(self.leaves), getattr(self, "_id", 0), len(self.suspects)

        def attempt(sig):  # build the inputs against one overload, from a clean state
            del self.fn["code"][mark[0]:], self.leaves[mark[1]:], self.suspects[mark[3]:]
            self._id = mark[2]
            types = parse_sig(sig)[1]
            built = [self._value(a, t, cat, owner, sec, sig, i) for i, (a, t) in enumerate(zip(args, types))]
            return sum(2 if src == t else 1 if src is None or (src, t) in conv else 0 for (_, src), t in zip(built, types)), built

        best, err = None, None
        for sig in fit if len(fit) > 1 else []:  # several overloads: keep the best type match
            try:
                score = attempt(sig)[0]
            except PilotError as e:
                err = err or e
                continue
            if best is None or score > best[0]:
                best = (score, sig)
        if len(fit) > 1 and best is None:
            raise err
        sig = best[1] if best else fit[0]
        _, built = attempt(sig)
        for i, ((_, src), t) in enumerate(zip(built, parse_sig(sig)[1])):
            if src and src != t and (src, t) not in conv:
                self.suspects.append({"section": sec, "block": owner, "input": i + 1, "expected": t, "got": src})
        return self._add(name, sig, cat["sigs"][sig]["out"], [s for s, _ in built])

    def _names(self, cat, sig):
        sub = next((s for s in self.subs.values() if s["func"] == sig), None)
        return sub["names"] if sub else input_names(cat, sig)

    def _define(self, name, body, cat):
        """Embed a custom block: a small notebook of its own (inputs, items, output) stored as an sfK chunk."""
        where = f"custom block {name}"
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_ ]*", name):
            raise PilotError(f"custom block needs a purpose name, got {name!r}", "name it like rib_pair", where)
        if not isinstance(body, dict) or not body.get("output") or not body.get("items"):
            raise PilotError(f"custom block '{name}' needs inputs, items and output", "blocks: {name: {inputs:[...], items:[...], output:name}}", where)
        sub = Notebook(Path(name), self.ver)
        try:
            sub.apply({"inputs": body.get("inputs", []), "sections": {"1": body["items"]}, "output": body["output"]}, cat)
        except PilotError as e:
            raise PilotError.many([{**i, "section": where} for i in e.all]) from None
        sub.fn["def"]["description"] = body.get("desc", "")
        old = self.subs.get(name)
        k = old["k"] if old else max([s["k"] for s in self.subs.values()], default=-1) + 1
        func = sub._finish()
        mine = lambda c: re.fullmatch(rf"sf{k}(inp\d+|_metadata|_state)?", c[1])
        self.chunks = [c for c in self.chunks if not mine(c)]
        self.new_chunks = [c for c in self.new_chunks if not mine(c)]
        ch = sub._fn_chunks(f"sf{k}")
        self.new_chunks += ch[:1] + [jchunk(f"sf{k}_metadata", {"local": True, "time": int(time.time() * 1e6)})] + ch[1:]
        out = sub.by_id[sub.fn["output"]]["type"]
        for b in self.fn["code"]:  # existing callers follow a redefinition
            if old and b["func"] == old["func"]:
                b.update(func=func, type=out)
        self.subs[name] = {"k": k, "func": func, "names": [it["name"] for it in sub.inputs], "types": [it["type"] for it in sub.inputs], "out": out,
                           "defaults": {str(i): {"type": it["type"], "value": it["value"], "units": it["value"].get("units")} for i, it in enumerate(sub.inputs)}}

    def _section(self, key):
        """Index of a section, creating it in canonical order when missing."""
        key = str(key)
        name = next((s for s in SECTIONS if s == key or s.split(".")[0] == key.split(".")[0].strip()), key)
        decs, poles = self.sections.setdefault("decorations", []), self.sections.setdefault("poles", [0])
        names = [d["name"] for d in decs]
        if name in names:
            return names.index(name)
        at = len(decs)
        if name in SECTIONS:  # before the first later canonical section
            at = next((i for i, n in enumerate(names) if n in SECTIONS and SECTIONS.index(n) > SECTIONS.index(name)), len(decs))
        decs.insert(at, {"collapse": False, "description": "", "name": name})
        poles.insert(at + 1, poles[at])
        return at

    def _place(self, block_id, sec_index):
        ins, poles = self.root["inputs"], self.sections["poles"]
        top = self.top()
        if block_id in top:
            at = top.index(block_id)
            if poles[sec_index] <= at < poles[sec_index + 1]:
                return
            del ins[at]
            for j in range(len(poles)):
                poles[j] -= poles[j] > at
        ins.insert(poles[sec_index + 1], slot(block_id))
        for j in range(sec_index + 1, len(poles)):
            poles[j] += 1

    def _users(self, pred, skip=()):
        return sorted({self.where(b["id"])[1] or b["name"] for b in self.fn["code"]
                       if b is not self.root and b["id"] not in skip and any(pred(s) for s in b["inputs"])})

    def _set_input(self, spec):
        name = spec.get("name")
        if not name:
            raise PilotError("an input has no name", 'give every input a "name"', "Inputs")
        old = next((it for it in self.inputs if it["name"] == name), None)
        value, type_ = spec.get("value", None), spec.get("type")
        if value is None and old is None:
            raise PilotError(f"input '{name}' has no value", "give a nominal value, e.g. \"value\": \"60 mm\"", "Inputs", name)
        text, lo, hi = limits(old["desc"]) if old else ("", None, None)
        text, lo, hi = spec.get("desc", text), spec.get("min", lo), spec.get("max", hi)
        desc = f"{text} [min {lo}, max {hi}]".strip() if lo is not None and hi is not None else text
        if old is None and self.find(name) is not None:
            raise PilotError(f"'{name}' is already a block in this notebook", "pick another input name, or remove that block", "Inputs", name)
        if old is not None and value is None:  # only limits or description change
            old["desc"] = desc
            if old.get("def"):
                old["def"]["description"] = desc
            if old["chunk"] is None:
                return
            fn, leaves = read_fn(old["chunk"])
            fn["def"]["description"] = old["desc"]
            for b in fn["code"]:
                if b["id"] == fn["output"]:
                    b["meta"]["desc"] = old["desc"]
            old["chunk"] = write_fn(fn, leaves, read_blob(old["chunk"]))
            return
        if type_ is None:
            if isinstance(value, bool):
                type_ = "bool"
            else:
                try:
                    quantity(value)
                    type_ = "real"
                except PilotError:
                    raise PilotError(f"input '{name}': {value!r} is not a number with a known unit", f'use units from {list(UNITS)}, or add "type": "text" or "file_path"', "Inputs", name) from None
        if type_ not in ("real", "integer", "bool", "text", "file_path"):
            raise PilotError(f"input type '{type_}' is not supported", "use real, integer, bool, text or file_path", "Inputs", name)
        leaf = _leaf_value(type_, value)
        units = leaf.get("units") or None
        code = [block(100, "root", "core.group<any>", "group", [slot(101)], qual=2),
                block(101, name, f"core.var<{type_}>", type_, [slot(102, expr=str(value) if type_ == "real" else "")], units, desc=desc),
                block(102, type_, "", type_, units=units, autoc=True)]
        fn = {"code": code, "def": {**DEF, "displayname": name, "description": desc, "function": _ufn(),
                                    "output": {"default_type": type_, "type": type_}, "outputBaseUnits": units or {}},
              "dependencies": [], "fninf": None, "output": 101}
        item = {"name": name, "type": type_, "desc": desc, "value": leaf, "expr": str(value) if type_ == "real" else "",
                "chunk": write_fn(fn, [{"id": "102", "type": type_, "value": leaf}])}
        self.sig_changed = True
        if old is None:
            self.inputs.append(item)
        else:
            old.pop("def", None)  # redefined: nTop's stored metadata no longer applies
            old.update(item)

    def _remove(self, name):
        idx = next((i for i, it in enumerate(self.inputs) if it["name"] == name), None)
        if idx is not None:
            users = self._users(lambda s: s.get("modelInputIdx", -1) == idx)
            if users:
                raise PilotError(f"input '{name}' is still used by {users}", "rewire or remove those blocks in the same spec", "Inputs", name)
            del self.inputs[idx]
            self.sig_changed = True
            for b in self.fn["code"]:
                for s in b["inputs"]:
                    s["modelInputIdx"] -= s.get("modelInputIdx", -1) > idx
            return
        i = self.find(name)
        if i is None:
            raise PilotError(f"cannot remove '{name}': no such input or block", "check outline for the exact name")
        sub = self._subtree(i) | {i}
        sec = self.where(i)[0]
        users = self._users(lambda s: s["instanceId"] == i, skip=sub)
        if users:
            raise PilotError(f"'{name}' is still used by {users}", "rewire or remove those blocks in the same spec", sec, name)
        self._cut(i)

    def _attempt(self, name, fn):
        """Run one unit of a spec. A failure is recorded and its name marked, so later items that depend
        on it are skipped instead of reported again."""
        try:
            fn()
            return True
        except Cascade:
            pass
        except PilotError as e:
            self.errors += e.all
        if name:
            self.failed.add(name)
        return False

    def _item(self, item, si, sec, cat):
        """One named top-level variable of a section: a block, an expression or a constant."""
        name = item.get("name")
        if not name or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_ ]*", name):
            raise PilotError(f"block needs a purpose name, got {name!r}", "name it like wall_thickness", sec, str(name))
        if any(it["name"] == name for it in self.inputs):
            raise PilotError(f"'{name}' is already an input", "pick another name", sec, name)
        var = self.find(name)
        if var is None:
            var = self._add(name, "", "")
        else:
            self._drop(self._subtree(var))
        if "block" in item:
            inner = self._block(item, cat, "_" + name, sec, name)
            src, type_ = slot(inner, name=name), self.by_id[inner]["type"]
            ib = self.by_id[inner]  # Manual Run Mode: nTop builds it only when the user clicks
            ib["paust"] = int(bool(item.get("manual", is_heavy(ib))))
        elif "expr" in item:
            src, type_ = self._expr(item["expr"], cat, name, sec), "real"
        elif "value" in item:  # a named constant with units
            if sec != SECTIONS[0]:
                raise PilotError(f"'{name}' is a hard-coded value outside the Derived section", "make it an input, or move it to section 1", sec, name)
            v = item["value"]
            type_ = "bool" if isinstance(v, bool) else "real"
            lv = _leaf_value(type_, v)
            src = self._literal(type_, lv, lv.get("units"), expr=str(v) if type_ == "real" else "")
        else:
            raise PilotError(f"'{name}' needs one of block, expr or value", "see the apply tool description", sec, name)
        b = self.by_id[var]
        b.update(func=f"core.var<{type_}>", type=type_, inputs=[src], units={}, unitsKnown=True, autoc=False)
        b["meta"]["desc"] = item.get("desc", b["meta"].get("desc", ""))
        self._place(var, si)

    def _set_output(self, name):
        if name in self.failed:
            raise Cascade(f"'{name}' failed earlier", "fix that first")
        o = self.find(name)
        if o is None:
            raise PilotError(f"output '{name}' is not a named block", "use the name of a block in the spec", "Output", name)
        self.fn["output"], self.out_changed = o, True

    def apply(self, spec, cat):
        """Apply a whole spec to this in-memory notebook. Every problem is collected and raised together
        (PilotError.all); after a raise the notebook is inconsistent and must be discarded."""
        self.suspects, self.errors, self.notes, self.failed, self.cat = [], [], [], set(), cat
        self.created_from = max(b["id"] for b in self.fn["code"]) + 1  # blocks with ids from here on are this spec's
        changed = []
        unknown = set(spec) - {"inputs", "sections", "output", "remove", "blocks", "show"}
        if unknown:
            raise PilotError(f"unknown spec keys {sorted(unknown)}", "allowed: inputs, blocks, sections, output, remove, show")
        fresh = not self.top()
        if self.ver[0] < 5:
            raise PilotError(f"this notebook was saved by nTop {'.'.join(map(str, self.ver))}", "open and re-save it in your current nTop, then edit the re-saved file")
        for it in spec.get("inputs", []):
            if self._attempt(it.get("name"), lambda: self._set_input(it)):
                changed.append(it["name"])
        for name, body in spec.get("blocks", {}).items():
            if self._attempt(name, lambda: self._define(name, body, cat)):
                changed.append(f"block {name}")
        if self.subs:  # custom blocks are callable like catalog blocks
            cat = self.cat = {**cat, "sigs": {**cat["sigs"], **{s["func"]: {"ver": self.ver, "out": s["out"], "defaults": s["defaults"]} for s in self.subs.values()}}}
        for key, items in sorted(spec.get("sections", {}).items(), key=lambda kv: self._canon(kv[0])):
            if not items:
                continue  # never create an empty section
            si = self._section(key)
            sec = self.sections["decorations"][si]["name"]
            for item in items:
                if self._attempt(item.get("name"), lambda: self._item(item, si, sec, cat)):
                    changed.append(item["name"])
        for name in spec.get("remove", []):
            if self._attempt(None, lambda: self._remove(name)):
                changed.append(f"-{name}")
        if "output" in spec and self._attempt(None, lambda: self._set_output(spec["output"])):
            changed.append(f"output={spec['output']}")
        for name in spec.get("blocks", {}):
            if name in self.subs and name not in self.failed and not any(b["func"] == self.subs[name]["func"] for b in self.fn["code"]) and not self.errors:
                self.errors.append(PilotError(f"custom block '{name}' is never used", f'call it from a section item: {{"name": ..., "block": "{name}", "in": [...]}}', f"custom block {name}").info)
        for name in spec.get("show", []):
            self._attempt(None, lambda: self._show(name))
        if fresh and "show" not in spec and not self.errors:  # a new notebook never opens with an empty viewport
            by, conv = self.by_id, {tuple(c) for c in cat["conv"]}
            solid = [t for t in self.top() if (by[t]["type"] == "implicit" or (by[t]["type"], "implicit") in conv)
                     and (self.where(t)[0] or "") not in SECTIONS[4:]]
            self.show = solid[-1:]
        if self.show:
            changed.append("show=" + ",".join(self.by_id[i]["name"] for i in self.show))
        if self.errors:
            raise PilotError.many(self.errors)
        return changed

    def _show(self, name):
        if name in self.failed:
            raise Cascade(f"'{name}' failed earlier", "fix that first")
        i = self.find(name)
        if i is None:
            raise PilotError(f"cannot show '{name}': not a named block", "use the name of a top-level block", "show", name)
        self.show.append(i)

    @staticmethod
    def _canon(key):
        key = str(key)
        return next((i for i, s in enumerate(SECTIONS) if s == key or s.split(".")[0] == key.split(".")[0].strip()), len(SECTIONS))

    # ---- writing -------------------------------------------------------------------------
    def _finish(self):
        """Fill the parts of fn.def that follow from the graph; returns the function name."""
        if any(it["chunk"] is None for it in self.inputs):
            raise PilotError("this notebook has an input without a stored default", "open and re-save it in nTop first")
        fn, by = self.fn, self.by_id
        if any(a["id"] > b["id"] for a, b in zip(fn["code"], fn["code"][1:])):
            fn["code"].sort(key=lambda b: b["id"])  # nTop stores blocks sorted by id
        d = fn["def"]
        d["inputs"] = []
        for it in self.inputs:
            e = it.get("def")  # an untouched input keeps exactly what nTop stored
            if e is None:
                e = {"cardinality": "one", "description": it["desc"], "name": it["name"], "parameterization": 1,
                     "type": {"default_type": it["type"], "type": it["type"]}, "unitsMult": [0, 1]}
                units = isinstance(it["value"], dict) and it["value"].get("units")
                if units:
                    e["unitsReq"] = units
            d["inputs"].append(e)
        if self.sig_changed:  # the function name carries the input types, and a [version] to keep
            base, _, ver = parse_sig(d["function"])
            d["function"] = base + (f"<{','.join(it['type'] for it in self.inputs)}>" if self.inputs else "") + (f"[{'.'.join(map(str, ver))}]" if ver else "")
        o = by.get(fn.get("output"))
        if self.out_changed:
            d["output"] = {"default_type": o["type"], "type": o["type"]} if o else {"default_type": "", "type": ""}
        used = {s["k"] for s in self.subs.values() if any(b["func"] == s["func"] for b in fn["code"])}
        if used - set(fn.get("dependencies") or []):
            fn["dependencies"] = sorted(set(fn.get("dependencies") or []) | used)
        return d["function"]

    def _view(self, entries):
        for i in self.show:
            old = next((e for e in entries if e.get("id") == i and e.get("modelId", -1) == -1), None)
            if old:
                old["visible"] = True
            else:
                entries.append({**copy.deepcopy(VIEW), "id": i})
        return entries

    def _fn_chunks(self, name):
        inp = "inp" if name == "main" else name + "inp"
        return [["ntopfn", name, PAD, write_fn(self.fn, self.leaves, self.blob)]] + \
               [["ntopfn", f"{inp}{i}", PAD, it["chunk"]] for i, it in enumerate(self.inputs)]

    def to_bytes(self):
        self._finish()
        mine = self._fn_chunks("main")
        new = {"turhe": lambda c: [c if c[3] else ["JSON", "turhe", PAD, enc({"turver": self.ver})]],
               "main": lambda c: self.new_chunks + mine,  # nTop stores custom blocks ahead of main
               "cache": lambda c: [empty_cache()],  # results of the old graph would be stale
               "open": lambda c: [jchunk("open", [])],
               "sections": lambda c: [jchunk("sections", self.sections)]}
        # "view" (per-block display state, also for custom-block internals) is left exactly as nTop wrote it,
        # apart from the blocks the spec asked to show
        if self.show:
            new["view"] = lambda c: [jchunk("view", self._view(json.loads(c[3] or b"[]")))]
        out = []
        for c in self.chunks:
            if re.fullmatch(r"inp\d+", c[1]):
                continue
            out += new[c[1]](c) if c[1] in new else [c]
        return dump(self.res, self.gap, out)


def next_version(path):
    """param_box.ntop -> param_box_v2.ntop -> param_box_v3.ntop; never an existing file."""
    path = Path(path)
    m = re.fullmatch(r"(.*)_v(\d+)", path.stem)
    stem, n = (m.group(1), int(m.group(2))) if m else (path.stem, 1)
    while True:
        n += 1
        cand = path.with_name(f"{stem}_v{n}{path.suffix}")
        if not cand.exists():
            return cand

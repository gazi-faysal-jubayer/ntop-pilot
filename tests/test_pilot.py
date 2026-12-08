import struct

import pytest

from ntop_pilot import NTOPCL, SHIPPED, PilotError, catalog, runner, server
from ntop_pilot.container import dump, load
from ntop_pilot.mesh import mesh_check
from ntop_pilot.notebook import Notebook, next_version, quantity

_sig = lambda out, **defaults: {"ver": [5, 26, 2], "out": out, "defaults": defaults}
CAT = {  # the few signatures the tests need, as harvested from nTop 5.26.2 notebooks
    "ntop": [5, 26, 2], "conv": [["box", "implicit"], ["real", "real_field"]], "enums": {},
    "docs": {"shell": {"title": "Shell", "doc": "", "inputs": [["Body", "Implicit Body"], ["Thickness", "Scalar"]]}}, "link": {"shell": "shell"},
    "props": {"body_mass_props": ["mass", "principal frame", "volume"]}, "deprecated": {},
    "sigs": {
        "box<point,real,real,real>": _sig("box", **{"0": {"type": "point", "units": {"length": 1},
                                                           "value": [{"isFinite": True, "val": 0.0}] * 3}}),
        "mass_properties<implicit,real_field,real>[1.1.0]": _sig("body_mass_props", **{
            "2": {"type": "real", "units": {}, "value": {"isFinite": True, "units": {}, "val": 0.01}}}),
        **{f"{op}<real,real>": _sig("real") for op in ("add", "subtract", "multiply", "divide")},
        "shell<implicit,real>": _sig("implicit"), "shell<implicit,real_field>[5.24.0]": _sig("implicit"),
        "export_mesh<file_path,mesh,unit_length_enum>": _sig("mesh_file_data"),
        "implicit_to_mesh<implicit,real>": _sig("mesh"),
    },
}
SPEC = {
    "inputs": [{"name": "length", "value": "60 mm", "min": "40 mm", "max": "100 mm", "desc": "Box length"},
               {"name": "width", "value": "40 mm", "min": "20 mm", "max": "60 mm"},
               {"name": "height", "value": "20 mm", "min": "10 mm", "max": "40 mm"}],
    "sections": {
        "5": [{"name": "box_mass_props", "block": "mass_properties", "in": ["box_body", "density", None]},
              {"name": "box_volume", "expr": "box_mass_props.volume"}],
        "2": [{"name": "box_body", "block": "box", "in": [None, "length", "width", "height"]}],
        "1": [{"name": "half_sum", "expr": "(length + width) / 2"}, {"name": "density", "value": "1 kg/m^3"}],
    },
    "output": "box_volume",
}


@pytest.fixture
def cat(monkeypatch):
    monkeypatch.setattr(catalog, "get", lambda refresh=False: CAT)
    return CAT


def make(tmp_path, cat, spec=SPEC):
    nb = Notebook(tmp_path / "param_box.ntop")
    nb.apply(spec, cat)
    nb.path.write_bytes(nb.to_bytes())
    return Notebook.open(nb.path)


def test_quantity():
    assert quantity("60 mm") == (pytest.approx(0.06), {"length": 1})
    assert quantity("1 kg/m^3") == (1, {"mass": 1, "length": -3})
    assert quantity(0.3) == (0.3, {})
    with pytest.raises(PilotError):
        quantity("5 furlongs")


@pytest.mark.skipif(not (SHIPPED / "toolkits").is_dir(), reason="nTop toolkits not installed")
def test_container_round_trip_is_byte_exact():
    files = sorted((SHIPPED / "toolkits").rglob("*.ntop"))[:40]
    assert files
    for f in files:
        assert dump(*load(f)) == f.read_bytes(), f.name


def test_create_then_read_back(tmp_path, cat):
    nb = make(tmp_path, cat)
    info = nb.inspect()
    assert [i["name"] for i in info["inputs"]] == ["length", "width", "height"]
    assert info["inputs"][0] == {"name": "length", "type": "real", "default": "60 mm", "min": "40 mm", "max": "100 mm", "desc": "Box length"}
    assert info["output"] == {"name": "box_volume", "type": "real"}
    out = nb.outline()
    # canonical section order regardless of spec order, unused sections skipped
    assert list(out["sections"]) == ["1. Derived parameters", "2. Base geometry", "5. Checks"]
    assert out["sections"]["2. Base geometry"] == ["box_body: box = box(·, length, width, height)"]
    assert nb.outline("1")["blocks"][0] == "half_sum: real = divide(add(length, width), 2)"


def test_edit_keeps_wiring_and_versions_never_overwrite(tmp_path, cat):
    nb = make(tmp_path, cat)
    nb.apply({"inputs": [{"name": "wall", "value": "2 mm"}],
              "sections": {"1": [{"name": "half_sum", "expr": "length - 2*wall"}]}}, cat)
    v2 = next_version(nb.path)
    assert v2.name == "param_box_v2.ntop"
    v2.write_bytes(nb.to_bytes())
    assert next_version(v2).name == "param_box_v3.ntop" and next_version(nb.path).name == "param_box_v3.ntop"
    again = Notebook.open(v2)
    assert again.outline("1")["blocks"][0] == "half_sum: real = subtract(length, multiply(2, wall))"
    assert again.outline("5")["blocks"][1] == "box_volume: real = box_mass_props.volume"  # untouched blocks survive


@pytest.mark.parametrize("bad, word", [
    ({"sections": {"2": [{"name": "b", "block": "box", "in": [None, "length", 5, "height"]}]}}, "hard-coded"),
    ({"sections": {"2": [{"name": "b", "block": "box", "in": [None, "length", "5 mm", "height"]}]}}, "hard-coded"),
    ({"sections": {"2": [{"name": "b", "block": "box", "in": [None, "length", "nope", "height"]}]}}, "not an input"),
    ({"sections": {"2": [{"name": "b", "block": "sphere", "in": []}]}}, "no exact signature"),
    ({"sections": {"3": [{"name": "c", "value": "3 mm"}]}}, "outside the Derived"),
    ({"remove": ["box_body"]}, "still used"),
    ({"remove": ["length"]}, "still used"),
])
def test_apply_rejects_with_section_block_cause_fix(tmp_path, cat, bad, word):
    nb = make(tmp_path, cat)
    with pytest.raises(PilotError) as e:
        nb.apply(bad, cat)
    assert word in e.value.info["cause"] and e.value.info["fix"]
    assert "section" in e.value.info or "remove" in bad


def test_failed_apply_writes_nothing(tmp_path, cat):
    target = tmp_path / "new.ntop"
    bad = {"sections": {"2": [{"name": "b", "block": "box", "in": [None, "x", "y", "z"]}]}}
    with pytest.raises(PilotError):
        server.apply.__wrapped__(str(target), bad)
    assert not target.exists() and list(tmp_path.iterdir()) == []


CUSTOM = {
    "inputs": [{"name": "length", "value": "60 mm"}, {"name": "wall", "value": "2 mm"}, {"name": "gap", "value": "1 mm"}],
    "blocks": {"padded_cube": {"inputs": [{"name": "side", "value": "10 mm"}, {"name": "pad", "value": "1 mm"}],
                               "items": [{"name": "side_p", "expr": "side + 2*pad"},
                                         {"name": "body", "block": "box", "in": [None, "side_p", "side_p", "side_p"]}],
                               "output": "body"}},
    "sections": {"1": [{"name": "density", "value": "1 kg/m^3"}],
                 "2": [{"name": "outer", "block": "padded_cube", "in": ["length", "wall"]},
                       {"name": "inner", "block": "padded_cube", "in": {"side": "length", "pad": "gap"}}],
                 "5": [{"name": "outer_props", "block": "mass_properties", "in": ["outer", "density", None]},
                       {"name": "inner_props", "block": "mass_properties", "in": ["inner", "density", None]},
                       {"name": "gap_volume", "expr": "outer_props.volume - inner_props.volume"}]},
    "output": "gap_volume",
}


def test_custom_block_is_embedded_and_callable(tmp_path, cat):
    nb = make(tmp_path, cat, CUSTOM)
    out = nb.outline()
    assert out["custom_blocks"] == ["padded_cube(side:real, pad:real) -> box"]
    assert out["sections"]["2. Base geometry"] == ["outer: box = padded_cube(length, wall)", "inner: box = padded_cube(length, gap)"]
    names = [c[1] for c in load(nb.path)[2]]
    assert names[:5] == ["turhe", "sf0", "sf0_metadata", "sf0inp0", "sf0inp1"] and names[5] == "main"
    with pytest.raises(PilotError) as e:  # repeated logic must actually be used
        Notebook(tmp_path / "x.ntop").apply({"blocks": CUSTOM["blocks"]}, cat)
    assert "never used" in e.value.info["cause"]


@pytest.mark.skipif(not NTOPCL.exists(), reason="ntopcl not installed")
def test_live_custom_block_runs_in_ntop(tmp_path, cat):
    r = server.apply.__wrapped__(str(tmp_path / "custom.ntop"), CUSTOM)
    assert r["out"] == f"{64**3 - 62**3} mm^3"


def test_sweep_sets(tmp_path, cat):
    nb = make(tmp_path, cat, {**SPEC, "inputs": SPEC["inputs"] + [{"name": "out", "type": "file_path", "value": "C:/x/box.stl"}]})
    lim = runner.input_sets(nb, sweep="limits")
    assert [s["length"] for s in lim] == ["60 mm", "40 mm", "100 mm"]
    assert [s["out"] for s in lim] == ["C:/x/box_0.stl", "C:/x/box_1.stl", "C:/x/box_2.stl"]  # exports never collide
    assert len(runner.input_sets(nb, sweep={"length": ["50 mm", "70 mm"], "width": ["30 mm", "40 mm"]})) == 4
    with pytest.raises(PilotError):
        runner.input_sets(nb, {"lenght": "50 mm"})


def test_mesh_check(tmp_path):
    v = [(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]

    def stl(fs):
        body = b"".join(struct.pack("<12fH", 0, 0, 0, *v[a], *v[b], *v[c], 0) for a, b, c in fs)
        return b"\0" * 80 + struct.pack("<I", len(fs)) + body

    (tmp_path / "cube.stl").write_bytes(stl(faces))
    r = mesh_check(tmp_path / "cube.stl")
    assert r["watertight"] and r["volume"] == pytest.approx(1) and r["size"] == [1, 1, 1] and r["triangles"] == 12
    (tmp_path / "open.stl").write_bytes(stl(faces[:-1]))
    r = mesh_check(tmp_path / "open.stl")
    assert not r["watertight"] and r["open_edges"] == 3 and "volume" not in r
    v += [(x + 5, y, z) for x, y, z in v[:8]]  # a second cube that does not touch the first
    (tmp_path / "two.stl").write_bytes(stl(faces + [(a + 8, b + 8, c + 8) for a, b, c in faces]))
    assert mesh_check(tmp_path / "cube.stl")["parts"] == 1
    r = mesh_check(tmp_path / "two.stl")
    assert r["watertight"] and r["parts"] == 2  # closed, but not one object


def test_exports_never_overwrite(tmp_path, cat):
    out = (tmp_path / "stl" / "box.stl").as_posix()
    spec = {**SPEC, "inputs": SPEC["inputs"] + [{"name": "out", "type": "file_path", "value": out}],
            "sections": {**SPEC["sections"], "6": [{"name": "stl_export", "block": "export_mesh", "in": ["out", "box_body", "mm"]}]}}
    nb = make(tmp_path, cat, spec)
    assert runner.free_exports(nb, [{}]) == [{"out": out}] and (tmp_path / "stl").is_dir()  # the folder is made ready
    (tmp_path / "stl" / "box.stl").write_bytes(b"old")
    assert runner.free_exports(nb, [{}])[0]["out"].endswith("/box_v2.stl")
    two = runner.free_exports(nb, [{"length": "50 mm", "out": out}, {"length": "70 mm", "out": out}])
    assert [s["out"].rsplit("/", 1)[1] for s in two] == ["box_v2.stl", "box_v3.stl"] and list(two[0]) == ["length", "out"]
    assert (tmp_path / "stl" / "box.stl").read_bytes() == b"old"
    assert runner.free_exports(make(tmp_path, cat), [{"length": "50 mm"}]) == [{"length": "50 mm"}]  # no export block: untouched


@pytest.mark.skipif(not NTOPCL.exists(), reason="ntopcl not installed")
def test_live_build_and_run_in_ntop(tmp_path, cat):
    target = tmp_path / "param_box.ntop"
    r = server.apply.__wrapped__(str(target), SPEC, "limits")
    assert target.exists() and [x["out"] for x in r["runs"]] == ["48000 mm^3", "8000 mm^3", "240000 mm^3"]
    # a signature nTop does not know must fail loudly and leave no new version behind
    CAT["sigs"]["boxx<point,real,real,real>"] = CAT["sigs"]["box<point,real,real,real>"]
    bad = {"sections": {"2": [{"name": "box_body", "block": "boxx", "in": [None, "length", "width", "height"]}]}}
    r = server.apply.__wrapped__(str(target), bad)
    del CAT["sigs"]["boxx<point,real,real,real>"]
    assert r["written"] is False and r["errors"][0]["block"] == "box_body" and "Unknown block" in r["errors"][0]["cause"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["param_box.ntop"]


@pytest.mark.skipif(not SHIPPED.is_dir(), reason="nTop examples not installed")
def test_noop_edit_keeps_every_chunk_byte_identical(tmp_path):
    """Whatever apply does not touch must come back exactly: blocks, values, binary parts, inputs, custom blocks."""
    files = [f for f in sorted(SHIPPED.rglob("*.ntop")) if f.stat().st_size < 3_000_000]
    assert len(files) > 50
    skip = lambda t, n, size: n != "cache"
    for f in files:
        (tmp_path / "o.ntop").write_bytes(Notebook.open(f).to_bytes())
        a, b = load(f, skip)[2], load(tmp_path / "o.ntop", skip)[2]
        assert [c[1] for c in a] == [c[1] for c in b], f.name
        assert [c[1] for c, d in zip(a, b) if c[3] != d[3] and c[1] not in ("cache", "open")] == [], f.name


def test_input_cannot_shadow_a_block(tmp_path, cat):
    nb = make(tmp_path, cat)
    with pytest.raises(PilotError) as e:
        nb.apply({"inputs": [{"name": "box_body", "value": "1 mm"}]}, cat)
    assert "already a block" in e.value.info["cause"]


def test_type_error_from_ntop_is_located():
    # verbatim nTop 5.26.2 load error: it names neither section nor block
    msg = ("We were unable to load your file (made with version 5.26.2). If this error persists, please contact our support team. | "
           "Input 1 (Length) expected of type real, from function core.var<bool> (flag), but is of type bool (Bool).")
    suspects = [{"section": "2. Base geometry", "block": "box_body", "input": 2, "expected": "real", "got": "bool"}]
    e = server.locate_type_errors([{"cause": msg, "fix": "x"}], suspects)[0]
    assert (e["section"], e["block"]) == ("2. Base geometry", "box_body") and "expects real but got bool" in e["cause"]
    old = server.locate_type_errors([{"cause": "Input 1 expected of type real, but is bool", "fix": "x"}], suspects)[0]
    assert old["block"] == "box_body"


def test_sweep_errors_name_the_run_and_block(tmp_path, cat):
    nb = make(tmp_path, cat)
    d = runner.JOBS / "fakejob"
    d.mkdir(parents=True)
    (d / "meta.json").write_text('{"notebook": "x", "sets": [{}, {}, {}], "t0": 0, "exit": 72, "t1": 9}')
    log = ["07:57:27 [I]: Running iteration 0", "07:57:28 [I]: Running iteration 1",
           "07:57:28 [E]: _box_body: The value of input 'Length' is out of range.  Please provide a value that is greater than 0.",
           "07:57:28 [E]: Fatal error: box_volume: Output block is unbuilt"]
    (d / "log.txt").write_text("\n".join(log))
    st = runner.status("fakejob", nb)
    assert st["state"] == "failed" and len(st["errors"]) == 1  # the secondary "unbuilt" line is dropped
    e = st["errors"][0]
    assert (e["run"], e["section"], e["block"]) == (1, "2. Base geometry", "box_body") and "min/max" in e["fix"]


def test_every_spec_problem_comes_back_at_once(tmp_path, cat):
    bad = {**SPEC, "sections": {
        "1": [{"name": "density", "value": "1 kg/m^3"}],
        "2": [{"name": "box_body", "block": "boxx", "in": [None, "length", "width", "height"]},   # typo of a block id
              {"name": "slab", "block": "box", "in": ["length"]}],                                 # wrong input count
        "3": [{"name": "grown", "expr": "lenght + 1"}],                                           # unknown name
        "5": [{"name": "box_mass_props", "block": "mass_properties", "in": ["box_body", "density", None]},  # depends on box_body
              {"name": "box_volume", "expr": "box_mass_props.volume"}]}}
    with pytest.raises(PilotError) as e:
        Notebook(tmp_path / "x.ntop").apply(bad, cat)
    errs = e.value.all
    assert [x["block"] for x in errs] == ["box_body", "slab", "grown"]  # the two that depend on box_body are not repeated
    assert errs[0]["candidates"][0]["sig"] == "box<point,real,real,real>"
    assert errs[1]["candidates"][0]["sig"] == "box<point,real,real,real>"
    assert "length" in errs[2]["fix"]


def test_unambiguous_near_miss_names_are_accepted_and_noted(tmp_path, cat):
    spec = {**SPEC, "sections": {**SPEC["sections"],
            "2": [{"name": "box_body", "block": "box", "in": [None, "Length", "width", "height"]}],
            "5": [{"name": "box_mass_props", "block": "mass_properties", "in": ["box body", "density", None]},
                  {"name": "box_volume", "expr": "box_mass_props.Volume"}]}}
    nb = Notebook(tmp_path / "x.ntop")
    nb.apply(spec, cat)
    assert nb.notes == ["'Length' read as 'length'", "'box body' read as 'box_body'", "property 'Volume' read as 'volume'"]
    with pytest.raises(PilotError) as e:  # a property that does not exist is never guessed
        Notebook(tmp_path / "y.ntop").apply({**SPEC, "sections": {**SPEC["sections"], "5": [
            SPEC["sections"]["5"][0], {"name": "box_volume", "expr": "box_mass_props.weight"}]}}, cat)
    assert "no property 'weight'" in e.value.info["cause"] and "volume" in e.value.info["fix"]


def test_warnings_are_located_and_deprecations_remembered(tmp_path, cat, monkeypatch):
    monkeypatch.setattr(catalog, "DEPRECATED", tmp_path / "deprecated.json")
    monkeypatch.setitem(CAT, "deprecated", {})
    assert catalog.overloads(CAT, "shell")[0] == "shell<implicit,real>"  # nothing known against it yet
    nb = make(tmp_path, cat, {**SPEC, "sections": {**SPEC["sections"], "3": [{"name": "hollow", "block": "shell<implicit,real>", "in": ["box_body", "length"]}]}})
    d = runner.JOBS / "warnjob"
    d.mkdir(parents=True)
    (d / "meta.json").write_text('{"notebook": "x", "sets": [{}], "t0": 0, "exit": 0, "t1": 9}')
    line = "07:40:37 [W]: Shell: Shell 1.0.0 is deprecated. Update to Shell 5.24.0 for spatially varying and negative thickness."
    (d / "log.txt").write_text(line + "\n" + line)  # verbatim nTop 5.26.2 output, twice
    w = runner.warnings("warnjob", nb)
    assert len(w) == 1 and (w[0]["section"], w[0]["block"], w[0]["deprecated"], w[0]["update_to"]) == ("3. Features", "hollow", "shell", "5.24.0")
    assert CAT["deprecated"] == {"shell": {"version": "1.0.0", "update_to": "5.24.0"}}
    assert catalog.is_deprecated(CAT, "shell<implicit,real>") and not catalog.is_deprecated(CAT, "shell<implicit,real_field>[5.24.0]")
    assert catalog.overloads(CAT, "shell")[0] == "shell<implicit,real_field>[5.24.0]"  # current version now ranks first


def test_sweep_survives_a_failed_run(tmp_path, cat, monkeypatch):
    nb = make(tmp_path, cat)
    calls = []

    def fake_start(nb_, sets, fresh=False, notebook=None, heavy=False):
        calls.append([s["length"] for s in sets])
        return f"job{len(calls)}"

    def fake_status(job, nb_=None):
        if job == "job1":  # ntopcl: the middle run fails, so the whole sweep returns nothing
            return {"job": job, "state": "failed", "errors": [{"block": "box_body", "cause": "out of range", "fix": "x", "run": 1}]}
        return {"job": job, "state": "done", "runs": [{"in": {"length": "60 mm"}, "out": "1"}, {"in": {"length": "80 mm"}, "out": "2"}]}

    monkeypatch.setattr(runner, "start", fake_start)
    monkeypatch.setattr(runner, "wait", lambda job, seconds: True)
    monkeypatch.setattr(runner, "status", fake_status)
    job, done, st = runner.execute(nb, [{"length": "60 mm"}, {"length": "-5 mm"}, {"length": "80 mm"}])
    assert calls == [["60 mm", "-5 mm", "80 mm"], ["60 mm", "80 mm"]]  # one rerun, without the bad run
    assert len(st["runs"]) == 2 and st["failed_runs"][0]["run"] == 1 and "rerun" in st["notes"][0]


HEAVY = {**SPEC, "inputs": SPEC["inputs"] + [{"name": "tol", "value": "0.1 mm"}, {"name": "out", "type": "file_path", "value": "C:/x/box.stl"}],
         "sections": {**SPEC["sections"], "6": [{"name": "box_mesh", "block": "implicit_to_mesh", "in": ["box_body", "tol"]},
                                                {"name": "stl_export", "block": "export_mesh", "in": ["out", "box_mesh", "mm"]}]}}


def test_heavy_blocks_are_manual_and_left_out_of_runs(tmp_path, cat):
    nb = make(tmp_path, cat, HEAVY)
    flag = {b["name"]: b["paust"] for b in nb.fn["code"] if b["name"].startswith("_")}
    assert flag["_box_mesh"] == 1 and flag["_stl_export"] == 0 and flag["_box_body"] == 0  # exports wait for a click anyway
    lite, left = nb.run_copy()
    assert left == ["box_mesh", "stl_export"]  # the export goes too: it depends on the mesh
    names = {b["name"] for b in lite.fn["code"]}
    assert "box_mesh" not in names and "_stl_export" not in names and "box_volume" in names
    assert nb.find("box_mesh") is not None  # the notebook itself is untouched
    assert Notebook.open(nb.path).run_copy(heavy=True)[1] == [] and not any(b["paust"] for b in nb.run_copy(heavy=True)[0].fn["code"])
    assert make(tmp_path, cat).run_copy()[1] == []  # nothing heavy: the file itself is run
    # a heavy block the output needs still runs, with Manual Run Mode cleared in the copy
    need = make(tmp_path, cat, {**HEAVY, "output": "box_mesh"})
    lite, left = need.run_copy()
    assert left == ["stl_export"] and not any(b["paust"] for b in lite.fn["code"])
    off = make(tmp_path, cat, {**HEAVY, "sections": {**SPEC["sections"], "6": [{"name": "box_mesh", "block": "implicit_to_mesh", "in": ["box_body", "tol"], "manual": False}]}})
    assert not any(b["paust"] for b in off.fn["code"])


def test_show_makes_blocks_visible(tmp_path, cat):
    import json
    view = lambda nb: {e["id"]: e["visible"] for e in json.loads(next(c[3] for c in nb.chunks if c[1] == "view"))}
    nb = make(tmp_path, cat)
    assert view(nb) == {nb.find("box_body"): True}  # a new notebook shows its last geometry block
    nb.apply({"show": ["box_volume"]}, cat)
    again = Notebook.open(tmp_path / "param_box.ntop")
    again.apply({"show": ["box_volume"]}, cat)
    (tmp_path / "v2.ntop").write_bytes(again.to_bytes())
    assert view(Notebook.open(tmp_path / "v2.ntop")) == {nb.find("box_body"): True, nb.find("box_volume"): True}
    with pytest.raises(PilotError):
        Notebook.open(tmp_path / "param_box.ntop").apply({"show": ["nope"]}, cat)

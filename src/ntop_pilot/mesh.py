"""mesh_check: bounding box, volume and watertightness of an STL or OBJ file."""
from pathlib import Path

import numpy as np

from . import PilotError


def _stl(data):
    n = int.from_bytes(data[80:84], "little") if len(data) >= 84 else -1
    if len(data) == 84 + 50 * n:  # binary; ASCII files never satisfy this size rule
        rec = np.frombuffer(data, np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), n, 84)
        tris = rec["v"].astype(np.float64)
    else:
        rows = [line.split()[1:4] for line in data.decode("ascii", "replace").splitlines() if line.lstrip().startswith("vertex")]
        tris = np.array(rows, dtype=np.float64).reshape(-1, 3, 3)
    verts, idx = np.unique(tris.reshape(-1, 3), axis=0, return_inverse=True)  # weld identical corners
    return verts, idx.reshape(-1, 3)


def _obj(data):
    verts, faces = [], []
    for line in data.decode("utf-8", "replace").splitlines():
        p = line.split()
        if p[:1] == ["v"]:
            verts.append(p[1:4])
        elif p[:1] == ["f"]:
            f = [int(x.split("/")[0]) for x in p[1:]]
            f = [i - 1 if i > 0 else len(verts) + i for i in f]
            faces += [[f[0], f[i], f[i + 1]] for i in range(1, len(f) - 1)]  # fan-triangulate polygons
    return np.array(verts, dtype=np.float64).reshape(-1, 3), np.array(faces, dtype=np.int64).reshape(-1, 3)


def _parts(f, n):
    """Separate bodies = connected components over shared vertices (min-label hooking + pointer jumping)."""
    lab, idx = np.arange(n), f.ravel()
    while True:
        low = np.repeat(lab[f].min(axis=1), 3)
        new = lab.copy()
        np.minimum.at(new, idx, low)
        np.minimum.at(new, lab[idx], low)  # hook the old labels too, so whole groups merge per round
        while not np.array_equal(new, new[new]):
            new = new[new]
        if np.array_equal(new, lab):
            return int(len(np.unique(lab[idx])))
        lab = new


def mesh_check(path):
    path = Path(path)
    if not path.is_file():
        raise PilotError(f"{path} does not exist", "check the export path of the run")
    kind = path.suffix.lower()
    if kind not in (".stl", ".obj"):
        raise PilotError(f"{kind or 'this'} format is not supported", "export STL or OBJ")
    v, f = (_stl if kind == ".stl" else _obj)(path.read_bytes())
    if not len(f):
        raise PilotError("the mesh has no triangles", "check the export block and its inputs")
    t = v[f]
    # every edge of a closed, consistently wound mesh appears once in each direction
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    fwd, n_fwd = np.unique(e, axis=0, return_counts=True)
    und, n_und = np.unique(np.sort(e, axis=1), axis=0, return_counts=True)
    closed = bool((n_und == 2).all())
    oriented = closed and bool((n_fwd == 1).all())
    vol = float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6)
    area = float(np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2)
    lo, hi = v[np.unique(f)].min(0), v[np.unique(f)].max(0)
    r = lambda a: [round(float(x), 6) for x in a]
    out = {"file": str(path), "triangles": int(len(f)), "watertight": oriented, "parts": _parts(f, len(v)), "bbox_min": r(lo), "bbox_max": r(hi),
           "size": r(hi - lo), "area": round(area, 6), "units": "as exported (file units)"}
    if oriented:
        out["volume"] = round(abs(vol), 6)
    else:
        out["open_edges"] = int((n_und == 1).sum())
        out["note"] = "volume omitted: mesh is not closed" if not closed else "volume omitted: inconsistent triangle winding"
    return out

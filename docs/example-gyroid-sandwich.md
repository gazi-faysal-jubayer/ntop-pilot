# Example: gyroid sandwich specimen

Part of [ntop-pilot](../README.md). A flexural test specimen, 130 × 24 × 9.2 mm: two 0.6 mm face
sheets around an 8 mm walled-gyroid core, exported at three relative densities. Every number below
came from nTop 5.26.2 through the tools.

## Blocks: what a written guide said, and what nTop has

The design started from a click-by-click guide. Several of its blocks are not what the installed
nTop offers; `search_blocks` gave the real ones.

| The guide said | What `search_blocks` returned |
|---|---|
| A scalar block per dimension, made a variable | Notebook inputs with units, so `ntopcl` can drive them |
| Box with a Frame input | `box<point,real,real,real>`: centre point, no frame |
| One Walled TPMS block with type, cell size, wall thickness and frame | Last seen in 3.21 notebooks. Current: Walled TPMS Unit Cell + Rectangular Cell Map + Periodic Lattice |
| Mass Properties from Body, then Get Volume | Mass Properties (Body, Density, Relative error), read `.volume` |
| Simplify Mesh by Tolerance | Not in the catalog; Mesh from Implicit Body has a Simplify input |

## Step 1: build and check, without export

Export comes last, because every run executes every block, meshing included.

```json
{
  "inputs": [
    {"name": "Length", "value": "130 mm", "min": "100 mm", "max": "160 mm"},
    {"name": "Width", "value": "24 mm", "min": "20 mm", "max": "30 mm"},
    {"name": "Face_Thk", "value": "0.6 mm", "min": "0.4 mm", "max": "1 mm"},
    {"name": "Core_Thk", "value": "8 mm", "min": "6 mm", "max": "10 mm"},
    {"name": "Cell_Size", "value": "8 mm", "min": "6 mm", "max": "10 mm"},
    {"name": "Target_RD", "value": "0.48", "min": "0.42", "max": "0.54"},
    {"name": "Calib_Factor", "value": "3.1", "min": "2.5", "max": "3.6"},
    {"name": "Overlap", "value": "0.2 mm", "min": "0.1 mm", "max": "0.3 mm"},
    {"name": "Shift_X", "value": "0 mm", "min": "-4 mm", "max": "4 mm"},
    {"name": "Mesh_Tol", "value": "0.02 mm", "min": "0.02 mm", "max": "0.05 mm"},
    {"name": "Vol_Rel_Err", "value": "0.002", "min": "0.001", "max": "0.01"}
  ],
  "sections": {
    "1": [
      {"name": "Total_Thk", "expr": "Core_Thk + 2*Face_Thk"},
      {"name": "Wall_Thk", "expr": "Target_RD*Cell_Size/Calib_Factor"},
      {"name": "Domain_Thk", "expr": "Core_Thk + 2*Overlap"},
      {"name": "Core_Volume", "expr": "Length*Width*Core_Thk"},
      {"name": "Unit_Density", "value": "1 kg/m^3"},
      {"name": "Cell_Vector", "block": "vector", "in": ["Cell_Size", "Cell_Size", "Cell_Size"]},
      {"name": "Lattice_Frame", "block": "frame", "in": [{"block": "point", "in": ["Shift_X", null, null]}, null, null]}
    ],
    "2": [
      {"name": "Outer_Box", "block": "box", "in": [null, "Length", "Width", "Total_Thk"]},
      {"name": "Core_Box", "block": "box", "in": [null, "Length", "Width", "Core_Thk"]},
      {"name": "Core_Domain", "block": "box", "in": [null, "Length", "Width", "Domain_Thk"]},
      {"name": "Face_Sheets", "block": "boolean_subtract", "in": [null, null, "Outer_Box", ["Core_Box"]]}
    ],
    "4": [
      {"name": "Gyroid_Cell", "block": "tpms_unit_cell_1", "in": ["Gyroid", null, true]},
      {"name": "Cell_Map", "block": "rectangular_cell_map", "in": ["Core_Domain", "Cell_Vector", "Lattice_Frame"]},
      {"name": "Gyroid_Lattice", "block": "periodic_lattice_body", "in": ["Gyroid_Cell", "Cell_Map", "Wall_Thk"]},
      {"name": "Gyroid_Core", "block": "boolean_intersect", "in": [null, null, ["Gyroid_Lattice", "Core_Domain"]]},
      {"name": "Specimen", "block": "boolean_union", "in": [null, null, ["Face_Sheets", "Gyroid_Core"]]}
    ],
    "5": [
      {"name": "Core_Only", "block": "boolean_intersect", "in": [null, null, ["Gyroid_Core", "Core_Box"]]},
      {"name": "Core_MassProp", "block": "mass_properties", "in": ["Core_Only", "Unit_Density", "Vol_Rel_Err"]},
      {"name": "Actual_RD", "expr": "Core_MassProp.volume / Core_Volume"}
    ]
  },
  "output": "Actual_RD"
}
```

`apply(notebook, spec, run="limits")` compiled this in 0.13 s, and nTop built it on the first try:
nominal, all-minimum and all-maximum in one process, 70 s in total, no warnings.

Two details that matter:

- `Gyroid_Core` cuts the lattice back to `Core_Domain`. The cell map covers the volume with whole
  cells, and `Actual_RD` would not notice an overhang because it is measured inside `Core_Box`.
- Nominal `Actual_RD` was 0.463 for a target of 0.48. That it is close, not half or double,
  confirms the lattice thickness input is the full wall.

## Step 2: calibrate

`Target_RD = Calib_Factor × Wall_Thk ÷ Cell_Size` is only roughly linear, so the factor is tuned
with two sweeps (`run` with a list of input sets, one nTop process each, under a minute):

1. All three targets with one factor, `3.1 × 0.463 ÷ 0.48 = 2.990`: results 0.4225, 0.4788, 0.5335.
   The highest density misses by more than the ±0.005 the design allows, so one factor is not enough.
2. One factor per target, each scaled by its own `actual ÷ target`:

| Target_RD | Calib_Factor | Wall_Thk | Actual_RD | Error |
|---|---|---|---|---|
| 0.42 | 3.008 | 1.117 mm | 0.42025 | +0.06 % |
| 0.48 | 2.983 | 1.287 mm | 0.47991 | −0.02 % |
| 0.54 | 2.954 | 1.462 mm | 0.53944 | −0.10 % |

The volume is measured to a relative error of 0.002 (`Vol_Rel_Err`), which is larger than the
remaining errors.

## Step 3: pick the mesh settings by measuring

The guide asked for a 0.02 mm mesh tolerance. A first attempt at that never finished: it was stopped
after 17 minutes and 3 GB. So the settings were measured on a small sample instead (a few unit cells,
with the mesh's `face count` as the notebook output). Times are headless on a 6-core PC.

| Sample: 4 cells, approximate thickness | Triangles | Mesh time |
|---|---|---|
| 0.2 mm | 531 k | 0.3 s |
| 0.2 mm, Simplify | 53 k | 8.7 s |
| 0.1 mm | 2.13 M | 1.5 s |
| 0.1 mm, Simplify | 213 k | 36 s |
| 0.05 mm | 8.55 M | 6.5 s |
| 0.05 mm, Simplify | 855 k | 164 s |

What the numbers say:

- Triangles grow four times each time the tolerance is halved. Scaled to the part (about 20 times
  the sample), 0.02 mm would be around a billion triangles, which explains the first attempt.
- Simplify gives about ten times fewer triangles for about 25 times the meshing time.
- The bigger cost is the unit cell's **Exact thickness**: one cell at 0.2 mm took 9.7 s with it on and
  0.09 s with it off. Turning it off is not free, though: at the same `Wall_Thk` the relative
  density dropped from 0.480 to 0.313, so the real wall is much thinner than the number says.
  Recalibrated, the density is right again, but `Wall_Thk` is then only a tuning value.

Chosen: Exact thickness stays on, so `Wall_Thk` is the real wall. `Mesh_Tol` is an input with
default 0.3 mm and Simplify on, which the sample predicts at roughly half a million triangles for
the part. That prediction is an extrapolation and was not run.

## Step 4: add the mesh and export, for you to run

A second `apply` on the same notebook saves a new version and leaves the first file as it was:

```json
{
  "inputs": [
    {"name": "Calib_Factor", "value": "2.983"},
    {"name": "Mesh_Tol", "value": "0.3 mm", "min": "0.05 mm", "max": "0.5 mm"},
    {"name": "Simplify", "value": true},
    {"name": "Stl_Path", "type": "file_path", "value": "D:/work/stl/Gyroid_RD48.stl"}
  ],
  "sections": {
    "6": [
      {"name": "Specimen_Mesh", "block": "implicit_to_mesh", "in": ["Specimen", "Mesh_Tol", null, null, "Simplify"]},
      {"name": "Stl_Export", "block": "export_mesh", "in": ["Stl_Path", "Specimen_Mesh", "mm"]}
    ]
  },
  "show": ["Specimen"]
}
```

The result lists `"manual": ["Specimen_Mesh", "Stl_Export"]`: neither was run. In the written
notebook `Specimen_Mesh` is in Manual Run Mode and `Specimen` is visible. A headless run of all
three densities still takes 44 s, because the mesh and export are not part of it.

To get the three STL files, in nTop: set `Target_RD` and its `Calib_Factor`, set `Stl_Path`, run
`Specimen_Mesh`, then run `Stl_Export`. Afterwards `mesh_check(file)` should report size
130 × 24 × 9.2 mm, `watertight: true` and `parts: 1`.

**Confirmed in the nTop window:** the notebook opens with `Specimen` visible, and `Specimen_Mesh`
shows the pause icon and does not start by itself.

**Not verified here:** the meshing time and triangle count of the full part, and the STL checks.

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

## Step 3: add export, then write the files

A second `apply` on the same notebook saves `_v2` and leaves the first file as it was:

```json
{
  "inputs": [
    {"name": "Calib_Factor", "value": "2.983"},
    {"name": "Stl_Path", "type": "file_path", "value": "D:/work/stl/Gyroid_RD48.stl"}
  ],
  "sections": {
    "6": [
      {"name": "Specimen_Mesh", "block": "implicit_to_mesh", "in": ["Specimen", "Mesh_Tol", null, null, null]},
      {"name": "Stl_Export", "block": "export_mesh", "in": ["Stl_Path", "Specimen_Mesh", "mm"]}
    ]
  }
}
```

The other two densities are one `run` with explicit sets:

```json
[
  {"Target_RD": "0.42", "Calib_Factor": "3.008", "Stl_Path": "D:/work/stl/Gyroid_RD42.stl"},
  {"Target_RD": "0.54", "Calib_Factor": "2.954", "Stl_Path": "D:/work/stl/Gyroid_RD54.stl"}
]
```

## Step 4: check the files

`mesh_check(file)` on each STL should report size 130 × 24 × 9.2 mm, `watertight: true` and
`parts: 1` (the core fused to both face sheets).

**Status: not measured yet.** `apply` saved the `_v2` notebook after nTop loaded and built the
geometry, then returned a job id for the export. Meshing this lattice at 0.02 mm tolerance was
still running after 17 minutes when this page was written, so the STL numbers are not in yet.

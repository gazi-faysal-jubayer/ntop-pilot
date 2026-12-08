# Internals

Part of [ntop-pilot](../README.md).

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

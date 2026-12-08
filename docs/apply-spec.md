# The apply spec

Part of [ntop-pilot](../README.md). One spec creates or edits a notebook in a single all-or-nothing call.

```json
{
  "inputs": [
    {"name": "length", "value": "60 mm", "min": "40 mm", "max": "100 mm", "desc": "Box length"},
    {"name": "out_path", "type": "file_path", "value": "D:/out/box.stl"}
  ],
  "blocks": {
    "padded_box": {
      "inputs": [{"name": "side", "value": "10 mm"}, {"name": "pad", "value": "1 mm"}],
      "items": [{"name": "side_p", "expr": "side + 2*pad"},
                {"name": "body", "block": "box", "in": [null, "side_p", "side_p", "side_p"]}],
      "output": "body"
    }
  },
  "sections": {
    "1": [{"name": "half_length", "expr": "length / 2"}, {"name": "density", "value": "1 kg/m^3"}],
    "2": [{"name": "body", "block": "padded_box", "in": ["length", "half_length"]}],
    "5": [{"name": "props", "block": "mass_properties", "in": ["body", "density", null]},
          {"name": "volume", "expr": "props.volume"}]
  },
  "output": "volume",
  "remove": ["old_block"]
}
```

- **inputs** are real notebook inputs, so `ntopcl` can drive them. Types: `real` (with units),
  `integer`, `bool`, `text`, `file_path`. `min`/`max` are stored in the input description as
  `[min 40 mm, max 100 mm]`, because the file format has no field for them.
- **sections** `"1"` to `"6"` are Derived parameters, Base geometry, Features, Shell / lattice /
  field-driven design, Checks, Export. They are created in that order and only when used.
- An **item** is a named top-level variable: `block` (a catalog block or a custom block),
  `expr` (compiled to add/subtract/multiply/divide blocks), or `value` (a named constant,
  section 1 only).
- An **input value** is a name, `name.property`, `null` for the block default, `true`/`false`,
  an enum id or label, a list, a nested `{block, in}`, `{expr}`, or `{text}`.
- **blocks** defines custom blocks for logic used more than once. Each is embedded in the
  notebook and called by name.
- **output** is the notebook output. **remove** deletes inputs or blocks that nothing uses.
- **show** lists blocks to make visible in the viewport. A new notebook shows its last geometry block.
- **manual** on an item (`true`/`false`) sets nTop's Manual Run Mode for that block. Meshing, FE,
  analysis and optimisation blocks get it by default; see [Behaviour](behaviour.md#heavy-work-is-yours-to-run).
- Re-using an existing name redefines that block and keeps everything wired to it.

Rules `apply` enforces: no number may be typed into a block input (make it an input or a derived
parameter), names must be unique, a custom block must be used, a block still in use cannot be
removed, and a property must exist on its type.

`run: "limits"` runs nominal, all-minimum and all-maximum in one nTop process.

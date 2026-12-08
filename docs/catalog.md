# Block catalog and settings

Part of [ntop-pilot](../README.md).

## Block catalog

nTop publishes no list of block signatures (for example `box<point,real,real,real>` or
`implicit_to_mesh<implicit,real,real,bool,bool>[2.5.0]`). The exact strings exist only inside
notebooks nTop has saved, so the catalog is harvested from:

- the examples and toolkits shipped with nTop, and
- your own notebooks under `NTOP_PILOT_SCAN`.

The offline docs add input names, descriptions and enum ids. A block that has a docs page but
has never appeared in a scanned notebook comes back with `sig: null`. Where a signature could only
be matched to its docs page by input types, the result says the input names are unverified. To add it, place the block
once in nTop, save that notebook under a scanned folder, and call
`search_blocks(query, refresh=true)`. Signatures seen only in pre-5.0 notebooks carry a warning.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `NTOP_DIR` | `C:\Program Files\nTopology\nTopology` | Folder with `ntopcl.exe` and `ntop.exe` |
| `NTOP_DATA` | `C:\ProgramData\nTopology` | Offline docs, examples, toolkits |
| `NTOP_PILOT_SCAN` | none | Extra folders of your notebooks to harvest block signatures from, `;`-separated |
| `NTOP_PILOT_HOME` | `%LOCALAPPDATA%\ntop-pilot` | Catalog cache and job folders |

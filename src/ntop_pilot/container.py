"""Lossless reader/writer for the .ntop container (verified on nTop 5.26.2).

File:  b"MAGIC%$1" | u64 count | u64 reserved | count * (16s name, u64 end offset) | 80 pad | chunks
Chunk: b"MAGIC@@9" | 16s type | 16s name | u64 length | 80 pad | payload
An "ntopfn" chunk (main, inpN, sfN) nests a "fn" JSON chunk and a "leaves" chunk. "leaves" is
a u64 offset to an "index" JSON chunk; the bytes between hold binary values (imported CAD parts,
meshes) that index entries address by "binoffset". They must survive every edit.
"""
import json
import struct

M1, M9 = b"MAGIC%$1", b"MAGIC@@9"
PAD = b"\0" * 80


def _name(raw):
    return raw.split(b"\0", 1)[0].decode()


def chunks(buf, off=0):
    """Parse consecutive chunks -> ([[type, name, pad, payload], ...], end offset)."""
    out = []
    while buf[off:off + 8] == M9:
        ln = struct.unpack_from("<Q", buf, off + 40)[0]
        out.append([_name(buf[off + 8:off + 24]), _name(buf[off + 24:off + 40]),
                    buf[off + 48:off + 128], buf[off + 128:off + 128 + ln]])
        off += 128 + ln
    return out, off


def pack(ch):
    return b"".join(M9 + t.encode().ljust(16, b"\0") + n.encode().ljust(16, b"\0")
                    + struct.pack("<Q", len(p)) + pad + p for t, n, pad, p in ch)


def load(path, want=lambda type, name, size: True):
    """-> (reserved, gap, chunks). Unwanted chunks are skipped by seeking and get payload None,
    so a 600 MB notebook costs only the chunks you ask for."""
    with open(path, "rb") as f:
        head = f.read(24)
        if head[:8] != M1:
            raise ValueError(f"{path} is not an .ntop file")
        cnt, res = struct.unpack_from("<QQ", head, 8)
        toc, gap = f.read(cnt * 24), f.read(80)
        start, prev, out = f.tell(), 0, []
        for i in range(cnt):
            f.seek(start + prev)
            hd = f.read(128)
            if hd[:8] != M9:
                raise ValueError(f"{path}: bad chunk {i}")
            t, n = _name(hd[8:24]), _name(hd[24:40])
            ln = struct.unpack_from("<Q", hd, 40)[0]
            out.append([t, n, hd[48:128], f.read(ln) if want(t, n, ln) else None])
            prev = struct.unpack_from("<Q", toc, i * 24 + 16)[0]
    return res, gap, out


def dump(res, gap, ch):
    head, total = M1 + struct.pack("<QQ", len(ch), res), 0
    for c in ch:
        total += 128 + len(c[3])
        head += c[1].encode().ljust(16, b"\0") + struct.pack("<Q", total)
    return head + gap + pack(ch)


def enc(obj):
    # nTop writes compact JSON with sorted keys
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def jchunk(name, obj):
    return ["json", name, PAD, enc(obj)]


def empty_cache():
    return ["cache1", "cache", PAD, struct.pack("<Q", 8) + pack([jchunk("index", [])])]


def read_fn(payload):
    """ntopfn payload -> (fn json, leaves list)."""
    sub, _ = chunks(payload)
    fn = json.loads(next(s[3] for s in sub if s[1] == "fn"))
    lv = next((s[3] for s in sub if s[1] == "leaves"), None)
    leaves = []
    if lv:
        inner, _ = chunks(lv, struct.unpack_from("<Q", lv, 0)[0])
        leaves = json.loads(next((s[3] for s in inner if s[1] == "index"), b"[]"))
    return fn, leaves


def read_blob(payload):
    """Binary values of an ntopfn payload (b"" when it has none)."""
    lv = next((s[3] for s in chunks(payload)[0] if s[1] == "leaves"), None)
    return lv[8:struct.unpack_from("<Q", lv, 0)[0]] if lv else b""


def write_fn(fn, leaves, blob=b""):
    lv = struct.pack("<Q", 8 + len(blob)) + blob + pack([jchunk("index", leaves)])
    return pack([jchunk("fn", fn), ["cache1", "leaves", PAD, lv]])

"""Block catalog: exact signatures harvested from real notebooks, joined with the offline docs.

nTop publishes no signature list, so the only exact sources are notebooks nTop itself saved and
signatures nTop has accepted in a probe run. The docs add input names, descriptions, enum ids,
type properties and ribbon locations. Nothing here is guessed: a block with a docs page but no
known signature is returned with sig=None.
"""
import html
import json
import re
import subprocess
from pathlib import Path

from . import DATA, NTOPCL, SCAN, SHIPPED
from .container import load, read_fn

CACHE = DATA / "catalog.json"
DEPRECATED = DATA / "deprecated.json"  # learned from nTop's own warnings; survives catalog rebuilds
VERIFIED = DATA / "verified.json"      # signatures nTop accepted in a probe run; survives rebuilds
FORMAT = 5  # bump when the cached structure changes, so old caches are rebuilt
HOWTO = ("/_user_interface", "/_using-blocks", "/_getting_started", "/_concept", "/using-ntopcl", "/file_types")
_cat = None


def parse_sig(sig):
    """'box<point,real>[1.1.0]' -> ('box', ['point', 'real'], (1, 1, 0))"""
    m = re.fullmatch(r"([^<\[]+)(?:<(.*)>)?(?:\[([\d.]+)\])?", sig)
    if not m:
        return sig, [], ()  # a bare literal ("") or a form we do not know
    base, inner, ver = m.group(1), m.group(2) or "", m.group(3)
    types, depth, cur = [], 0, ""
    for ch in inner:
        depth += (ch == "<") - (ch == ">")
        if ch == "," and depth == 0:
            types.append(cur)
            cur = ""
        else:
            cur += ch
    return base, types + ([cur] if cur else []), tuple(int(x) for x in ver.split(".")) if ver else ()


def _harvest():
    sigs, conv, leaf_shapes, props = {}, set(), {}, {}
    files = sorted({p for d in SCAN for p in Path(d).rglob("*.ntop")})
    for path in files:
        try:
            _, _, ch = load(path, lambda t, n, size: (t == "ntopfn" or n == "turhe") and size < 8_000_000)
        except (OSError, ValueError):
            continue
        ver = next((json.loads(c[3])["turver"] for c in ch if c[1] == "turhe" and c[3]), [0, 0, 0])
        for c in ch:
            if c[0] != "ntopfn" or c[3] is None:
                continue
            try:
                fn, leaves = read_fn(c[3])
            except (ValueError, StopIteration, KeyError):
                continue
            by_id = {b["id"]: b for b in fn["code"]}
            leaf = {x["id"]: x for x in leaves}
            for x in leaves:
                if "value" in x and ver >= leaf_shapes.get(x["type"], ([0], None))[0] and "base64" not in json.dumps(x["value"])[:4000]:
                    leaf_shapes[x["type"]] = (ver, x["value"])
            for b in fn["code"]:
                for s in b["inputs"]:  # property names as nTop stores them, per source type
                    src, pc = by_id.get(s.get("instanceId")), s.get("propchain") or []
                    if src and pc and isinstance(pc[0], str) and ver[0] >= 5:
                        props.setdefault(src["type"], set()).add(pc[0])
                sig = b.get("func") or ""
                if not sig or sig.startswith(("core.", "user_func", "ntoptoolkits.")):
                    continue
                _, types, _ = parse_sig(sig)
                e = sigs.setdefault(sig, {"ver": [0, 0, 0], "n": 0, "defaults": {}})
                e["n"] += 1
                newer = ver >= e["ver"]
                if newer:
                    e.update(ver=ver, out=b["type"], units="units" in b)
                for i, s in enumerate(b["inputs"][:len(types)]):
                    src = by_id.get(s.get("instanceId"))
                    if not src:
                        # nTop itself left this input unset, so it is optional
                        if s.get("instanceId") == 0 and s.get("modelInputIdx", -1) < 0 and i not in e.setdefault("opt", []):
                            e["opt"].append(i)
                        continue
                    conv.add((src["type"], types[i]))
                    lf = leaf.get(str(src["id"]))
                    if s.get("meta", {}).get("is_default") and src.get("autoc") and lf and "value" in lf and (newer or str(i) not in e["defaults"]):
                        e["defaults"][str(i)] = {"type": lf["type"], "value": lf["value"], "units": src.get("units")}
    return sigs, sorted(conv), {k: v[1] for k, v in leaf_shapes.items()}, {k: sorted(v) for k, v in props.items()}, len(files)


_cell = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
_title = lambda page: _cell(re.search(r"<title>(.*?)(?:::|</title>)", page, re.S).group(1))


def _tables(page):
    for t in re.findall(r"<table>.*?</table>", page, re.S):
        rows = [[_cell(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.S)] for r in re.findall(r"<tr>.*?</tr>", t, re.S)]
        if rows:
            yield rows[0], rows[1:]


def _docs():
    """-> blocks, enums, link, types, where, howto; all read from the docs installed with nTop."""
    root = SHIPPED / "documentation"
    blocks, enums, types, where, howto = {}, {}, {}, {}, []
    if not root.is_dir():
        return blocks, enums, {}, types, where, howto
    for f in (root / "block-documentation" / "blocks").rglob("*.html"):
        page = f.read_text(encoding="utf-8", errors="replace")
        ins = [rows for head, rows in _tables(page) if head[:2] == ["Name", "Type"]]
        if not ins:
            continue  # category index page
        m = re.search(r"What it does:\s*(?:</strong>)?\s*(.*?)</p>", page, re.S)
        blocks[f.stem.replace("-", "_")] = {"title": _title(page), "doc": _cell(m.group(1))[:160] if m else "",
                                            "inputs": [[r[0], r[1]] for r in ins[0] if len(r) >= 2]}
    for f in (root / "block-documentation" / "enums").glob("*.html"):
        page = f.read_text(encoding="utf-8", errors="replace")
        for head, rows in _tables(page):
            if head and head[0].startswith("Id"):
                enums[f.stem.replace("-", "_")] = {r[0]: r[1] for r in rows if len(r) >= 2}
    for f in (root / "block-documentation" / "types").glob("*.html"):
        page = f.read_text(encoding="utf-8", errors="replace")
        t = {"props": [], "blocks": []}
        for head, rows in _tables(page):
            if head[:2] == ["Name", "Type"]:
                t["props"] = [r[0].lower() for r in rows if r]
            elif head[:2] == ["Block Name", "Location"]:
                t["blocks"] = sorted({r[0] for r in rows if len(r) >= 2})
                where.update({r[0].lower(): r[1].replace("/", " > ") for r in rows if len(r) >= 2})
        types[f.stem.replace("-", "_")] = t
    index = root / "index.json"
    if index.exists():
        for x in json.loads(index.read_text(encoding="utf-8")):
            text = re.sub(r"\s+", " ", html.unescape(x.get("content", ""))).strip()
            if x["uri"].startswith(HOWTO) and text:  # a few shipped pages (Hot Keys) have no text at all
                howto.append({"title": x["title"], "uri": x["uri"], "text": text[:8000]})
    paths = root / "block_documentation_paths.json"
    link = {k: Path(v).stem.replace("-", "_") for k, v in json.loads(paths.read_text(encoding="utf-8")).items()} if paths.exists() else {}
    return blocks, enums, link, types, where, howto


def _link(sigs, docs, link):
    """Map block base id -> docs slug: nTop's own path table, then identical slug, then a
    unique match on input types plus a shared word (tagged as unverified input names)."""
    bases = {parse_sig(s)[0] for s in sigs}
    out = {b: link[b] for b in bases if link.get(b) in docs}
    out.update({b: b for b in bases - set(out) if b in docs})
    shown = {}  # docs type label -> internal type, learned from the pairs matched above
    for s in sigs:
        base, types, _ = parse_sig(s)
        d = docs.get(out.get(base), {}).get("inputs", [])
        if len(d) == len(types):
            for (_, label), t in zip(d, types):
                shown.setdefault(label, set()).add(t)
    free, guessed = set(docs) - set(out.values()), []
    for b in sorted(bases - set(out)):
        variants = [parse_sig(s)[1] for s in sigs if parse_sig(s)[0] == b]
        hits = [slug for slug in free if set(slug.split("_")) & set(b.split("_")) - {"from", "to", "by", "body"}
                and any(len(v) == len(docs[slug]["inputs"]) and all(t in shown.get(lab, ()) for (_, lab), t in zip(docs[slug]["inputs"], v))
                        for v in variants)]
        if len(hits) == 1:
            out[b] = hits[0]
            guessed.append(b)
            free.discard(hits[0])
    return out, guessed


def _props(sigs, docs, link, types, seen):
    """Internal type -> property names. A docs type page maps to an internal type by its name, or
    through the blocks it lists as producing that type; names seen in notebooks are added."""
    title_base = {docs[slug]["title"].lower(): b for b, slug in link.items()}
    out = {}  # type -> {lowercase name: spelling to write}
    for slug, t in types.items():
        if not t["props"]:
            continue
        targets = {slug} | {e["out"] for b in t["blocks"] if b.lower() in title_base
                            for s, e in sigs.items() if parse_sig(s)[0] == title_base[b.lower()] and e.get("out")}
        for target in targets:
            out.setdefault(target, {}).update({p: p for p in t["props"]})
    for t, names in seen.items():  # the spelling nTop itself stored wins over the docs' ("Text", not "text")
        out.setdefault(t, {}).update({p.lower(): p for p in names})
    return {k: sorted(v.values(), key=str.lower) for k, v in out.items()}


def build():
    sigs, conv, leaves, seen, n = _harvest()
    docs, enums, link, types, where, howto = _docs()
    ver = subprocess.run([str(NTOPCL), "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout if NTOPCL.exists() else ""
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver)
    linked, guessed = _link(sigs, docs, link)
    cat = {"format": FORMAT, "ntop": [int(x) for x in m.groups()] if m else max((e["ver"] for e in sigs.values()), default=[5, 26, 2]),
           "files": n, "sigs": sigs, "conv": conv, "leaves": leaves, "docs": docs, "enums": enums,
           "link": linked, "guessed": guessed, "props": _props(sigs, docs, linked, types, seen), "where": where, "howto": howto}
    DATA.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cat, separators=(",", ":")), encoding="utf-8")
    return cat


def _json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def get(refresh=False):
    global _cat
    if refresh or _cat is None:
        _cat = build() if refresh or not CACHE.exists() else json.loads(CACHE.read_text(encoding="utf-8"))
        if _cat.get("format") != FORMAT:
            _cat = build()
        _cat["deprecated"] = _json(DEPRECATED)
        _cat["sigs"].update(_json(VERIFIED))
    return _cat


def base_of_title(cat, title):
    """'Shell' (the name nTop shows) -> 'shell' (the block id), or None."""
    slug = next((s for s, d in cat["docs"].items() if d["title"].lower() == title.lower()), None)
    return next((b for b, s in cat["link"].items() if s == slug), None) if slug else None


def is_deprecated(cat, sig):
    base, _, ver = parse_sig(sig)
    d = cat.get("deprecated", {}).get(base)
    return bool(d) and ".".join(map(str, ver or (1, 0, 0))) == d["version"]  # no [x.y.z] suffix means 1.0.0


def note_deprecated(cat, title, version, update_to):
    """Record what nTop itself said: '<title> <version> is deprecated. Update to <title> <update_to>'."""
    base = base_of_title(cat, title)
    if base and cat.setdefault("deprecated", {}).get(base) != {"version": version, "update_to": update_to}:
        cat["deprecated"][base] = {"version": version, "update_to": update_to}
        DATA.mkdir(parents=True, exist_ok=True)
        DEPRECATED.write_text(json.dumps(cat["deprecated"]), encoding="utf-8")
    return base


def add_verified(cat, sig, out):
    """Keep a signature nTop accepted in a probe run (loaded, built, no deprecation warning)."""
    cat["sigs"][sig] = {"ver": cat["ntop"], "n": 0, "defaults": {}, "out": out, "units": True, "probe": True}
    DATA.mkdir(parents=True, exist_ok=True)
    VERIFIED.write_text(json.dumps({**_json(VERIFIED), sig: cat["sigs"][sig]}), encoding="utf-8")


def overloads(cat, base):
    """Signatures for a block id: current before deprecated, then newest first; older [x.y.z] of the
    same inputs are dropped."""
    best = {}
    for sig, e in cat["sigs"].items():
        b, types, v = parse_sig(sig)
        if b == base:
            key = tuple(types)
            if key not in best or (e["ver"], v) > (cat["sigs"][best[key]]["ver"], parse_sig(best[key])[2]):
                best[key] = sig
    return sorted(best.values(), key=lambda s: (is_deprecated(cat, s), [-x for x in cat["sigs"][s]["ver"]]))


def input_names(cat, sig):
    base, types, _ = parse_sig(sig)
    d = cat["docs"].get(cat["link"].get(base), {}).get("inputs", [])
    return [r[0] for r in d] if len(d) == len(types) else [None] * len(types)


def describe(cat, sig):
    """'box<point,real,real,real>' -> ['Center point:point', 'Length:real', ...]"""
    return [f"{n}:{t}" if n else t for n, t in zip(input_names(cat, sig), parse_sig(sig)[1])]


def _entry(cat, base, slug):
    d = cat["docs"].get(slug, {})
    out = {"block": d.get("title") or base}
    if cat.get("where", {}).get(out["block"].lower()):
        out["where"] = cat["where"][out["block"].lower()]  # ribbon tab > group, as the docs state it
    sigs = overloads(cat, base) if base else []
    if not sigs:
        out.update(sig=None, inputs=[f"{n}:{t}" for n, t in d.get("inputs", [])],
                   fix="No exact signature known. Place this block once in nTop, save the notebook under a "
                       "scanned folder (NTOP_PILOT_SCAN), then search_blocks(query, refresh=true).")
        return out
    sig = sigs[0]
    e, (_, types, _) = cat["sigs"][sig], parse_sig(sig)
    out.update(sig=sig, inputs=describe(cat, sig), out=e["out"], seen=".".join(map(str, e["ver"])))
    if is_deprecated(cat, sig):
        dep = cat["deprecated"][base]
        out["deprecated"] = f"nTop reports version {dep['version']} as deprecated and asks for {dep['update_to']}, whose signature is not known yet"
    elif e["ver"][0] < 5:
        out["warning"] = "only seen in pre-5.0 notebooks; may be outdated"
    if base in cat.get("guessed", []):
        out["note"] = "signature is exact; input names were matched to the docs page by type and are unverified"
    if cat.get("props", {}).get(e["out"]):
        out["props"] = cat["props"][e["out"]][:12]
    if len(sigs) > 1:
        out["overloads"] = sigs[1:6]
    en = {t: ", ".join(f"{k} {v}" for k, v in list(cat["enums"][t].items())[:10]) for t in types if t in cat["enums"]}
    if en:
        out["enums"] = en
    if d.get("doc"):
        out["doc"] = d["doc"]
    return out


def _pages(cat, q, limit=2, title_only=False):
    """Best how-to pages of the installed docs. With title_only, a page must match by its title."""
    scored = []
    for p in cat.get("howto", []):
        text = p["text"].lower()
        words = re.findall(r"[a-z0-9]+", text)
        in_title = len(q & set(re.findall(r"[a-z0-9]+", p["title"].lower())))
        score = 5 * in_title + sum(min(words.count(w), 3) for w in q if len(w) > 2)
        # an unrelated page is worse than no answer: match the title, or contain every word of the question
        if score >= 3 and (in_title or not title_only and all(w in words for w in q if len(w) > 2)):
            at = min([text.find(w) for w in q if len(w) > 2 and w in text] or [0])
            scored.append((score, p["title"], p, max(0, at - 80)))
    return [{"page": p["title"], "excerpt": p["text"][at:at + 320], "file": str(SHIPPED / "documentation" / p["uri"].lstrip("/"))}
            for _, _, p, at in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]


def search(query, limit=5, refresh=False, pages=True):
    cat = get(refresh)
    q = set(re.findall(r"[a-z0-9]+", query.lower()))
    if not q:
        return []
    slug_of = cat["link"]
    base_of = {v: k for k, v in slug_of.items()}
    cands = {(b, slug_of.get(b)) for b in {parse_sig(s)[0] for s in cat["sigs"]}}
    cands |= {(base_of.get(s), s) for s in cat["docs"] if s not in base_of}
    scored = []
    for base, slug in cands:
        d = cat["docs"].get(slug, {})
        names = set(re.findall(r"[a-z0-9]+", f"{base or ''} {slug or ''} {d.get('title', '')}".lower().replace("_", " ")))
        score = 3 * len(q & names) + len(q & set(re.findall(r"[a-z0-9]+", d.get("doc", "").lower())))
        if q & names:
            # prefer full-name matches, then blocks we can actually write
            exact = query.strip().lower() in (d.get("title", "").lower(), base)
            scored.append((score + 10 * exact + (base is not None) - 0.1 * len(names - q), base or "", slug))
    out = [_entry(cat, b or None, s) for _, b, s in sorted(scored, key=lambda x: (-x[0], x[1]))[:limit]]
    for e in out[2:]:  # full detail for the best two only
        e.pop("props", None), e.pop("doc", None)
    for name, vals in cat["enums"].items():
        if q >= set(name.split("_")) or query.strip().lower() == name:
            out.insert(0, {"enum": name, "values": vals})
    if pages:  # how-to questions are answered from the installed, version-matched docs
        found = _pages(cat, q, title_only=len(out) >= 2)
        first = [p for p in found if q <= set(re.findall(r"[a-z0-9]+", p["page"].lower()))]  # the page is named after the question
        out = first + out[:max(1, limit - len(found))] + [p for p in found if p not in first]
    return out[:limit + 1]

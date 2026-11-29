"""Witch Hat Atelier spell maker MCP.

Re-implements the renderer of https://github.com/DaviAMSilva/wha-spell-maker (GPL-3.0, src/sketch.ts)
so an agent can compose spell JSON (same format as the website's Import/Export) and get back
SVG + PNG, a share link for the website, a rules check, and PCB-ready SVG/DXF art.

Symbols and examples live in ./wha_spell_data (copied from that repo).
Outputs go to ~/OneDrive/Documents/WHA Spells (override with WHA_OUT_DIR).
"""
import base64
import json
import math
import os
import subprocess
import zlib
from pathlib import Path

import numpy as np
from mcp.server.fastmcp import FastMCP
from PIL import Image

mcp = FastMCP("wha-spell-maker")

HERE = Path(__file__).resolve().parent
DATA = HERE / "wha_spell_data"
SYMBOLS = DATA / "symbols"
EXAMPLES = DATA / "examples"
OUT = Path(os.getenv("WHA_OUT_DIR", str(Path.home() / "OneDrive" / "Documents" / "WHA Spells")))
CHROME = os.getenv("CHROME_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
SITE = "https://wha-spell-maker.daviamsilva.dev"

KIND_DIRS = {"sigil": "sigils", "sign": "signs", "shape": "shapes", "forbidden": "forbiddens", "toh": "tohs"}

# Defaults copied from src/schemas/spell.json
D = dict(
    background=True, backgroundColor="#ffffff", color="#000000", weight=10, grid=False,
    ring_radius=450, ring_weight=10, sigil_size=400, sign_size=200, sign_radius=325, sign_amount=8,
)

GUIDE = """\
WITCH HAT ATELIER SPELL FORMAT (same JSON as the website's Export). Canvas is 1000x1000, centre (0,0),
angles in degrees clockwise, 0 = up for sign circles. Top level: name, author, description,
background (bool), backgroundColor, grid, seals[].
Seal: {name, visible, angle, scale(%), offsetX, offsetY, rings[], sigils[], signs[], lines[]}
Ring: {name, color, weight(10), radius(450), openingSize(0=closed, 360=hidden), openingAngle, filled, fillColor, offsetX, offsetY}
Sigil: {name:"sigil_Fire", size(400), tinted, color, angle, offsetX, offsetY}
Sign (drawn `amount` times around a circle): {name:"sign_Convergence", size(200), radius(325), amount(8),
   amountSkip(0), rotation(0, rotates the whole circle), angle(0, rotates each sign), offsetStrafe, offsetX, offsetY, tinted, color}
Line: {color, weight, points:[{x,y},...]} (linking seals together)
Symbol names are prefixed: sigil_, sign_, shape_, forbidden_, toh_  (use wha_list_symbols).

RULES (from the wikis; used by wha_validate_spell):
- A seal = sigil(s) in the centre + signs around it + an enclosing ring. The ring must be COMPLETE and circular.
- A ring with nothing inside is just an explosion. Always put a sigil/sign inside.
- Neat, precise, larger seals are stronger and last longer.
- Signs need symmetry (radial or at least bilateral) or the effect veers to one side; equal sizes = balanced.
- A flipped (inverted) sign gives the opposite effect; two identical seals, one inverted, cancel out.
- Seals joined by a line link and combine; many small identical linked seals add up. Seals can nest in rings.
- Sigil = which element/phenomenon; sign = form/direction; ring = activation.
"""


def _sym_path(name: str) -> Path | None:
    if "_" not in name:
        return None
    kind, rest = name.split("_", 1)
    d = KIND_DIRS.get(kind)
    if not d:
        return None
    p = SYMBOLS / d / f"{rest}.png"
    return p if p.exists() else None


def _num(v, default):
    return default if v is None else v


def _load_spell(spell) -> dict:
    if isinstance(spell, str):
        spell = json.loads(spell)
    if not isinstance(spell, dict):
        raise ValueError("spell must be a JSON object")
    return spell


def _arc_path(r: float, opening: float, open_angle: float) -> str:
    """Ring as in sketch.ts: p5 arc, clockwise, gap centred on (270+openingAngle)."""
    oa = (270 + open_angle) % 360
    a1 = math.radians(oa + opening / 2)
    span = 360 - opening
    a2 = a1 + math.radians(span)
    x1, y1 = r * math.cos(a1), r * math.sin(a1)
    x2, y2 = r * math.cos(a2), r * math.sin(a2)
    large = 1 if span > 180 else 0
    return f"M{x1:.3f},{y1:.3f} A{r},{r} 0 {large} 1 {x2:.3f},{y2:.3f}"


def build_svg(spell: dict, mono: bool = False, size_px: int = 1000) -> tuple[str, list[str]]:
    """Return (svg, warnings). mono=True draws everything black on white (for PCB tracing)."""
    warnings: list[str] = []
    bg_on = bool(spell.get("background", D["background"])) or mono
    bg = "#ffffff" if mono else spell.get("backgroundColor", D["backgroundColor"])
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           f'width="{size_px}" height="{size_px}" viewBox="-500 -500 1000 1000">']
    defs: list[str] = []
    body: list[str] = []
    used_images: dict[str, str] = {}
    image_dims: dict[str, tuple[int, int]] = {}
    filters: dict[str, str] = {}

    if bg_on:
        body.append(f'<rect x="-500" y="-500" width="1000" height="1000" fill="{bg}"/>')
    if spell.get("grid") and not mono:
        inv = "#000000" if bg.lower() in ("#fff", "#ffffff") else "#ffffff"
        for i in range(50, 1000, 50):
            w = 1 if i % 100 == 0 else 0.25
            body.append(f'<line x1="-500" y1="{i-500}" x2="500" y2="{i-500}" stroke="{inv}" stroke-width="{w}"/>')
            body.append(f'<line x1="{i-500}" y1="-500" x2="{i-500}" y2="500" stroke="{inv}" stroke-width="{w}"/>')

    def img_ref(name: str) -> str | None:
        if name in used_images:
            return used_images[name]
        p = _sym_path(name)
        if not p:
            return None
        iid = f"s{len(used_images)}"
        b64 = base64.b64encode(p.read_bytes()).decode()
        w, h = Image.open(p).size
        defs.append(f'<image id="{iid}" width="{w}" height="{h}" preserveAspectRatio="none" '
                    f'xlink:href="data:image/png;base64,{b64}"/>')
        used_images[name] = iid
        image_dims[iid] = (w, h)
        return iid

    def tint_filter(color: str) -> str:
        if color not in filters:
            fid = f"t{len(filters)}"
            filters[color] = fid
            defs.append(f'<filter id="{fid}" color-interpolation-filters="sRGB"><feFlood flood-color="{color}"/>'
                        f'<feComposite in2="SourceAlpha" operator="in"/></filter>')
        return filters[color]

    spell_color = "#000000" if mono else D["color"]
    for si, seal in enumerate(spell.get("seals") or []):
        if not _num(seal.get("visible"), True):
            continue
        ox, oy = _num(seal.get("offsetX"), 0), _num(seal.get("offsetY"), 0)
        scale = _num(seal.get("scale"), 100) / 100
        body.append(f'<g transform="translate({ox} {oy}) scale({scale}) rotate({_num(seal.get("angle"), 0)})">')

        for ring in seal.get("rings") or []:
            if _num(ring.get("visible"), True) and _num(ring.get("filled"), False):
                fill = "#ffffff" if mono else _num(ring.get("fillColor"), "#ffffff")
                body.append(f'<circle cx="{_num(ring.get("offsetX"),0)}" cy="{_num(ring.get("offsetY"),0)}" '
                            f'r="{_num(ring.get("radius"), D["ring_radius"])}" fill="{fill}"/>')

        symbols = [(s, "sigil") for s in seal.get("sigils") or []] + [(s, "sign") for s in seal.get("signs") or []]
        for sym, typ in symbols:
            if not _num(sym.get("visible"), True):
                continue
            name = sym.get("name", "")
            iid = img_ref(name)
            if not iid:
                warnings.append(f"seal {si}: unknown symbol '{name}' skipped")
                continue
            size = _num(sym.get("size"), D["sigil_size"] if typ == "sigil" else D["sign_size"])
            angle = _num(sym.get("angle"), 0)
            sx, sy = _num(sym.get("offsetX"), 0), _num(sym.get("offsetY"), 0)
            strafe = _num(sym.get("offsetStrafe"), 0)
            amount = _num(sym.get("amount"), 1 if typ == "sigil" else D["sign_amount"])
            draw_n = amount - _num(sym.get("amountSkip"), 0)
            radius = _num(sym.get("radius"), D["sign_radius"])
            rotation = _num(sym.get("rotation"), 0)
            tinted = _num(sym.get("tinted"), False) or mono
            color = "#000000" if mono else _num(sym.get("color"), "#000000")
            filt = f' filter="url(#{tint_filter(color)})"' if tinted else ""
            for i in range(int(draw_n)):
                t = f"translate({sx} {sy})"
                if typ == "sign":
                    t += f" rotate({rotation + i * 360 / amount}) translate(0 {-radius}) translate({strafe} 0)"
                t += f" rotate({angle})"
                iw, ih = image_dims[iid]
                body.append(f'<g transform="{t}"{filt}><use xlink:href="#{iid}" '
                            f'transform="translate({-size/2} {-size/2}) scale({size/iw:.6f} {size/ih:.6f})"/></g>')

        for line in seal.get("lines") or []:
            if not _num(line.get("visible"), True):
                continue
            pts = " ".join(f'{_num(p.get("x"),0)},{_num(p.get("y"),0)}' for p in line.get("points") or [])
            col = spell_color if mono else _num(line.get("color"), spell_color)
            body.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="{_num(line.get("weight"), D["weight"])}" '
                        f'stroke-linecap="round" stroke-linejoin="round"/>')

        for ring in seal.get("rings") or []:
            if not _num(ring.get("visible"), True):
                continue
            r = _num(ring.get("radius"), D["ring_radius"])
            opening = max(0, min(360, _num(ring.get("openingSize"), 0)))
            col = spell_color if mono else _num(ring.get("color"), spell_color)
            w = _num(ring.get("weight"), D["ring_weight"])
            tx, ty = _num(ring.get("offsetX"), 0), _num(ring.get("offsetY"), 0)
            if opening >= 360:
                continue
            if opening == 0:
                shape = f'<circle cx="{tx}" cy="{ty}" r="{r}"'
            else:
                shape = f'<path transform="translate({tx} {ty})" d="{_arc_path(r, opening, _num(ring.get("openingAngle"), 0))}"'
            body.append(f'{shape} fill="none" stroke="{col}" stroke-width="{w}" stroke-linecap="round" stroke-linejoin="round"/>')
        body.append("</g>")

    out.append("<defs>" + "".join(defs) + "</defs>")
    out += body
    out.append("</svg>")
    return "\n".join(out), warnings


def _safe(name: str) -> str:
    s = "".join(c if c.isalnum() or c in "-_ ." else "_" for c in (name or "spell")).strip() or "spell"
    return s[:80]


def _png_from_svg(svg_path: Path, png_path: Path, size: int, transparent: bool) -> None:
    args = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={size},{size}",
            f"--screenshot={png_path}"]
    if transparent:
        args.append("--default-background-color=00000000")
    args.append(svg_path.resolve().as_uri())
    subprocess.run(args, capture_output=True, timeout=90)
    if not png_path.exists():
        raise RuntimeError("Chrome did not produce a PNG (check CHROME_PATH)")


def share_link(spell: dict) -> str:
    raw = json.dumps(spell, separators=(",", ":")).encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    data = c.compress(raw) + c.flush()
    return f"{SITE}?spell=" + base64.urlsafe_b64encode(data).decode().rstrip("=")


def check_rules(spell: dict) -> list[str]:
    notes: list[str] = []
    seals = spell.get("seals") or []
    if not seals:
        return ["No seals: nothing to draw."]
    for i, s in enumerate(seals):
        tag = f"seal {i}" + (f" ({s['name']})" if s.get("name") else "")
        rings = [r for r in s.get("rings") or [] if _num(r.get("visible"), True)]
        syms = [x for x in (s.get("sigils") or []) + (s.get("signs") or []) if _num(x.get("visible"), True)]
        if not rings:
            notes.append(f"{tag}: no ring, so it can never activate.")
        for r in rings:
            op = _num(r.get("openingSize"), 0)
            if op > 0:
                notes.append(f"{tag}: ring has a {op} degree gap, so the spell is NOT active (valid only as a 'prepared' spell).")
        if rings and not syms:
            notes.append(f"{tag}: ring with nothing inside. Closing an empty ring just causes an explosion.")
        # sign balance
        for sg in s.get("signs") or []:
            amt = _num(sg.get("amount"), D["sign_amount"])
            skip = _num(sg.get("amountSkip"), 0)
            if skip and amt - skip > 1:
                notes.append(f"{tag}: sign '{sg.get('name')}' draws {int(amt-skip)} of {int(amt)} around its circle, so symmetry is broken (unbalanced/unstable).")
            if amt - skip == 1 and amt > 1 or (amt == 1 and not s.get("sigils")):
                notes.append(f"{tag}: a single '{sg.get('name')}' sign is unbalanced; use 2+ evenly spaced.")
            nm = str(sg.get("name", ""))
            if "Inverted" in nm:
                notes.append(f"{tag}: '{nm}' is an inverted sign (opposite effect); intended?")
        # outer ring should enclose everything
        if rings:
            rmax = max(_num(r.get("radius"), D["ring_radius"]) for r in rings)
            for x in syms:
                reach = _num(x.get("radius"), 0) + _num(x.get("size"), 0) / 2 if "sign" in str(x.get("name", "")) else _num(x.get("size"), 0) / 2
                if reach > rmax + 1:
                    notes.append(f"{tag}: '{x.get('name')}' reaches {reach:.0f} but the ring radius is {rmax:.0f}; symbols should sit inside or connect to the ring.")
    return notes


# ---------------------------------------------------------------- MCP tools
@mcp.tool()
def wha_guide() -> str:
    """The spell JSON format and the Witch Hat Atelier design rules. Read this before authoring a spell."""
    return GUIDE


@mcp.tool()
def wha_list_symbols(kind: str = "all", search: str = "") -> str:
    """List available symbol names (use them in spell JSON). kind: sigil|sign|shape|forbidden|toh|all. search filters by substring."""
    res = []
    for k, d in KIND_DIRS.items():
        if kind not in ("all", k):
            continue
        names = sorted(p.stem for p in (SYMBOLS / d).glob("*.png"))
        names = [f"{k}_{n}" for n in names if search.lower() in n.lower()]
        res.append(f"{k} ({len(names)}): " + ", ".join(names))
    return "\n".join(res) or "no match"


@mcp.tool()
def wha_list_examples() -> str:
    """List the bundled example spells (Sylph Shoes, Washing Machine, ...). Fetch one with wha_get_example."""
    return ", ".join(sorted(p.stem for p in EXAMPLES.glob("*.json")))


@mcp.tool()
def wha_get_example(name: str) -> str:
    """Return the JSON of a bundled example spell, as a template to adapt."""
    p = EXAMPLES / f"{name}.json"
    if not p.exists():
        return "not found; available: " + wha_list_examples()
    return p.read_text(encoding="utf-8")


@mcp.tool()
def wha_validate_spell(spell: str) -> str:
    """Check a spell JSON against the Witch Hat Atelier rules (closed ring, non-empty, balanced signs...). Returns warnings or OK."""
    s = _load_spell(spell)
    _, w = build_svg(s)
    notes = check_rules(s) + w
    return "OK: no rule problems found." if not notes else "\n".join("- " + n for n in notes)


@mcp.tool()
def wha_make_seal(
    name: str,
    sigil: str = "sigil_Repetition",
    signs: str = '[{"name":"sign_Convergence","amount":6}]',
    ring_count: int = 2,
    ring_radius: int = 450,
    ring_weight: int = 10,
    sigil_size: int = 400,
    satellites: int = 0,
    satellite_scale: int = 22,
    author: str = "",
    description: str = "",
) -> str:
    """Build a standard spell JSON (ring(s) + central sigil + a circle of signs, optional linked satellite mini-seals) and return it.
    signs is a JSON list of sign objects (name, amount, size, radius, rotation, angle, amountSkip...). Satellites are identical
    small copies of the whole seal placed evenly around it and linked with lines (the manga's 'many small identical linked
    seals add power'). Pass the result to wha_render_spell."""
    sign_list = json.loads(signs) if isinstance(signs, str) else signs
    rings = [{"name": "Main" if i == 0 else f"Inner {i}", "radius": ring_radius - i * 40, "weight": ring_weight} for i in range(max(1, ring_count))]
    main = {"name": "Main", "rings": rings, "sigils": [{"name": sigil, "size": sigil_size}] if sigil else [], "signs": sign_list}
    seals = [main]
    if satellites > 0:
        sc = satellite_scale
        scale_f = sc / 100
        dist = ring_radius + ring_radius * scale_f + 40
        # shrink the main seal so the whole thing fits in the canvas
        fit = 470 / (dist + ring_radius * scale_f + ring_weight)
        main["scale"] = round(fit * 100, 2)
        for k in range(satellites):
            a = math.radians(k * 360 / satellites - 90)
            sat = json.loads(json.dumps(main))
            sat.pop("lines", None)  # satellites must not inherit the main seal's link lines
            sat["name"] = f"Satellite {k+1}"
            sat["scale"] = round(sc * fit, 2)
            sat["offsetX"] = round(dist * fit * math.cos(a), 2)
            sat["offsetY"] = round(dist * fit * math.sin(a), 2)
            seals.append(sat)
            # points are in the main seal's own coordinates (the seal's scale is applied by the renderer)
            p1 = (ring_radius * math.cos(a), ring_radius * math.sin(a))
            p2 = ((dist - ring_radius * scale_f) * math.cos(a), (dist - ring_radius * scale_f) * math.sin(a))
            seals[0].setdefault("lines", []).append({"name": f"Link {k+1}", "weight": ring_weight,
                                                     "points": [{"x": round(p1[0], 2), "y": round(p1[1], 2)}, {"x": round(p2[0], 2), "y": round(p2[1], 2)}]})
    spell = {"name": name, "author": author, "description": description, "background": True,
             "backgroundColor": "#ffffff", "seals": seals}
    return json.dumps(spell, indent=2)


@mcp.tool()
def wha_render_spell(spell: str, name: str = "", size: int = 1000, transparent: bool = False) -> str:
    """Render a spell JSON to SVG + PNG (and a website share link). Saves to the WHA Spells folder. Returns file paths,
    rule warnings and the share link."""
    s = _load_spell(spell)
    OUT.mkdir(parents=True, exist_ok=True)
    base = _safe(name or s.get("name") or "spell")
    svg, w = build_svg(s, size_px=size)
    svg_p, png_p, json_p = OUT / f"{base}.svg", OUT / f"{base}.png", OUT / f"{base}.json"
    svg_p.write_text(svg, encoding="utf-8")
    json_p.write_text(json.dumps(s, indent=2), encoding="utf-8")
    _png_from_svg(svg_p, png_p, size, transparent)
    notes = check_rules(s) + w
    return json.dumps({"png": str(png_p), "svg": str(svg_p), "json": str(json_p), "share_link": share_link(s),
                       "rule_warnings": notes}, indent=2)


# ------------------------------------------------------------- PCB export
_SEG = {  # marching squares, corners tl=8 tr=4 br=2 bl=1 ; edges T,R,B,L
    1: [("L", "B")], 2: [("B", "R")], 3: [("L", "R")], 4: [("T", "R")], 5: [("T", "L"), ("B", "R")],
    6: [("T", "B")], 7: [("T", "L")], 8: [("T", "L")], 9: [("T", "B")], 10: [("T", "R"), ("L", "B")],
    11: [("T", "R")], 12: [("L", "R")], 13: [("B", "R")], 14: [("L", "B")],
}


def _contours(mask: np.ndarray) -> list[list[tuple[float, float]]]:
    m = np.pad(mask.astype(np.uint8), 1)
    tl, tr, br, bl = m[:-1, :-1], m[:-1, 1:], m[1:, 1:], m[1:, :-1]
    case = tl * 8 + tr * 4 + br * 2 + bl
    ys, xs = np.nonzero((case > 0) & (case < 15))
    edge = lambda e, i, j: {"T": (2 * i, 2 * j + 1), "R": (2 * i + 1, 2 * j + 2), "B": (2 * i + 2, 2 * j + 1), "L": (2 * i + 1, 2 * j)}[e]
    adj: dict[tuple, list[tuple]] = {}
    for i, j, c in zip(ys.tolist(), xs.tolist(), case[ys, xs].tolist()):
        for a, b in _SEG[c]:
            pa, pb = edge(a, i, j), edge(b, i, j)
            adj.setdefault(pa, []).append(pb)
            adj.setdefault(pb, []).append(pa)
    loops = []
    seen: set = set()
    for start in list(adj):
        if start in seen:
            continue
        loop = [start]
        seen.add(start)
        prev, cur = None, start
        while True:
            nxt = [n for n in adj[cur] if n != prev]
            if not nxt:
                break
            n = nxt[0] if (prev is not None or len(nxt) == 1) else nxt[0]
            if n == start:
                break
            if n in seen:
                break
            loop.append(n)
            seen.add(n)
            prev, cur = cur, n
        if len(loop) > 3:
            loops.append([((p[1] - 2) / 2, (p[0] - 2) / 2) for p in loop])  # (x,y) in source pixels
    return loops


def _rdp(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    if len(pts) < 4:
        return pts
    a = np.array(pts)
    keep = np.zeros(len(a), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(a) - 1)]
    while stack:
        s, e = stack.pop()
        if e <= s + 1:
            continue
        p, q = a[s], a[e]
        d = q - p
        seg = np.hypot(*d)
        if seg == 0:
            dist = np.hypot(*(a[s + 1:e] - p).T)
        else:
            dist = np.abs(d[0] * (a[s + 1:e, 1] - p[1]) - d[1] * (a[s + 1:e, 0] - p[0])) / seg
        k = int(np.argmax(dist))
        if dist[k] > eps:
            idx = s + 1 + k
            keep[idx] = True
            stack += [(s, idx), (idx, e)]
    return [tuple(x) for x in a[keep]]


@mcp.tool()
def wha_export_pcb(spell: str, name: str = "", diameter_mm: float = 30.0, min_feature_mm: float = 0.2,
                   raster_px: int = 2000) -> str:
    """Export a spell as PCB silkscreen/copper art: black ink on white, traced to filled vector outlines at real size.
    Writes <name>_pcb.svg (filled, mm units) and <name>_pcb.dxf (closed polylines, mm). diameter_mm is the width of the whole
    1000-unit canvas content box (the default canvas maps 1000 units -> diameter_mm). Thin strokes are reported if below
    min_feature_mm (silkscreen is usually >= 0.15-0.2 mm)."""
    s = _load_spell(spell)
    OUT.mkdir(parents=True, exist_ok=True)
    base = _safe(name or s.get("name") or "spell") + "_pcb"
    svg, _ = build_svg(s, mono=True, size_px=raster_px)
    svg_p, png_p = OUT / f"{base}_raster.svg", OUT / f"{base}_raster.png"
    svg_p.write_text(svg, encoding="utf-8")
    _png_from_svg(svg_p, png_p, raster_px, False)
    img = np.array(Image.open(png_p).convert("L"))
    mask = img < 128
    loops = [_rdp(l, 0.6) for l in _contours(mask)]
    loops = [l for l in loops if len(l) >= 3]
    mm_per_px = diameter_mm / raster_px
    # thin-feature check: erode by half min_feature and see how much ink disappears
    from scipy import ndimage
    r = max(1, int(round(min_feature_mm / mm_per_px / 2)))
    eroded = ndimage.binary_erosion(mask, structure=np.ones((2 * r + 1, 2 * r + 1), bool))
    opened = ndimage.binary_dilation(eroded, structure=np.ones((2 * r + 1, 2 * r + 1), bool))
    lost = float((mask & ~opened).sum()) / max(1, mask.sum())
    # SVG (mm, y down) and DXF (mm, y up)
    path = " ".join("M" + " L".join(f"{x*mm_per_px:.3f},{y*mm_per_px:.3f}" for x, y in l) + " Z" for l in loops)
    svg_out = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{diameter_mm}mm" height="{diameter_mm}mm" '
               f'viewBox="0 0 {diameter_mm} {diameter_mm}"><path d="{path}" fill="black" fill-rule="evenodd"/></svg>')
    (OUT / f"{base}.svg").write_text(svg_out, encoding="utf-8")
    d = ["0\nSECTION\n2\nENTITIES"]
    for l in loops:
        d.append("0\nPOLYLINE\n8\nSILK\n66\n1\n70\n1")
        for x, y in l:
            d.append(f"0\nVERTEX\n8\nSILK\n10\n{x*mm_per_px:.4f}\n20\n{(raster_px-y)*mm_per_px:.4f}\n30\n0")
        d.append("0\nSEQEND\n8\nSILK")
    d.append("0\nENDSEC\n0\nEOF")
    (OUT / f"{base}.dxf").write_text("\n".join(d), encoding="utf-8")
    nverts = sum(len(l) for l in loops)
    return json.dumps({"svg_mm": str(OUT / f"{base}.svg"), "dxf_mm": str(OUT / f"{base}.dxf"), "outline_loops": len(loops),
                       "vertices": nverts, "size_mm": diameter_mm,
                       "thin_feature_ink_fraction_below_min": round(lost, 4),
                       "note": f"{lost*100:.1f}% of the ink is thinner than {min_feature_mm} mm and may not print on silkscreen; "
                               "increase diameter_mm or thicken ring weights/lines if this is above ~2%."}, indent=2)


if __name__ == "__main__":
    mcp.run()

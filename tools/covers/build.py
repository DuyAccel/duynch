"""Draw the cover images of the "Zero Trust in Practice" series.

    uv run --no-project --with fonttools --with brotli python tools/covers/build.py

All four covers are the same map of the lab, taken from the diagrams in the
posts (architecture.d2 above all). The series cover lights every part; each
post lights only the part it builds and leaves the rest as grey outlines, so
the series reads as one system with the focus moving across it. Colours are
the diagram roles: purple = identity (Part 1), orange = edge (Part 2), blue =
mesh (Part 3), green / yellow = stable / canary.

For each cover it writes cover.light.svg (Catppuccin Latte) and
cover.dark.svg (Catppuccin Mocha) into the post bundle; front matter names
the light one (image: "cover.light.svg") and partials/picture.html shows the
one that matches the site's theme. The labels use the site fonts, subset to
the glyphs drawn and embedded, because an SVG shown through <img> cannot load
fonts from the site. Commit the generated SVGs together with this script.
"""

import base64
import io
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[2]
SERIES = ROOT / "content/blog/01-identity-routing-service-mesh"
FONTS = ROOT / "static/fonts"

W, H = 1600, 900
BOX_W, BOX_H = 240, 80

# ---------------------------------------------------------------- the map

NODES = {
    "browser": dict(x=170, y=400, label="Browser", role="person"),
    "gateway": dict(x=550, y=400, label="iam-gateway", role="edge"),
    "o2p": dict(x=550, y=740, label="oauth2-proxy", role="idp"),
    "keycloak": dict(x=970, y=740, label="Keycloak", role="idp"),
    "waypoint": dict(x=970, y=560, label="waypoint", role="mesh"),
    "longhorn": dict(x=1320, y=170, label="longhorn", role="stable"),
    "redis": dict(x=1320, y=270, label="redis-insight", role="stable"),
    "stable": dict(x=1320, y=500, label="stable", role="stable"),
    "canary": dict(x=1320, y=620, label="canary", role="canary"),
}


def left(n):
    return NODES[n]["x"] - BOX_W / 2


def right(n):
    return NODES[n]["x"] + BOX_W / 2


def top(n):
    return NODES[n]["y"] - BOX_H / 2


def bottom(n):
    return NODES[n]["y"] + BOX_H / 2


BUS = 770  # the gateway's way into the mesh turns down here
FORK = 1145  # the waypoint's two routes branch here

# name: (points, colour role, label, label position and anchor)
EDGES = {
    "browser-gateway": dict(
        points=[(222, 400), (left("gateway"), 400)],
        role="flow", label="HTTPS", at=(323, 382, "middle")),
    "gateway-o2p": dict(
        points=[(550, bottom("gateway")), (550, top("o2p"))],
        role="auth", label="ext_authz", at=(568, 578, "start")),
    "o2p-keycloak": dict(
        points=[(right("o2p"), 740), (left("keycloak"), 740)],
        role="auth", label="OIDC + PKCE", at=(760, 722, "middle")),
    "keycloak-waypoint": dict(
        points=[(970, top("keycloak")), (970, bottom("waypoint"))],
        role="tunnel", label="JWKS", at=(988, 658, "start"), dash=True),
    # internal tools leave from the top, the mesh from the right: different
    # colours never share a segment
    "gateway-longhorn": dict(
        points=[(550, top("gateway")), (550, 170), (left("longhorn"), 170)],
        role="ok"),
    "gateway-redis": dict(
        points=[(550, top("gateway")), (550, 270), (left("redis"), 270)],
        role="ok"),
    "gateway-waypoint": dict(
        points=[(right("gateway"), 400), (BUS, 400), (BUS, 560), (left("waypoint"), 560)],
        role="tunnel", label="HBONE + JWT", at=(BUS + 18, 488, "start")),
    "waypoint-fork": dict(
        points=[(right("waypoint"), 560), (FORK, 560)],
        role="tunnel", arrow=False),
    "waypoint-stable": dict(
        points=[(FORK, 560), (FORK, 500), (left("stable"), 500)],
        role="ok"),
    "waypoint-canary": dict(
        points=[(FORK, 560), (FORK, 620), (left("canary"), 620)],
        role="hot"),
}

# Text next to a node rather than on an edge, where the edge is too short.
NOTES = {
    "canary": dict(text="early_access = true", at=(1320, 694), role="hot"),
}

BADGES = {1: "o2p", 2: "gateway", 3: "waypoint"}  # series part -> node it sits on
BADGE_ROLE = {1: "idp", 2: "edge", 3: "mesh"}

# ---------------------------------------------------------------- the covers

ALL_NODES = set(NODES)
ALL_EDGES = set(EDGES)

COVERS = {
    SERIES: dict(
        title="Zero Trust in Practice: the lab",
        desc="A browser reaches iam-gateway, which checks the session with oauth2-proxy and Keycloak, "
             "lets it through to internal tools, and tunnels requests for demo-app to the waypoint, "
             "which sends early_access users to canary and everyone else to stable.",
        nodes=ALL_NODES, edges=ALL_EDGES, notes=set(), labels=False, badges={1, 2, 3}, focal=None),
    SERIES / "01-00-identity-foundation": dict(
        title="Part 1: identity foundation",
        desc="oauth2-proxy signs users in against Keycloak with OIDC and PKCE; the rest of the lab is drawn in grey.",
        nodes={"o2p", "keycloak"}, edges={"o2p-keycloak"}, notes=set(),
        labels=True, badges={1}, focal="o2p"),
    SERIES / "01-01-centralized-authorzation": dict(
        title="Part 2: centralized authorization",
        desc="iam-gateway asks oauth2-proxy (ext_authz) about every request before it reaches the internal tools; "
             "the rest of the lab is drawn in grey.",
        nodes={"browser", "gateway", "o2p", "longhorn", "redis"},
        edges={"browser-gateway", "gateway-o2p", "gateway-longhorn", "gateway-redis"}, notes=set(),
        labels=True, badges={2}, focal="gateway"),
    SERIES / "01-02-advanced-routing": dict(
        title="Part 3: identity-based routing",
        desc="The waypoint verifies the JWT with Keycloak's keys and routes early_access users to canary, "
             "everyone else to stable; the rest of the lab is drawn in grey.",
        nodes={"waypoint", "stable", "canary"},
        edges={"gateway-waypoint", "keycloak-waypoint", "waypoint-fork", "waypoint-stable", "waypoint-canary"},
        notes={"canary"}, labels=True, badges={3}, focal="waypoint"),
}

# ---------------------------------------------------------------- palettes

# Same values as tools/d2/theme-{light,dark}.d2, so covers match the diagrams.
THEMES = {
    "light": dict(
        bg="#e6e9ef", zone="#bcc0cc", zone_text="#8c8fa1",
        dim_fill="#eceef3", dim_line="#c3c7d1", dim_text="#8c8fa1",
        text="#4c4f69", badge_text="#ffffff",
        fill=dict(person="#ffffff", edge="#fee8da", idp="#ede1fd", mesh="#dde8fd",
                  stable="#e2f1df", canary="#faeedd"),
        line=dict(person="#6c6f85", edge="#fe640b", idp="#8839ef", mesh="#1e66f5",
                  stable="#40a02b", canary="#df8e1d",
                  flow="#7c7f93", auth="#8839ef", tunnel="#1e66f5", ok="#40a02b", hot="#df8e1d"),
        note=dict(hot="#b3740f"),
    ),
    "dark": dict(
        bg="#24273a", zone="#45475a", zone_text="#7f849c",
        dim_fill="#272a3d", dim_line="#45475a", dim_text="#7f849c",
        text="#cdd6f4", badge_text="#1e1e2e",
        fill=dict(person="#313244", edge="#4a3c40", idp="#413956", mesh="#333c57",
                  stable="#394545", canary="#4a4548"),
        line=dict(person="#a6adc8", edge="#fab387", idp="#cba6f7", mesh="#89b4fa",
                  stable="#a6e3a1", canary="#f9e2af",
                  flow="#9399b2", auth="#cba6f7", tunnel="#89b4fa", ok="#a6e3a1", hot="#f9e2af"),
        note=dict(hot="#f9e2af"),
    ),
}

ZONE_LABEL = "Kubernetes · Istio ambient"

# ---------------------------------------------------------------- fonts

SANS = "be-vietnam-pro-latin-600-normal.woff2"
SANS_BOLD = "be-vietnam-pro-latin-700-normal.woff2"
MONO = "jetbrains-mono-latin-400-700-normal.woff2"


def font_face(family, file, weight, text):
    """@font-face with the font cut down to the characters in text."""
    font = TTFont(FONTS / file)
    options = subset.Options()
    options.flavor = "woff2"
    options.layout_features = ["kern", "liga"]
    options.name_IDs = []
    options.notdef_outline = False
    sub = subset.Subsetter(options)
    sub.populate(text="".join(sorted(set(text))))
    sub.subset(font)
    buf = io.BytesIO()
    font.flavor = "woff2"
    font.save(buf)
    data = base64.b64encode(buf.getvalue()).decode()
    return (f"@font-face{{font-family:{family};font-weight:{weight};"
            f"src:url(data:font/woff2;base64,{data}) format('woff2')}}")


def font_css(cover):
    sans = ZONE_LABEL + "".join(n["label"] for n in NODES.values())
    mono = "".join(e.get("label", "") for e in EDGES.values()) + "".join(n["text"] for n in NOTES.values())
    digits = "".join(str(b) for b in cover["badges"])
    faces = [font_face("CoverSans", SANS, 600, sans), font_face("CoverMono", MONO, 400, mono)]
    if digits:
        faces.append(font_face("CoverBadge", SANS_BOLD, 700, digits))
    return "\n".join(faces)

# ---------------------------------------------------------------- drawing


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def path_d(points, r=14):
    """Polyline with rounded corners."""
    d = [f"M{points[0][0]:g},{points[0][1]:g}"]
    for i in range(1, len(points) - 1):
        (x0, y0), (x1, y1), (x2, y2) = points[i - 1], points[i], points[i + 1]

        def toward(ax, ay, bx, by, dist):
            length = max(abs(bx - ax), abs(by - ay))
            k = min(dist, length / 2) / length
            return ax + (bx - ax) * k, ay + (by - ay) * k

        ax, ay = toward(x1, y1, x0, y0, r)
        bx, by = toward(x1, y1, x2, y2, r)
        d.append(f"L{ax:g},{ay:g} Q{x1:g},{y1:g} {bx:g},{by:g}")
    d.append(f"L{points[-1][0]:g},{points[-1][1]:g}")
    return " ".join(d)


def person(x, y, fill, line, width):
    # head and shoulders, centred on the edge that leaves it
    return (f'<circle cx="{x}" cy="{y - 26}" r="22" fill="{fill}" stroke="{line}" stroke-width="{width}"/>'
            f'<path d="M{x - 44},{y + 44} C{x - 44},{y + 14} {x - 24},{y + 4} {x},{y + 4} '
            f'C{x + 24},{y + 4} {x + 44},{y + 14} {x + 44},{y + 44} Z" '
            f'fill="{fill}" stroke="{line}" stroke-width="{width}" stroke-linejoin="round"/>')


def render(cover, theme):
    t = THEMES[theme]
    out = []
    add = out.append

    lit_edges = [e for e in EDGES if e in cover["edges"]]
    markers = sorted({EDGES[e]["role"] for e in lit_edges if EDGES[e].get("arrow", True)})

    add(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-labelledby="cover-title cover-desc">')
    add(f'<title id="cover-title">{esc(cover["title"])}</title>')
    add(f'<desc id="cover-desc">{esc(cover["desc"])}</desc>')
    add("<defs><style>")
    add(font_css(cover))
    add(".s{font-family:CoverSans,system-ui,sans-serif;font-weight:600}"
        ".m{font-family:CoverMono,ui-monospace,monospace;font-weight:400}"
        ".b{font-family:CoverBadge,system-ui,sans-serif;font-weight:700}")
    add("</style>")
    for role in markers:
        add(f'<marker id="arrow-{role}" viewBox="0 0 18 18" refX="16" refY="9" markerWidth="18" '
            f'markerHeight="18" markerUnits="userSpaceOnUse" orient="auto">'
            f'<path d="M1,2 L17,9 L1,16 Z" fill="{t["line"][role]}"/></marker>')
    add("</defs>")

    add(f'<rect width="{W}" height="{H}" fill="{t["bg"]}"/>')
    add('<g transform="translate(-22 0)">')  # centre the drawing, which is wider on the right

    # cluster outline: everything but the browser
    add(f'<rect x="330" y="84" width="1210" height="746" rx="22" fill="none" stroke="{t["zone"]}" '
        f'stroke-width="2" stroke-dasharray="7 9"/>')
    add(f'<text class="s" x="362" y="130" font-size="22" fill="{t["zone_text"]}">{esc(ZONE_LABEL)}</text>')

    # edges: grey ones first, so a lit edge sharing a segment draws on top
    for name in [e for e in EDGES if e not in cover["edges"]] + lit_edges:
        e = EDGES[name]
        lit = name in cover["edges"]
        colour = t["line"][e["role"]] if lit else t["dim_line"]
        attrs = f'stroke="{colour}" stroke-width="{3 if lit else 2.5}" fill="none" stroke-linecap="round" stroke-linejoin="round"'
        if e.get("dash"):
            attrs += ' stroke-dasharray="9 9"'
        if lit and e.get("arrow", True):
            attrs += f' marker-end="url(#arrow-{e["role"]})"'
        add(f'<path d="{path_d(e["points"])}" {attrs}/>')

    # nodes
    for name, n in NODES.items():
        lit = name in cover["nodes"]
        role = n["role"]
        fill = t["fill"][role] if lit else t["dim_fill"]
        line = t["line"][role] if lit else t["dim_line"]
        text = t["text"] if lit else t["dim_text"]
        width = 4 if name == cover["focal"] else (2.5 if lit else 2)
        if role == "person":
            add(person(n["x"], n["y"], fill, line, width))
            add(f'<text class="s" x="{n["x"]}" y="{n["y"] + 86}" font-size="27" text-anchor="middle" '
                f'fill="{text}">{esc(n["label"])}</text>')
            continue
        add(f'<rect x="{left(name):g}" y="{top(name):g}" width="{BOX_W}" height="{BOX_H}" rx="12" '
            f'fill="{fill}" stroke="{line}" stroke-width="{width}"/>')
        add(f'<text class="s" x="{n["x"]}" y="{n["y"] + 10}" font-size="28" text-anchor="middle" '
            f'fill="{text}">{esc(n["label"])}</text>')

    # labels of lit edges, and notes
    if cover["labels"]:
        for name in lit_edges:
            e = EDGES[name]
            if "label" in e:
                x, y, anchor = e["at"]
                add(f'<text class="m" x="{x}" y="{y}" font-size="21" text-anchor="{anchor}" '
                    f'fill="{t["line"][e["role"]]}">{esc(e["label"])}</text>')
    for name in cover["notes"]:
        note = NOTES[name]
        x, y = note["at"]
        add(f'<text class="m" x="{x}" y="{y}" font-size="21" text-anchor="middle" '
            f'fill="{t["note"][note["role"]]}">{esc(note["text"])}</text>')

    # part numbers, on the corner of the node each part is about
    for part in sorted(cover["badges"]):
        node = BADGES[part]
        cx, cy = left(node) + 2, top(node) + 2
        add(f'<circle cx="{cx:g}" cy="{cy:g}" r="21" fill="{t["line"][BADGE_ROLE[part]]}" '
            f'stroke="{t["bg"]}" stroke-width="4"/>')
        add(f'<text class="b" x="{cx:g}" y="{cy + 8:g}" font-size="22" text-anchor="middle" '
            f'fill="{t["badge_text"]}">{part}</text>')

    add("</g></svg>")
    return "\n".join(out) + "\n"


def main():
    for bundle, cover in COVERS.items():
        for theme in THEMES:
            target = bundle / f"cover.{theme}.svg"
            target.write_text(render(cover, theme), encoding="utf-8")
            print(f"wrote {target.relative_to(ROOT)} ({target.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()

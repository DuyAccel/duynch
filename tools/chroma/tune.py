#!/usr/bin/env python3
"""Generate assets/scss/_chroma.scss: Catppuccin syntax colors tuned for contrast.

Catppuccin Latte's syntax colors are made for an editor, not for small text in
a blog: on a light code background most of them sit between 1.8:1 and 4.5:1
(strings 2.8:1, comments 2.1:1). This script keeps each color's hue and chroma
but moves its OKLCH lightness until it reaches a minimum contrast ratio against
the code-block background, for both themes.

    python3 tools/chroma/tune.py > assets/scss/_chroma.scss

Keep LIGHT_BG / DARK_BG equal to --code-bg in assets/scss/main.scss.
"""
import math
import re
import subprocess

LIGHT_BG = "#f6f7f9"   # --code-bg, light
DARK_BG = "#181825"    # --code-bg, dark (Mocha mantle)

# Minimum contrast per token family. Plain text stays as Catppuccin made it.
TARGETS = {
    "string": 6.0,
    "comment": 5.0,
    "default": 5.0,
    "line-number": 3.2,   # decoration, not content
}
FAMILY = {
    **{k: "string" for k in "s sa sb sc dl sd s2 se sh si sx sr s1 ss gi".split()},
    **{k: "comment" for k in "c ch cm c1 cs cp cpf".split()},
    **{k: "line-number" for k in "lnt ln".split()},
}
# YAML block scalars ("key: |") and heredocs come out as doc strings, which
# Catppuccin paints like comments. They are real values: show them as strings.
SAME_AS = {"sd": "s", "sh": "s", "ch": "c"}


# --- colour maths (sRGB <-> OKLab), WCAG contrast -------------------------

def hex_to_rgb(h):
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def rgb_to_hex(rgb):
    return "#" + "".join(f"{round(max(0, min(1, c)) * 255):02x}" for c in rgb)


def to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def to_srgb(c):
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def luminance(h):
    r, g, b = (to_linear(c) for c in hex_to_rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def hex_to_oklch(h):
    r, g, b = (to_linear(c) for c in hex_to_rgb(h))
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l, m, s = (math.copysign(abs(v) ** (1 / 3), v) for v in (l, m, s))
    L = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s
    A = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
    B = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
    return L, math.hypot(A, B), math.atan2(B, A)


def oklch_to_rgb(L, C, H):
    A, B = C * math.cos(H), C * math.sin(H)
    l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3
    m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3
    s = (L - 0.0894841775 * A - 1.2914855480 * B) ** 3
    r = 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    b = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return [to_srgb(c) if c > 0 else 0 for c in (r, g, b)], all(-1e-4 <= c <= 1 + 1e-4 for c in (r, g, b))


def oklch_to_hex(L, C, H):
    while True:  # reduce chroma until the colour fits in sRGB
        rgb, ok = oklch_to_rgb(L, C, H)
        if ok or C < 1e-3:
            return rgb_to_hex(rgb)
        C *= 0.97


def tune(color, bg, target):
    """Move lightness away from the background until contrast >= target."""
    if contrast(color, bg) >= target:
        return color
    L, C, H = hex_to_oklch(color)
    darker = luminance(bg) > 0.5
    lo, hi = (0.0, L) if darker else (L, 1.0)
    for _ in range(40):
        mid = (lo + hi) / 2
        ok = contrast(oklch_to_hex(mid, C, H), bg) >= target
        if darker:
            lo, hi = (mid, hi) if ok else (lo, mid)
        else:
            lo, hi = (lo, mid) if ok else (mid, hi)
    return oklch_to_hex(lo if darker else hi, C, H)


# --- generate ---------------------------------------------------------------

def rules(style):
    css = subprocess.run(["hugo", "gen", "chromastyles", f"--style={style}"],
                         check=True, capture_output=True, text=True).stdout
    out = []
    for line in css.splitlines():
        m = re.match(r"/\*\s*(\w+)\s*\*/\s*(.+?)\s*\{(.*)\}\s*$", line.strip())
        if not m or m.group(1) in ("Background", "PreWrapper"):
            continue  # background and base colour come from main.scss
        out.append((m.group(2).strip(), m.group(3).strip().rstrip(";")))
    return out


def theme(style, scope, bg):
    parsed = rules(style)
    by_class = {}
    for sel, body in parsed:
        k = re.fullmatch(r"\.chroma \.(\w+)", sel)
        if k:
            by_class[k.group(1)] = body
    lines = []
    for sel, body in parsed:
        k = re.fullmatch(r"\.chroma \.(\w+)", sel)
        cls = k.group(1) if k else None
        if cls in SAME_AS and SAME_AS[cls] in by_class:
            # take colour (and italic) from the token it should look like
            src = by_class[SAME_AS[cls]]
            body = re.sub(r"(?<![-\w])color:#[0-9a-fA-F]{6}",
                          re.search(r"(?<![-\w])color:#[0-9a-fA-F]{6}", src).group(0), body)
            body = re.sub(r";?font-style:italic", "", body)
            if "font-style:italic" in src:
                body += ";font-style:italic"
        target = TARGETS[FAMILY.get(cls, "default")]
        body = re.sub(r"(?<![-\w])color:(#[0-9a-fA-F]{6})",
                      lambda m: "color:" + tune(m.group(1).lower(), bg, target), body)
        selector = ", ".join(f"{scope} {s.strip()}" for s in sel.split(","))
        lines.append(f"{selector} {{ {body} }}")
    return lines


def main():
    print("// GENERATED by tools/chroma/tune.py - do not edit by hand.")
    print("// Catppuccin Latte (light) and Mocha (dark) syntax colours, each moved in")
    print("// OKLCH lightness to reach a minimum contrast on the code background:")
    print(f"// strings {TARGETS['string']}:1, comments {TARGETS['comment']}:1, other tokens {TARGETS['default']}:1.")
    print(f"// Backgrounds: light {LIGHT_BG}, dark {DARK_BG} (--code-bg in main.scss).")
    print("// YAML block scalars and heredocs use the string colour, not the comment one.")
    print()
    print("// latte")
    print("\n".join(theme("catppuccin-latte", ':root:not([data-theme="dark"])', LIGHT_BG)))
    print()
    print("// mocha")
    print("\n".join(theme("catppuccin-mocha", '[data-theme="dark"]', DARK_BG)))


if __name__ == "__main__":
    main()

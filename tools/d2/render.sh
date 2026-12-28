#!/usr/bin/env bash
# Render the D2 diagrams of the blog into theme-aware SVGs.
#
#   tools/d2/render.sh                      # every content/**/diagrams/*.d2
#   tools/d2/render.sh path/to/foo.d2 ...   # only these files
#   PREVIEW_DIR=/tmp/x tools/d2/render.sh   # also write PNG previews to /tmp/x
#
# A diagram can pass extra CLI flags with a comment line in its source, e.g.
#   # render-flags: --sequence-width 880
#
# For each foo.d2 it writes foo.light.svg (Catppuccin Latte) and foo.dark.svg
# (Catppuccin Mocha) next to the source. The {{< d2 >}} shortcode shows the one
# that matches the site's current theme. The .d2 sources never get published
# (see ignoreFiles in hugo.yaml); commit the generated SVGs with them.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
THEMES="$ROOT/tools/d2"
D2_VERSION="${D2_VERSION:-0.12.0}"

# Same D2 release as the Claude Code d2 plugin; falls back to uvx when the
# local binary is a different version.
if command -v d2 >/dev/null 2>&1 && [[ "$(d2 --version)" == "v${D2_VERSION}" ]]; then
  D2=(d2)
else
  D2=(uvx "d2lang==${D2_VERSION}")
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if (($#)); then
  files=("$@")
else
  mapfile -t files < <(find "$ROOT/content" -path '*/diagrams/*.d2' | sort)
fi

for src in "${files[@]}"; do
  dir="$(cd "$(dirname "$src")" && pwd)"
  name="$(basename "$src" .d2)"
  read -r -a extra <<<"$(sed -n 's/^# render-flags: *//p' "$src" | head -n 1)"
  for mode in light dark; do
    combined="$tmp/$name.$mode.d2"
    cat "$THEMES/theme-$mode.d2" "$src" >"$combined"
    if ! out="$("${D2[@]}" --omit-version --scale 1 "${extra[@]}" "$combined" "$tmp/$name.$mode.svg" 2>&1)"; then
      printf '%s\n' "$out" >&2
      echo "render failed: $src ($mode)" >&2
      exit 1
    fi
    grep -v '^success' <<<"$out" >&2 || true
    install -m 644 "$tmp/$name.$mode.svg" "$dir/$name.$mode.svg"
  done
  if [[ -n "${PREVIEW_DIR:-}" ]]; then
    mkdir -p "$PREVIEW_DIR"
    for mode in light dark; do
      "${D2[@]}" --omit-version --scale 0.6 "${extra[@]}" "$tmp/$name.$mode.d2" "$PREVIEW_DIR/$name.$mode.png" >/dev/null 2>&1
    done
  fi
  echo "rendered ${src#"$ROOT"/} -> $name.{light,dark}.svg"
done

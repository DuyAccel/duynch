#!/usr/bin/env bash
# Run the checks of .github/workflows on this machine, before pushing.
#
#   tools/ci-local.sh               # the files `git add -A` would commit
#   tools/ci-local.sh --ref HEAD    # exactly a commit (git archive), as CI sees it
#
# Steps, in CI's order; the first failure stops the run:
#   1. Gitleaks: secrets in the files            (CI: gitleaks-action)
#   2. Trivy fs: vulnerable dependencies, secrets (CI: Trivy FS Scan)
#   3. Docker build: Hugo, error pages, nginx -t  (CI: Build Docker image)
#   4. Trivy image: fixed HIGH/CRITICAL CVEs      (CI: Trivy Image Scan)
#   5. Smoke test, not in CI: the image runs as the cluster runs it (user
#      10001, read-only root, /tmp in memory); redirects, error pages and the
#      Server header behave; every page, image, font, script and stylesheet
#      linked from the site answers 200.
#
# The build starts from a copy of the files git tracks, so build output and
# caches (public/, resources/_gen/) and anything .gitignore skips are left out,
# as on a CI checkout. Base images are pulled again and no build cache is used,
# so security updates match what CI would install today.
#
# Needs podman or docker (ENGINE=docker to choose), git, python3 and curl.
# Gitleaks and Trivy run from their official images; Trivy's database stays in
# the volume "trivy-cache" between runs. PORT (default 18080) is the local port
# of the smoke test.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENGINE="${ENGINE:-$(command -v podman >/dev/null 2>&1 && echo podman || echo docker)}"
PORT="${PORT:-18080}"
IMAGE="localhost/duynch:ci-local"
CONTAINER="duynch-ci-local"
TRIVY_IMAGE="ghcr.io/aquasecurity/trivy:latest"
GITLEAKS_IMAGE="ghcr.io/gitleaks/gitleaks:latest"
# Same severity gate as the workflow.
TRIVY_GATE=(--exit-code 1 --ignore-unfixed --pkg-types os,library --severity CRITICAL,HIGH)

REF=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ref) REF="${2:?--ref needs a commit}"; shift 2 ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/duynch-ci.XXXXXX")"
SRC="$WORK/src"
mkdir "$SRC"
cleanup() {
  "$ENGINE" rm -f "$CONTAINER" >/dev/null 2>&1 || true
  "$ENGINE" rmi -f "$IMAGE" >/dev/null 2>&1 || true
  [[ "$WORK" == */duynch-ci.* ]] && rm -rf -- "$WORK"
}
trap cleanup EXIT

cd "$ROOT"
if [[ -n "$REF" ]]; then
  step "Source: $(git rev-parse --short "$REF") (git archive)"
  git archive "$REF" | tar -x -C "$SRC"
else
  step "Source: working tree, files git would commit"
  # Tracked and new files, minus deletions not yet staged and anything ignored.
  git ls-files -z --cached --others --exclude-standard \
    | while IFS= read -r -d '' f; do [[ -e "$f" ]] && printf '%s\0' "$f"; done \
    | tar --null -T - -cf - | tar -x -C "$SRC"
  ignored="$(git ls-files --others --ignored --exclude-standard --directory \
    -- archetypes assets content data i18n layouts nginx static tools)"
  if [[ -n "$ignored" ]]; then
    echo "note: .gitignore skips these, so they are not built (CI will not have them either):"
    sed 's/^/  /' <<<"$ignored"
  fi
fi

step "Gitleaks: secrets"
"$ENGINE" run --rm -v "$SRC:/src:ro" "$GITLEAKS_IMAGE" dir /src --redact --no-banner

step "Trivy fs: dependencies and secrets"
"$ENGINE" run --rm -v trivy-cache:/root/.cache -v "$SRC:/src:ro" "$TRIVY_IMAGE" \
  fs --quiet "${TRIVY_GATE[@]}" /src

step "Build image ($ENGINE)"
"$ENGINE" build --pull --no-cache -t "$IMAGE" "$SRC"

step "Trivy image: HIGH/CRITICAL with a fix"
quiet=(); [[ "$(basename "$ENGINE")" == podman ]] && quiet=(-q)
"$ENGINE" save "${quiet[@]}" -o "$WORK/image.tar" "$IMAGE"
"$ENGINE" run --rm -v trivy-cache:/root/.cache -v "$WORK:/scan:ro" "$TRIVY_IMAGE" \
  image --quiet "${TRIVY_GATE[@]}" --input /scan/image.tar

step "Smoke test on http://127.0.0.1:$PORT (user 10001, read-only root)"
"$ENGINE" run -d --name "$CONTAINER" --user 10001 --read-only \
  --tmpfs /tmp:rw,mode=1777 -p "127.0.0.1:$PORT:8080" "$IMAGE" >/dev/null
for _ in $(seq 50); do
  curl -fs -o /dev/null "http://127.0.0.1:$PORT/" && break
  sleep 0.2
done
if ! python3 -I - "http://127.0.0.1:$PORT" <<'PY'
import http.client, re, sys, urllib.parse
from html.parser import HTMLParser

base = urllib.parse.urlsplit(sys.argv[1])
SITE_HOSTS = {"duynch.com", "www.duynch.com"}   # absolute links (canonical, hreflang) count as internal
failures = []

def request(method, path, headers=None, body=None):
    conn = http.client.HTTPConnection(base.hostname, base.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict((k.lower(), v) for k, v in resp.getheaders()), resp.read()
    finally:
        conn.close()

def expect(name, ok):
    print(("  ok    " if ok else "  FAIL  ") + name)
    if not ok:
        failures.append(name)

# Behaviour nginx/default.conf promises.
s, h, b = request("GET", "/")
expect("GET / is 200", s == 200)
expect("Server header has no version", h.get("server") == "nginx")
s, h, _ = request("GET", "/blog")
expect("/blog redirects to the relative /blog/", s == 301 and h.get("location") == "/blog/")
s, _, b = request("GET", "/ci-local-missing")
expect("unknown URL: 404 with the Vietnamese error page",
       s == 404 and b"error-code" in b and re.search(rb'lang="?vi', b) is not None)
s, _, b = request("GET", "/en/ci-local-missing")
expect("unknown /en/ URL: 404 with the English error page",
       s == 404 and b"error-code" in b and re.search(rb'lang="?en', b) is not None)
s, _, b = request("POST", "/", body=b"x")
expect("POST / is 405 with the site's page", s == 405 and b"error-code" in b)
s, _, _ = request("GET", "/errors/404.html")
expect("/errors/ pages are not reachable directly", s == 404)

# Crawl: every internal link and asset answers 200.
class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []
    def handle_starttag(self, tag, attrs):
        for k, v in attrs:
            if not v:
                continue
            if k in ("href", "src"):
                self.found.append(v)
            elif k == "srcset":
                self.found += [part.split()[0] for part in v.split(",") if part.strip()]

def internal(url, page):
    u = urllib.parse.urlsplit(urllib.parse.urljoin(page, url))
    if u.scheme not in ("", "http", "https") or (u.netloc and u.netloc not in SITE_HOSTS | {base.netloc}):
        return None
    path = urllib.parse.quote(urllib.parse.unquote(u.path or "/"), safe="/")
    return path + ("?" + u.query if u.query else "")

seen, queue, referrer, pages = set(), ["/", "/en/"], {}, 0
while queue and len(seen) < 5000:
    path = queue.pop()
    if path in seen:
        continue
    seen.add(path)
    s, h, body = request("GET", path)
    if s != 200:
        failures.append(f"{path} is {s} (linked from {referrer.get(path, 'start')})")
        print(f"  FAIL  {path} is {s}, linked from {referrer.get(path, 'start')}")
        continue
    if h.get("content-type", "").startswith("text/html"):
        pages += 1
        parser = Links()
        parser.feed(body.decode("utf-8", "replace"))
        for link in parser.found:
            target = internal(link, path)
            if target and target not in seen:
                referrer.setdefault(target, path)
                queue.append(target)
print(f"  ok    crawled {pages} pages and {len(seen) - pages} other files" if not failures
      else f"  {len(failures)} failure(s)")
sys.exit(1 if failures else 0)
PY
then
  echo; echo "nginx errors (last 10):"
  "$ENGINE" logs "$CONTAINER" 2>&1 | grep -E '\[(warn|error|crit|alert|emerg)\]' | tail -10 | sed 's/^/  /' || true
  exit 1
fi

step "All checks passed"

"""External Mini App smoke probe: verify complete HTML, CSS, JS, and health responses."""

import json
import os
import re
import sys
from urllib.parse import urljoin
from urllib.request import Request, urlopen

MAX_RESPONSE = 3_000_000


def fetch(url: str) -> bytes:
    request = Request(
        url,
        headers={"Accept-Encoding": "identity", "User-Agent": "Vendora-MiniApp-Monitor/1.0"},
    )
    with urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"{url}: HTTP {response.status}")
        content = response.read(MAX_RESPONSE + 1)
        if len(content) > MAX_RESPONSE:
            raise RuntimeError(f"{url}: response too large")
        declared = response.headers.get("Content-Length")
        if declared and int(declared) != len(content):
            raise RuntimeError(f"{url}: incomplete response ({len(content)} vs {declared})")
        return content


def asset_url(page: str, fragment: str, attribute: str) -> str:
    match = re.search(
        rf'<{fragment}[^>]*?{attribute}="([^"]+)"',
        page,
    )
    if not match:
        raise RuntimeError(f"Could not locate {attribute} for {fragment}")
    return match.group(1)


def check(base: str) -> None:
    base = base.rstrip("/") + "/"
    health = json.loads(fetch(urljoin(base, "healthz")))
    if health.get("status") != "ok":
        raise RuntimeError("Mini App /healthz is not healthy")

    page = fetch(base).decode("utf-8")
    if "Vendora" not in page:
        raise RuntimeError("Missing Vendora HTML page")

    css_path = asset_url(page, 'link id="vendora-styles"', "href")
    js_path = asset_url(page, 'script id="vendora-app"', "src")
    if "?v=" not in css_path or "?v=" not in js_path:
        raise RuntimeError("Static assets are not fingerprinted")

    css = fetch(urljoin(base, css_path)).decode("utf-8")
    js = fetch(urljoin(base, js_path)).decode("utf-8")
    if len(css) < 10_000 or ":root" not in css or ".sidebar" not in css:
        raise RuntimeError("Incomplete or unexpected CSS")
    if len(js) < 5_000 or "function start()" not in js:
        raise RuntimeError("Incomplete or unexpected entry JavaScript")

    print(f"Mini App OK: HTML, CSS ({len(css)} chars), JS ({len(js)} chars), health")


if __name__ == "__main__":
    try:
        check(os.getenv("VENDORA_MINIAPP_URL", "https://app.getvendora.tech"))
    except Exception as exc:
        print(f"Mini App check FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

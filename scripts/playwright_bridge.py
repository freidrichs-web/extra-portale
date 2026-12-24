import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote
from playwright.sync_api import sync_playwright

HOST = "127.0.0.1"
PORT = 8000
BASE_URL = os.environ.get("PORTAL_BASE_URL", "https://www.immobiliare.it").rstrip("/")
PROXY_URL = (os.environ.get("MOTORE_PROXY") or os.environ.get("IMMOBILIARE_IT_PROXY") or "").strip() or None


def parse_proxy(raw):
    if not raw:
        return None
    p = urlparse(raw if "://" in raw else f"http://{raw}")
    cfg = {"server": f"{p.scheme}://{p.hostname}:{p.port}" if p.port else f"{p.scheme}://{p.hostname}"}
    if p.username:
        cfg["username"] = p.username
    if p.password:
        cfg["password"] = p.password
    return cfg


class BridgeState:
    def __init__(self):
        self.pw = sync_playwright().start()
        headless = os.environ.get("PLAYWRIGHT_HEADLESS", "0") == "1"
        kwargs = {"headless": headless}
        proxy_cfg = parse_proxy(PROXY_URL)
        if proxy_cfg:
            kwargs["proxy"] = proxy_cfg
        self.browser = self.pw.chromium.launch(**kwargs)
        self.context = self.browser.new_context(
            locale="it-IT",
            timezone_id="Europe/Rome",
            viewport={"width": 1280, "height": 720},
        )
        self.page = self.context.new_page()

    def get_json_via_browser(self, path_and_query):
        url = f"{BASE_URL}{path_and_query}"
        resp = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        status = resp.status if resp else 502
        html = self.page.content()
        lower = html.lower()
        if status in (403, 429, 503) or "datadome" in lower or "captcha" in lower:
            try:
                self.page.screenshot(path="debug_blocked.png")
                with open("debug_blocked.html", "w", encoding="utf-8") as f:
                    f.write(html)
            except Exception:
                pass
            return status, {"error": "blocked / anti-bot"}
        txt = self.page.evaluate("() => document.body ? document.body.innerText : ''")
        try:
            return status, json.loads(txt)
        except Exception:
            return status, {"results": [], "total_pages": 1, "raw_status": status}

    def close(self):
        for obj in (self.context, self.browser):
            try:
                obj.close()
            except Exception:
                pass
        try:
            self.pw.stop()
        except Exception:
            pass


STATE = None


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._send(200, {"status": "ok"})
            return
        if parsed.path in ("/locations/autocomplete", "/properties/search"):
            qs = parse_qs(parsed.query)
            if parsed.path == "/locations/autocomplete":
                q = quote((qs.get("query") or [""])[0])
                lim = (qs.get("limit") or ["20"])[0]
                code, data = STATE.get_json_via_browser(f"/api/v1/locations/autocomplete?query={q}&limit={lim}")
            else:
                loc = quote((qs.get("location") or [""])[0])
                contract = quote((qs.get("contract") or ["sale"])[0])
                category = quote((qs.get("category") or ["residential"])[0])
                page = (qs.get("page") or ["1"])[0]
                code, data = STATE.get_json_via_browser(
                    f"/search-list/?location={loc}&contract={contract}&category={category}&page={page}"
                )
            self._send(code if code in (200, 400, 403, 404, 429, 503) else 502, data)
            return
        self._send(404, {"error": "not found"})

    def log_message(self, *args):
        return


def main():
    global STATE
    STATE = BridgeState()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    finally:
        server.shutdown()
        STATE.close()


if __name__ == "__main__":
    main()

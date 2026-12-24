import json
import os
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote
from playwright.sync_api import sync_playwright

HOST = "127.0.0.1"
PORT = int(os.environ.get("BRIDGE_PORT", "8000"))
BASE_URL = os.environ.get("PORTAL_BASE_URL", "https://www.immobiliare.it").rstrip("/")
PROXY_URL = (
    os.environ.get("MOTORE_PROXY")
    or os.environ.get("IMMOBILIARE_IT_PROXY")
    or os.environ.get("PROXY_ANNUNCI")
    or ""
).strip() or None

LOG_PATH = os.environ.get("BRIDGE_LOG_PATH", "bridge_debug.log")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CHROMIUM_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-blink-features=AutomationControlled",
]


class TeeStream:
    def __init__(self, primary, log_file):
        self.primary = primary
        self.log_file = log_file

    def write(self, data):
        if not data:
            return 0
        try:
            self.primary.write(data)
            self.primary.flush()
        except Exception:
            pass
        try:
            self.log_file.write(data)
            self.log_file.flush()
        except Exception:
            pass
        return len(data)

    def flush(self):
        for s in (self.primary, self.log_file):
            try:
                s.flush()
            except Exception:
                pass


def setup_logging():
    try:
        log_f = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
        sys.stdout = TeeStream(sys.stdout, log_f)
        sys.stderr = TeeStream(sys.stderr, log_f)
    except Exception:
        pass


def log_err(msg):
    print(f"[playwright_bridge] {msg}", file=sys.stderr, flush=True)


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
        self.lock = threading.Lock()
        self.warmed_up = False
        self.pw = None
        self.browser = None
        self.context = None
        self.page = None
        self._launch_browser()

    def _launch_browser(self):
        self.pw = sync_playwright().start()
        headless = os.environ.get("PLAYWRIGHT_HEADLESS", "0") == "1"
        kwargs = {
            "headless": headless,
            "args": list(CHROMIUM_ARGS),
        }
        proxy_cfg = parse_proxy(PROXY_URL)
        log_err(f"avvio headless={headless} proxy_configured={bool(proxy_cfg)}")
        if proxy_cfg:
            kwargs["proxy"] = proxy_cfg
        self.browser = self.pw.chromium.launch(**kwargs)
        self.browser.on("disconnected", lambda: log_err("evento: browser disconnected"))
        self.context = self.browser.new_context(
            user_agent=USER_AGENT,
            locale="it-IT",
            timezone_id="Europe/Rome",
            viewport={"width": 1280, "height": 720},
            extra_http_headers={
                "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        self.context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )
        self.page = self.context.new_page()
        self.page.on("crash", lambda: log_err("evento: page crashed"))
        self.page.on("close", lambda: log_err("evento: page closed"))
        self.warmed_up = False

    def _is_connection_closed_error(self, err):
        msg = str(err or "").lower()
        return any(
            token in msg
            for token in (
                "connection closed",
                "target page, context or browser has been closed",
                "browser has been closed",
                "target closed",
                "broken pipe",
                "econnreset",
            )
        )

    def _reset_browser(self):
        log_err("reset browser dopo disconnessione Playwright")
        self.close()
        self._launch_browser()

    def _is_blocked_html(self, status, html):
        lower = (html or "").lower()
        return (
            status in (403, 429, 503)
            or "datadome" in lower
            or "captcha-delivery" in lower
            or "geo.captcha-delivery.com" in lower
            or "cf-browser-verification" in lower
        )

    def _save_debug(self, prefix, html):
        try:
            if self.page and not self.page.is_closed():
                self.page.screenshot(path=f"{prefix}.png", full_page=True)
        except Exception:
            pass
        try:
            with open(f"{prefix}.html", "w", encoding="utf-8") as f:
                f.write(html or "")
        except Exception:
            pass

    def warmup_home(self):
        target = f"{BASE_URL}/"
        log_err(f"warmup_home goto {target}")
        resp = self.page.goto(target, wait_until="domcontentloaded", timeout=60000)
        status = resp.status if resp else 502
        html = self.page.content()
        if self._is_blocked_html(status, html):
            log_err(f"blocco su warmup_home HTTP {status} url={self.page.url}")
            self._save_debug("debug_warmup_blocked", html)
            return status, {"error": f"blocked on warmup (HTTP {status})"}

        for selector in (
            'button:has-text("Accetta")',
            'button:has-text("Accetta tutto")',
            'button:has-text("Accept all")',
            "#didomi-notice-agree-button",
        ):
            try:
                loc = self.page.locator(selector).first
                if loc.is_visible(timeout=1200):
                    loc.click(timeout=2000)
                    break
            except Exception:
                pass

        self.warmed_up = True
        return 200, {"status": "ok"}

    def _run_fetch_once(self, path_and_query, reset_warmup=False):
        if reset_warmup or not self.warmed_up:
            w_status, w_data = self.warmup_home()
            if w_status != 200:
                return w_status, w_data

        url = f"{BASE_URL}{path_and_query}"
        result = self.page.evaluate(
            """async (targetUrl) => {
                const res = await fetch(targetUrl, {
                    method: "GET",
                    credentials: "include",
                    headers: {
                        "Accept": "application/json, text/plain, */*",
                        "X-Requested-With": "XMLHttpRequest"
                    }
                });
                const text = await res.text();
                return { status: res.status, text };
            }""",
            url,
        )

        status = int(result.get("status") or 502)
        text = result.get("text") or ""
        if self._is_blocked_html(status, text):
            log_err(f"blocco su fetch HTTP {status} url={url}")
            self._save_debug("debug_fetch_blocked", text or self.page.content())
            return status, {"error": f"blocked / anti-bot (HTTP {status})"}

        try:
            return status, json.loads(text)
        except Exception:
            return status, {"results": [], "total_pages": 1, "raw_status": status}

    def fetch_via_browser(self, path_and_query, reset_warmup=False):
        with self.lock:
            for attempt in range(2):
                try:
                    return self._run_fetch_once(path_and_query, reset_warmup=reset_warmup)
                except Exception as e:
                    log_err(f"errore fetch_via_browser (tentativo {attempt + 1}/2): {e}")
                    traceback.print_exc(file=sys.stderr)
                    sys.stderr.flush()
                    if attempt == 0 and self._is_connection_closed_error(e):
                        try:
                            self._reset_browser()
                            continue
                        except Exception as reset_err:
                            log_err(f"errore _reset_browser: {reset_err}")
                    try:
                        html = self.page.content() if self.page and not self.page.is_closed() else ""
                        self._save_debug("debug_fetch_error", html)
                    except Exception:
                        pass
                    return 502, {"error": f"request failed: {e}"}

    def close(self):
        for obj in (self.context, self.browser):
            if obj is None:
                continue
            try:
                obj.close()
            except Exception:
                pass
        if self.pw is not None:
            try:
                self.pw.stop()
            except Exception:
                pass
        self.context = None
        self.browser = None
        self.pw = None
        self.page = None
        self.warmed_up = False


STATE = None
STATE_ERROR = None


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
            if STATE_ERROR is not None:
                self._send(500, {"status": "error", "error": STATE_ERROR})
                return
            if STATE is None:
                self._send(503, {"status": "starting"})
                return
            self._send(200, {"status": "ok"})
            return

        if STATE_ERROR is not None:
            self._send(500, {"error": STATE_ERROR})
            return
        if STATE is None:
            self._send(503, {"error": "starting"})
            return

        if parsed.path in ("/locations/autocomplete", "/properties/search"):
            qs = parse_qs(parsed.query)
            if parsed.path == "/locations/autocomplete":
                q = quote((qs.get("query") or [""])[0])
                lim = (qs.get("limit") or ["20"])[0]
                code, data = STATE.fetch_via_browser(f"/api/v1/locations/autocomplete?query={q}&limit={lim}")
            else:
                loc = quote((qs.get("location") or [""])[0])
                contract = quote((qs.get("contract") or ["sale"])[0])
                category = quote((qs.get("category") or ["residential"])[0])
                page = (qs.get("page") or ["1"])[0]
                code, data = STATE.fetch_via_browser(
                    f"/search-list/?location={loc}&contract={contract}&category={category}&page={page}"
                )
            self._send(code if code in (200, 400, 403, 404, 429, 503) else 502, data)
            return

        self._send(404, {"error": "not found"})

    def log_message(self, *args):
        return


def _init_state_bg():
    global STATE, STATE_ERROR
    try:
        STATE = BridgeState()
        log_err("BridgeState pronto")
    except Exception as e:
        STATE_ERROR = str(e)
        log_err(f"errore inizializzazione BridgeState: {e}")
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()


def main():
    setup_logging()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    t = threading.Thread(target=_init_state_bg, daemon=True)
    t.start()
    log_err(f"server in ascolto su http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log_err(f"errore server: {e}")
        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        os._exit(1)
    finally:
        server.shutdown()
        if STATE is not None:
            STATE.close()


if __name__ == "__main__":
    main()

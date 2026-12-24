"""Client Playwright riutilizzabile per aggiorna_annunci.py.

Fornisce un contesto Chromium singolo (con blocco risorse pesanti e
salvataggio debug su errore/blocco) per evitare di rilanciare il browser
a ogni richiesta o proxy.
"""

import json
import os
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright


def _parse_proxy(proxy_url):
    if not proxy_url:
        return None
    p = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    cfg = {"server": f"{p.scheme}://{p.hostname}:{p.port}" if p.port else f"{p.scheme}://{p.hostname}"}
    if p.username:
        cfg["username"] = p.username
    if p.password:
        cfg["password"] = p.password
    return cfg


class PlaywrightFetcher:
    def __init__(self, proxy=None, headless=True):
        self.proxy = _parse_proxy(proxy)
        self.headless = headless
        self._pw = None
        self._browser = None
        self._context = None

    def __enter__(self):
        self._pw = sync_playwright().start()
        launch_kwargs = {"headless": self.headless}
        if self.proxy:
            launch_kwargs["proxy"] = self.proxy
        self._browser = self._pw.chromium.launch(**launch_kwargs)
        self._context = self._browser.new_context(
            locale="it-IT",
            timezone_id="Europe/Rome",
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        # Blocca risorse pesanti per ridurre RAM e banda su GitHub Actions
        self._context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in {"image", "media", "font"}
            else route.continue_(),
        )
        return self

    def fetch_json(self, url, timeout_ms=45000, debug_prefix="debug_playwright"):
        page = self._context.new_page()
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            status = resp.status if resp else 0
            body = page.content()
            lower_body = body.lower()
            if status in (403, 429, 503) or "captcha" in lower_body or "datadome" in lower_body:
                self._save_debug(page, f"{debug_prefix}_blocked")
                return None, True
            text = page.evaluate("() => document.body ? document.body.innerText : ''")
            try:
                return json.loads(text), False
            except ValueError:
                return {"raw_text": text, "status": status}, False
        except Exception:
            self._save_debug(page, f"{debug_prefix}_error")
            return None, False
        finally:
            page.close()

    @staticmethod
    def _save_debug(page, prefix):
        try:
            page.screenshot(path=f"{prefix}.png")
            with open(f"{prefix}.html", "w", encoding="utf-8") as f:
                f.write(page.content())
        except Exception:
            pass

    def __exit__(self, exc_type, exc, tb):
        if self._context:
            self._context.close()
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()

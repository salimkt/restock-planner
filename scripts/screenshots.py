"""Capture README screenshots of the running app with headless Chrome over the DevTools protocol.

Usage (API on :8000 and `npm run dev` on :5173 already running):
    backend/.venv/bin/python scripts/screenshots.py [--url http://localhost:5173/] [--out docs/screenshots]

Only dependency: `websockets` (installed with uvicorn[standard]).
"""

from __future__ import annotations

import argparse
import base64
import itertools
import json
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from websockets.sync.client import ClientConnection, connect

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PORT = 9333


class Page:
    def __init__(self, ws: ClientConnection) -> None:
        self.ws = ws
        self.ids = itertools.count(1)

    def send(self, method: str, **params: Any) -> dict[str, Any]:
        msg_id = next(self.ids)
        self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return dict(msg.get("result", {}))

    def js(self, expr: str) -> Any:
        res = self.send("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        return res.get("result", {}).get("value")

    def wait_for(self, expr: str, timeout: float = 30.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.js(expr):
                return
            time.sleep(0.25)
        raise TimeoutError(expr)

    def shot(self, path: Path) -> None:
        time.sleep(0.6)  # let transitions and ResizeObserver settle
        data = self.send("Page.captureScreenshot", format="png")["data"]
        path.write_bytes(base64.b64decode(data))
        print(f"wrote {path} ({path.stat().st_size // 1024} KB)")


def click_text(selector: str, text: str) -> str:
    return (
        f"(() => {{ const el = [...document.querySelectorAll({json.dumps(selector)})]"
        f".find(e => e.textContent.trim().startsWith({json.dumps(text)})); if (el) el.click(); return !!el; }})()"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:5173/")
    ap.add_argument("--out", default="docs/screenshots")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    profile = tempfile.mkdtemp(prefix="restock-shots-")
    chrome = subprocess.Popen(  # noqa: S603
        [CHROME, "--headless=new", f"--remote-debugging-port={PORT}", f"--user-data-dir={profile}", "about:blank"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list") as r:
                    targets = json.load(r)
                break
            except OSError:
                time.sleep(0.2)
        page_target = next(t for t in targets if t["type"] == "page")
        with connect(page_target["webSocketDebuggerUrl"], max_size=50_000_000) as ws:
            capture(Page(ws), args.url, out)
    finally:
        chrome.terminate()
        chrome.wait(timeout=10)
        shutil.rmtree(profile, ignore_errors=True)


def capture(page: Page, url: str, out: Path) -> None:
    page.send("Page.enable")
    page.send("Emulation.setDeviceMetricsOverride", width=1360, height=850, deviceScaleFactor=1.5, mobile=False)

    for scheme in ("light", "dark"):
        page.send("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
        page.send("Page.navigate", url=url)
        page.wait_for("document.readyState === 'complete' && !!document.querySelector('.pill-ok')")
        if not page.js("!!document.querySelector('.tiles')"):
            page.js(click_text("button", "Run the demo plan"))
            page.wait_for("!!document.querySelector('.plan-table tbody tr')", timeout=90)
        suffix = "" if scheme == "light" else "-dark"
        page.wait_for("!!document.querySelector('.plan-table tbody tr')")
        page.shot(out / f"plan{suffix}.png")
        if scheme == "dark":
            break
        page.js("document.querySelector('.plan-table tbody tr').click()")
        page.wait_for("!!document.querySelector('.drawer .chart-wrap svg path')")
        page.shot(out / "item-detail.png")
        page.js("window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
        page.js(click_text(".tab", "Purchase orders"))
        page.wait_for("!!document.querySelector('.po')")
        page.shot(out / "purchase-orders.png")
        page.js(click_text(".tab", "Data quality"))
        page.wait_for("!!document.querySelector('.facts')")
        page.shot(out / "data-quality.png")


if __name__ == "__main__":
    main()

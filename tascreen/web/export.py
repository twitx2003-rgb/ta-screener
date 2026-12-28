"""What is deployed to Vercel: the Telegram bot's webhook and the owner's app.

    api/telegram.js   the webhook (web/vercel/): a symbol written to the bot starts the analyst
    api/app.js        the app's data, sign-in and notifications (web/vercel/app.js)
    api/_app/         what the two share; no address of its own
    the rest          the app's shell (web/app/): no data in it, so it may be public. Everything
                      behind it needs the owner's cookie
    vercel.json       security headers

The files do not depend on the data. The service worker gets the shell's version (a hash of its
files), so a phone moves to a new one by itself and never mixes two.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

WEB_DIR = Path(__file__).resolve().parent
APP_DIR = WEB_DIR / "app"

POLICY = "; ".join(["default-src 'none'", "script-src 'self'", "style-src 'self'", "font-src 'self'",
                    "img-src 'self' https://cdn.bsky.app https://video.bsky.app https://video.cdn.bsky.app", "connect-src 'self'", "manifest-src 'self'", "worker-src 'self'",
                    "form-action 'self'", "base-uri 'none'", "frame-ancestors 'none'"])
VERCEL_CONFIG = {
    "headers": [
        {"source": "/(.*)", "headers": [
            {"key": "X-Content-Type-Options", "value": "nosniff"},
            {"key": "Referrer-Policy", "value": "no-referrer"},
            {"key": "Permissions-Policy", "value": "camera=(), microphone=(), geolocation=()"},
            {"key": "X-Robots-Tag", "value": "noindex, nofollow"},
            {"key": "Content-Security-Policy", "value": POLICY}]},
    ],
}


def shell() -> list[str]:
    """The addresses of the app's files, as the phone keeps them."""
    files = sorted(p.relative_to(APP_DIR).as_posix() for p in APP_DIR.rglob("*") if p.is_file())
    return ["/", *(f"/{f}" for f in files if f not in ("index.html", "sw.js") and not f.endswith(".txt"))]


def version() -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in APP_DIR.rglob("*") if p.is_file()):
        digest.update(path.relative_to(APP_DIR).as_posix().encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:12]


def export_webhook(out: Path) -> dict[str, Any]:
    """Write the deployment to `out` (replaced). Returns the file count."""
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(APP_DIR, out)
    worker = (APP_DIR / "sw.js").read_text(encoding="utf-8")
    (out / "sw.js").write_text(worker.replace("__VERSION__", version()).replace('["__SHELL__"]', json.dumps(shell())),
                               encoding="utf-8")
    shutil.copytree(WEB_DIR / "vercel", out / "api")
    (out / "vercel.json").write_text(json.dumps(VERCEL_CONFIG, indent=2), encoding="utf-8")
    return {"files": sum(1 for p in out.rglob("*") if p.is_file())}

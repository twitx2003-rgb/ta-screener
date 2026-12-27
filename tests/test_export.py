"""What is deployed to Vercel: the bot's webhook and the owner's app."""
from __future__ import annotations

import json
import re

from tascreen.web.export import APP_DIR, WEB_DIR, export_webhook, shell


def test_the_webhook_and_the_app_are_deployed(tmp_path):
    out = tmp_path / "deploy"
    (out / "old").mkdir(parents=True)
    (out / "old" / "page.html").write_text("stale", encoding="utf-8")
    assert export_webhook(out)["files"] == sum(1 for p in out.rglob("*") if p.is_file())
    assert not (out / "old").exists()
    for name in ("telegram.js", "app.js", "_app/auth.js", "_app/push.js", "_app/store.js"):
        assert (out / "api" / name).read_bytes() == (WEB_DIR / "vercel" / name).read_bytes()
    headers = {h["key"]: h["value"] for h in json.loads((out / "vercel.json").read_text(encoding="utf-8"))["headers"][0]["headers"]}
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "script-src 'self'" in headers["Content-Security-Policy"] and "unsafe" not in headers["Content-Security-Policy"]


def test_the_phone_keeps_the_whole_shell_and_a_change_is_a_new_version(tmp_path, monkeypatch):
    export_webhook(tmp_path / "a")
    worker = (tmp_path / "a" / "sw.js").read_text(encoding="utf-8")
    kept = json.loads(re.search(r"SHELL = (\[.*?\]);", worker).group(1))
    assert kept == shell() and "__" not in re.search(r'VERSION = "(.*?)"', worker).group(1)
    for address in kept:
        assert (tmp_path / "a" / (address.strip("/") or "index.html")).is_file()
    # what the page and the modules ask for is in it
    page = (APP_DIR / "index.html").read_text(encoding="utf-8")
    asked = set(re.findall(r'(?:href|src)="(/[^"#]+)"', page))
    for module in (APP_DIR / "js").glob("*.js"):
        asked |= {f"/js/{name}" for name in re.findall(r'from "\./([\w.]+)"', module.read_text(encoding="utf-8"))}
    assert asked <= set(kept)
    monkeypatch.setattr("tascreen.web.export.version", lambda: "other")
    export_webhook(tmp_path / "b")
    assert (tmp_path / "b" / "sw.js").read_text(encoding="utf-8") != worker


def test_the_shell_holds_no_inline_code_and_no_other_site():
    page = (APP_DIR / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*src=)|\son\w+=|style=", page)
    for path in APP_DIR.rglob("*"):
        if path.suffix in (".js", ".css", ".html"):
            text = path.read_text(encoding="utf-8")
            assert "innerHTML" not in text.replace("without innerHTML", "")
            assert set(re.findall(r"https?://[\w.]+", text)) <= {"http://www.w3.org"}, path.name

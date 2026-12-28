"""What the bot sends in Telegram, for the owner's app too (owner, 2026-12-27; tascreen/web/app/).

The app's data lives on the branch `app` of the PRIVATE state repository, never here:

    feed/<day>.json      the messages of a day in Israel, oldest first
    img/<day>/<hash>.png their pictures
    snapshot.json, stocks/<letter>.json, symbols.json    the night's data (tascreen/appdata.py)
    settings.json, devices.json                          written by the app's function on Vercel

`notify.Telegram` mirrors here every message Telegram took (`Feed.add`), and then asks the app's
function to send the phone a notification. Neither can fail a run: an error is one log line, the
error's class name only (the text of a message never reaches a log).

A write is one commit through the git data API (blobs, a tree, a commit, the branch moved
without force): two runs that write together never lose each other's messages, the second one
starts again from the first one's commit.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .errors import ProviderError

log = logging.getLogger(__name__)

STATE_REPO = "twitx2003-rgb/ta-screener-state"
API = f"https://api.github.com/repos/{STATE_REPO}"
BRANCH = "app"
SITE = "https://ta-screener.vercel.app"
HOME = ZoneInfo("Asia/Jerusalem")
KEEP_DAYS = 60                     # messages and pictures older than this leave the branch
TRIES = 6
# what a message is about: its place in the app, and the switch of its notification
KINDS = ("live", "evening", "opp", "followup", "lists", "market", "news", "analysis", "system",
         "price", "reports")


# ---------------------------------------------------------------- the branch
def _request(method: str, url: str, token: str, body: dict | None = None,
             accept: str = "application/vnd.github+json") -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "User-Agent": "ta-screener", "Accept": accept,
                 "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError) as exc:
        raise ProviderError(f"the app's branch did not answer ({type(exc).__name__})") from None


class Branch:
    """The app's branch. `request` replaces the network in tests."""

    def __init__(self, token: str, request: Callable[..., tuple[int, bytes]] = _request,
                 sleep: Callable[[float], None] = time.sleep):
        self.token, self.request, self.sleep = token, request, sleep

    def _json(self, method: str, path: str, body: dict | None = None, ok: tuple[int, ...] = (200, 201)) -> dict:
        status, raw = self.request(method, f"{API}/{path}", self.token, body)
        if status not in ok:
            raise ProviderError(f"the app's branch: GitHub {status}")
        return json.loads(raw or b"{}")

    def head(self) -> str | None:
        """The branch's commit, None before its first one."""
        status, raw = self.request("GET", f"{API}/git/ref/heads/{BRANCH}", self.token, None)
        if status == 404:
            return None
        if status != 200:
            raise ProviderError(f"the app's branch: GitHub {status}")
        return json.loads(raw)["object"]["sha"]

    def read(self, path: str, at: str | None) -> Any:
        """A JSON file as of the commit `at`, None when it is not there."""
        if at is None:
            return None
        status, raw = self.request("GET", f"{API}/contents/{path}?ref={at}", self.token, None,
                                   "application/vnd.github.raw+json")
        if status == 404:
            return None
        if status != 200:
            raise ProviderError(f"the app's branch: GitHub {status}")
        return json.loads(raw)

    def _blob(self, data: bytes) -> str:
        return self._json("POST", "git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})["sha"]

    def write(self, files: dict[str, bytes], change: Callable[[str | None], dict[str, bytes]] | None = None) -> None:
        """One commit with `files`, and with what `change(head)` makes of the branch as it is
        then (it runs again when another run wrote in between)."""
        with ThreadPoolExecutor(4) as pool:
            fixed = dict(zip(files, pool.map(self._blob, files.values())))
        for attempt in range(TRIES):
            at = self.head()
            entries = {**fixed, **{p: self._blob(d) for p, d in (change(at) if change else {}).items()}}
            tree: dict[str, Any] = {"tree": [{"path": p, "mode": "100644", "type": "blob", "sha": sha}
                                             for p, sha in sorted(entries.items())]}
            if at is not None:
                tree["base_tree"] = self._json("GET", f"git/commits/{at}")["tree"]["sha"]
            if self._move(at, self._json("POST", "git/trees", tree)["sha"], [at] if at else []):
                return
            self.sleep(0.4 * 2 ** attempt)
        raise ProviderError("the app's branch kept moving")

    def _move(self, at: str | None, tree: str, parents: list[str], force: bool = False) -> bool:
        commit = self._json("POST", "git/commits", {"message": "app data", "tree": tree, "parents": parents})["sha"]
        if at is None:
            status, _ = self.request("POST", f"{API}/git/refs", self.token,
                                     {"ref": f"refs/heads/{BRANCH}", "sha": commit})
        else:
            status, _ = self.request("PATCH", f"{API}/git/refs/heads/{BRANCH}", self.token,
                                     {"sha": commit, "force": force})
        if status in (200, 201):
            return True
        if status in (409, 422):           # somebody else's commit came first
            return False
        raise ProviderError(f"the app's branch: GitHub {status}")

    def prune(self, today: date, keep_days: int = KEEP_DAYS) -> int:
        """Drop the old days, and the branch's history with them (pictures add up: without this
        the repository grows for ever). Returns how many files left."""
        at = self.head()
        if at is None:
            return 0
        root = self._json("GET", f"git/commits/{at}")["tree"]["sha"]
        found = self._json("GET", f"git/trees/{root}?recursive=1")
        if found.get("truncated"):
            raise ProviderError("the app's branch is too large to list")
        oldest = (today - timedelta(days=keep_days)).isoformat()
        blobs = [e for e in found.get("tree") or [] if e.get("type") == "blob"]
        dated = re.compile(r"^(?:feed|img)/(\d{4}-\d\d-\d\d)")
        kept = [e for e in blobs if not ((m := dated.match(e["path"])) and m.group(1) < oldest)]
        if len(kept) == len(blobs):
            return 0
        tree = self._json("POST", "git/trees", {"tree": [
            {"path": e["path"], "mode": e["mode"], "type": "blob", "sha": e["sha"]} for e in kept]})["sha"]
        if self.head() != at or not self._move(at, tree, [], force=True):
            return 0                       # a message came meanwhile: tomorrow
        return len(blobs) - len(kept)


# ---------------------------------------------------------------- a message
_TAG = re.compile(r"<[^>]+>")
_MARKS = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def plain(text: str) -> str:
    return html.unescape(_TAG.sub("", _MARKS.sub("", text))).strip()


_STOCK = re.compile(r"^(?:\d+\. )?(?=[A-Z][A-Z0-9.\-]{0,9} · )")


def headline(text: str) -> tuple[str, str]:
    """(title, body) of a notification: the first line, then the beginning of the rest. A live
    crossing opens with the stock, not with "a breakout during the session" (the app's list does
    the same: summary() in web/app/js/text.js)."""
    lines = [line.strip(" •") for line in plain(text).splitlines() if line.strip()]
    if not lines:
        return "עדכון חדש", ""
    if lines[0].startswith("⚡") and (stock := next((n for n, x in enumerate(lines) if _STOCK.match(x)), None)):
        lines = ["⚡ " + _STOCK.sub("", lines[stock]), *lines[stock + 1:]]
    body = " ".join(lines[1:])
    return lines[0][:90], body if len(body) <= 170 else body[:169].rstrip() + "…"


def item(kind: str, text: str, images: list[str], at: datetime, *, is_html: bool, private: bool, push: bool) -> dict:
    if kind not in KINDS:
        kind = "system"
    text = _MARKS.sub("", text)
    if not is_html:
        text = html.escape(text, quote=False)
    stamp = at.astimezone(timezone.utc).isoformat(timespec="seconds")
    key = hashlib.sha256(f"{stamp}|{kind}|{text}|{'|'.join(images)}".encode()).hexdigest()[:10]
    out: dict[str, Any] = {"id": f"{at.astimezone(HOME):%Y%m%d}-{key}", "at": stamp, "kind": kind, "html": text}
    if images:
        out["images"] = images
    if kind == "news":                     # the news desk's own marks (xnews.item)
        out["level"] = 3 if "🔴" in text else 2 if "🟠" in text else 1
    if private:
        out["private"] = True
    if not push:
        out["silent"] = True
    return out


class Feed:
    """Where `notify.Telegram` mirrors what it sent."""

    def __init__(self, branch: Branch, secret: str, notify: Callable[[dict], None] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.branch, self.secret, self.now = branch, secret, now
        self.notify = notify or self._notify

    def add(self, kind: str, text: str, images: list[bytes | str] = (), *, is_html: bool = False,
            private: bool = False, push: bool = True) -> dict | None:
        """The message into the day's file, its pictures beside it (a picture given by address
        stays an address), then the phone's notification. Never raises."""
        try:
            at = self.now()
            day = f"{at.astimezone(HOME):%Y-%m-%d}"
            files, names = {}, []
            for picture in images:
                if isinstance(picture, str):
                    names.append(picture)
                    continue
                name = f"img/{day}/{hashlib.sha256(picture).hexdigest()[:16]}.png"
                files[name] = picture
                names.append(name)
            new = item(kind, text, names, at, is_html=is_html, private=private, push=push)
            path = f"feed/{day}.json"

            def change(head: str | None) -> dict[str, bytes]:
                have = self.branch.read(path, head) or []
                return {path: json.dumps([*have, new], ensure_ascii=False, separators=(",", ":")).encode()}

            self.branch.write(files, change)
        except Exception as exc:  # noqa: BLE001 - the app never costs a run its work
            log.warning("the app did not get a message: %s", type(exc).__name__)
            return None
        if push:
            try:
                self.notify(new)
            except Exception as exc:  # noqa: BLE001
                log.warning("no notification to the phone: %s", type(exc).__name__)
        return new

    def fill(self, stories: list[dict[str, Any]]) -> int:
        """Stories ({"at", "html", "url", "images"}: xnews.for_app) the app does not have, each into its own
        day, silent. A story it has is known by its post's address. Returns how many were new."""
        added: dict[str, dict] = {}

        def change(head: str | None) -> dict[str, bytes]:
            added.clear()
            made = [(s["url"], item("news", s["html"], s.get("images") or [], s["at"], is_html=True, private=False, push=False)) for s in stories]
            days = {f"{s['at'].astimezone(HOME):%Y-%m-%d}" for s in stories}
            have = {day: self.branch.read(f"feed/{day}.json", head) or [] for day in days}
            told = "\n".join(x["html"] for items in have.values() for x in items)
            for url, new in made:
                if html.escape(url, quote=True) not in told:
                    added[new["id"]] = new
            out = {}
            for day, items in have.items():
                mine = [x for x in added.values() if x["id"].startswith(day.replace("-", ""))]
                if mine:
                    out[f"feed/{day}.json"] = json.dumps(sorted([*items, *mine], key=lambda x: x["at"]), ensure_ascii=False,
                                                         separators=(",", ":")).encode()
            return out

        if not stories or not change(self.branch.head()):
            return 0
        self.branch.write({}, change)
        return len(added)

    def _notify(self, new: dict) -> None:
        title, body = headline(new["html"])
        payload = json.dumps({"id": new["id"], "kind": new["kind"], "level": new.get("level", 2),
                              "title": title, "body": body}, ensure_ascii=False)
        stamp = str(int(time.time()))
        request = urllib.request.Request(
            f"{SITE}/api/app?op=notify", method="POST", headers={"Content-Type": "application/json",
                                                                 "User-Agent": "ta-screener"},
            data=json.dumps({"payload": payload, "at": stamp, "sign": sign(self.secret, stamp, payload)}).encode())
        with urllib.request.urlopen(request, timeout=20) as answer:
            answer.read()


def key(secret: str, purpose: str) -> bytes:
    """A key of its own for each use, out of the bot's token (the same in vercel/_app/auth.js):
    the app needs no new secret."""
    return hmac.new(secret.strip().encode(), f"ta-screener app {purpose}".encode(), hashlib.sha256).digest()


def sign(secret: str, stamp: str, payload: str) -> str:
    return hmac.new(key(secret, "notify"), f"{stamp}.{payload}".encode(), hashlib.sha256).hexdigest()


def from_environment() -> Feed | None:
    """The app's feed on a runner (APP_FEED=1 in the workflows), None anywhere else."""
    token = (os.environ.get("STATE_REPO_TOKEN") or "").strip()
    secret = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if (os.environ.get("APP_FEED") or "").strip() != "1" or not token or not secret:
        return None
    return Feed(Branch(token), secret)

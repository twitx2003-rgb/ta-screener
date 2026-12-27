"""Telegram messages to the owner (the "guardian" of the professional-agents plan).

A private bot (made by the owner with @BotFather) sends short Hebrew messages: after
each daily run on GitHub Actions, what was done or what is stuck. Messages carry dates,
counts and links only, never market data.

The bot's token is a secret: it comes from the environment (TELEGRAM_BOT_TOKEN and
TELEGRAM_CHAT_ID, GitHub secrets on Actions) or ~/.ta-screener/telegram.json on the
owner's computer, and it is never printed or logged: Telegram's API puts it in the URL,
so every error message is scrubbed with `redact` first.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from .errors import ProviderError
from .hebrew import count_he

API = "https://api.telegram.org"
CREDENTIALS = Path("~/.ta-screener/telegram.json")
_TOKEN = re.compile(r"\d{5,}:[\w-]{20,}")
WEBHOOK_LABEL = b"ta-screener telegram webhook"


def webhook_secret(token: str) -> str:
    """The webhook's secret_token: an HMAC of the bot token, so no separate secret has to
    be kept (web/vercel/telegram.js computes the same and checks Telegram's header)."""
    return hmac.new(token.strip().encode(), WEBHOOK_LABEL, hashlib.sha256).hexdigest()


def redact(text: str) -> str:
    return _TOKEN.sub("<token>", str(text))


RLM = "\u200f"                  # RIGHT-TO-LEFT MARK: invisible, a strong right-to-left letter
_HEBREW = re.compile(r"[\u0590-\u05ff]")


def rtl(text: str) -> str:
    """Every line right-aligned (owner, 2026-09-28). Telegram aligns a line by its first
    strong letter, so a line that opens with an emoji and a Latin ticker or account name
    came out left-aligned; an RLM in front makes it right-to-left. Lines that already open
    with a Hebrew letter are left as they are."""
    return "\n".join(line if not line or line.startswith(RLM) or _HEBREW.match(line) else RLM + line
                     for line in str(text).split("\n"))


MESSAGE_LIMIT = 4000                    # Telegram's 4096, with room to spare


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """`text` in parts of at most `limit` characters, cut at a blank line where one fits,
    else at a line's end (an HTML tag never spans lines in these messages); a single line
    longer than the limit is cut where it must."""
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for block in text.split("\n\n"):
        for piece in ([block] if len(block) <= limit else _lines_within(block, limit)):
            joined = f"{current}\n\n{piece}" if current else piece
            if len(joined) <= limit:
                current = joined
            else:
                parts.append(current)
                current = piece
    if current:
        parts.append(current)
    return [p for p in parts if p.strip()]


def _lines_within(block: str, limit: int) -> list[str]:
    out, current = [], ""
    for line in block.split("\n"):
        while len(line) > limit:
            out += [current] if current else []
            current, out = "", out + [line[:limit]]
            line = line[limit:]
        joined = f"{current}\n{line}" if current else line
        if len(joined) <= limit:
            current = joined
        else:
            out.append(current)
            current = line
    return out + ([current] if current else [])


def caption(text: str, limit: int = 1024) -> str:
    """rtl() when it still fits Telegram's caption limit (a cut could split an HTML tag)."""
    right = rtl(text)
    return right if len(right) <= limit else str(text)[:limit]


ONE_REPORT_S = 180


class Telegram:
    def __init__(self, token: str, chat_id: str | int | None = None, *,
                 post: Callable[[str, dict], dict] | None = None,
                 upload: Callable[[str, dict, tuple[str, str, bytes, str]], dict] | None = None, app: Any = None):
        self.token, self.chat_id = token.strip(), chat_id
        self.app, self.topic, self.push = app, "system", True      # the owner's app (tascreen/appfeed.py)
        self._rang = ("", 0.0)
        self._post = post or self._http
        self._upload = upload or self._http_upload

    PRIVATE = False

    def _mirror(self, text: str, images: list[bytes | str] = (), *, html: bool) -> None:
        """What Telegram took goes to the owner's app as well; it never fails a run."""
        if self.app is None:
            return
        # a report of several messages (the list, then its charts) rings once; news items are stories of their own
        now, (topic, last) = time.monotonic(), self._rang
        goes_on = topic == self.topic and now - last < ONE_REPORT_S and topic not in ("news", "system")
        push = self.push and not goes_on
        if not self.app.add(self.topic, text, list(images), is_html=html, private=self.PRIVATE, push=push):
            self._unheard()
        elif push:
            self._rang = (self.topic, now)

    def _unheard(self) -> None:
        """The app did not take a message; a chat has it."""

    def _http(self, method: str, params: dict) -> dict:
        return self._request(method, urllib.parse.urlencode(params).encode(), {}, 30)

    def _http_upload(self, method: str, params: dict,
                     file: tuple[str, str, bytes, str] | list[tuple[str, str, bytes, str]]) -> dict:
        """multipart/form-data: the fields, then the file(s) (field, filename, content, type)."""
        files = file if isinstance(file, list) else [file]
        boundary = uuid.uuid4().hex
        crlf = "\r\n"
        body = b"".join(
            f'--{boundary}{crlf}Content-Disposition: form-data; name="{k}"{crlf}{crlf}{v}{crlf}'.encode()
            for k, v in params.items())
        for field, filename, content, content_type in files:
            body += (f'--{boundary}{crlf}Content-Disposition: form-data; name="{field}"; '
                     f'filename="{filename}"{crlf}Content-Type: {content_type}{crlf}{crlf}').encode()
            body += content + crlf.encode()
        body += f"--{boundary}--{crlf}".encode()
        return self._request(method, body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}, 120)

    def _request(self, method: str, data: bytes, headers: dict, timeout: float) -> dict:
        request = urllib.request.Request(f"{API}/bot{self.token}/{method}", data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read().decode("utf-8"))
            except ValueError:
                body = {}
            raise ProviderError(redact(f"Telegram {method}: HTTP {exc.code} "
                                       f"{body.get('description', '')}")) from None
        except (OSError, ValueError) as exc:
            raise ProviderError(redact(f"Telegram {method}: {type(exc).__name__}: {exc}")) from None

    def call(self, method: str, **params: Any) -> Any:
        return self._answer(method, self._post(method, params))

    def _answer(self, method: str, answer: dict) -> Any:
        if not answer.get("ok"):
            raise ProviderError(redact(f"Telegram {method}: {answer.get('description', 'not ok')}"))
        return answer.get("result")

    def bot_name(self) -> str:
        return self.call("getMe").get("username", "")

    # The bot answers the owner through a webhook (the site's api/telegram.js). While one
    # is set, Telegram refuses getUpdates, so --setup-telegram removes it and puts it back.
    def webhook_url(self) -> str:
        return (self.call("getWebhookInfo") or {}).get("url", "")

    def set_webhook(self, url: str) -> None:
        self.call("setWebhook", url=url, secret_token=webhook_secret(self.token),
                  allowed_updates=json.dumps(["message"]))

    def delete_webhook(self) -> None:
        self.call("deleteWebhook")

    def find_private_chat(self, wait_s: float = 120, sleep: Callable[[float], None] = time.sleep) -> int | None:
        """The newest private chat that wrote to the bot (the owner's), waiting up to `wait_s`."""
        deadline = time.monotonic() + wait_s
        while True:
            for update in reversed(self.call("getUpdates", timeout=0) or []):
                chat = (update.get("message") or {}).get("chat") or {}
                if chat.get("type") == "private":
                    return int(chat["id"])
            if time.monotonic() >= deadline:
                return None
            sleep(3)

    def _chat(self) -> str | int:
        if self.chat_id is None:
            raise ProviderError("Telegram: no chat to send to")
        return self.chat_id

    def send(self, text: str, *, html: bool = False, reply_to: int | None = None) -> None:
        """A message; one over Telegram's limit goes as several, cut between lines (2026-11-20:
        the setups list's changes were "message is too long", and the nightly run died on it).
        With `reply_to`, the first part answers that message (sent anyway if it was deleted)."""
        for part in split_message(rtl(text)):
            params = {"chat_id": self._chat(), "text": part, "disable_web_page_preview": "true"}
            if html:
                params["parse_mode"] = "HTML"
            if reply_to is not None:
                params["reply_parameters"] = json.dumps({"message_id": reply_to,
                                                         "allow_sending_without_reply": True})
                reply_to = None
            self.call("sendMessage", **params)
        self._mirror(text, html=html)

    def send_photo(self, content: bytes, caption: str = "", filename: str = "chart.png", *,
                   html: bool = False) -> None:
        params = {"chat_id": self._chat(), "caption": _caption_of(caption)}
        if html:
            params["parse_mode"] = "HTML"
        self._answer("sendPhoto", self._upload("sendPhoto", params, ("photo", filename, content, "image/png")))
        self._mirror(caption, [content], html=html)

    def send_photo_url(self, url: str, caption: str = "", *, html: bool = False) -> None:
        """A photo Telegram fetches itself from `url` (the X news: pictures on pbs.twimg.com)."""
        params = {"chat_id": self._chat(), "photo": url, "caption": _caption_of(caption)}
        if html:
            params["parse_mode"] = "HTML"
        self.call("sendPhoto", **params)
        self._mirror(caption, [url], html=html)

    ALBUM = 10                          # Telegram: 2..10 photos in one media group

    def send_album(self, photos: list[tuple[bytes | str, str]]) -> None:
        """Photos (PNG bytes, or an address Telegram fetches itself) with their HTML captions
        (each under 1024 characters), in albums of up to ten; a lone photo goes as a plain
        photo (an album needs two)."""
        for start in range(0, len(photos), self.ALBUM):
            batch = photos[start:start + self.ALBUM]
            if len(batch) == 1:
                content, text = batch[0]
                if isinstance(content, str):
                    self.send_photo_url(content, text, html=True)
                else:
                    self.send_photo(content, text, html=True)
                continue
            media = [{"type": "photo", "media": content if isinstance(content, str) else f"attach://p{n}",
                      "caption": _caption_of(text), "parse_mode": "HTML"} for n, (content, text) in enumerate(batch)]
            files = [(f"p{n}", f"p{n}.png", content, "image/png") for n, (content, _) in enumerate(batch)
                     if not isinstance(content, str)]
            params = {"chat_id": self._chat(), "media": json.dumps(media, ensure_ascii=False)}
            if files:
                self._answer("sendMediaGroup", self._upload("sendMediaGroup", params, files))
            else:
                self.call("sendMediaGroup", **params)
            self._mirror("\n\n".join(text for _, text in batch if text), [content for content, _ in batch], html=True)


_caption_of = caption          # the methods' `caption` argument shadows the function


class PrivateChat(Telegram):
    """The owner's private chat. A refusal there (2026-10-28: "bot was blocked by the user",
    403) is logged and the run goes on: the evening run once died on it, and nothing else
    depends on these messages arriving."""

    PRIVATE = True
    REFUSED = ("403", "blocked", "chat not found", "deactivated")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        post, upload = self._post, self._upload
        self._post = lambda method, params: self._guard(method, lambda: post(method, params))
        self._upload = lambda method, params, files: self._guard(method, lambda: upload(method, params, files))
        self.refused = 0

    def _guard(self, method: str, send: Callable[[], dict]) -> dict:
        try:
            return send()
        except ProviderError as exc:
            if not any(word in str(exc) for word in self.REFUSED):
                raise
            self.refused += 1
            logging.getLogger(__name__).warning("the owner's private chat refused %s: %s", method, exc)
            return {"ok": True, "result": {}}


class AppOnly(Telegram):
    """The owner's app and no chat (owner, 2026-12-27: Telegram is only their own group with the
    bot). A message the app did not take is an error, as a refusal of Telegram's was: the run
    then does not record it as sent, and tries again."""

    def __init__(self, token: str, app: Any):
        super().__init__(token, "app", post=lambda method, params: {"ok": True, "result": {}},
                         upload=lambda method, params, files: {"ok": True, "result": {}}, app=app)

    def _unheard(self) -> None:
        raise ProviderError("the app did not take the message")


def tag(bot: Any, topic: str, *, push: bool = True) -> Any:
    """`bot`, its next messages marked for the app as `topic` (appfeed.KINDS)."""
    if isinstance(bot, Telegram):
        bot.topic, bot.push = topic, push
    return bot


def answering(bot: Any, reply_to: str) -> Any:
    """The bot that answers a request: the owner's chat it was asked in (and the app, without a
    notification), or the app alone ("app", and any chat that is not the owner's)."""
    if not isinstance(bot, Telegram):
        return bot
    chat = reply_to.strip()
    mine = {(os.environ.get(name) or "").strip() for name in ("TELEGRAM_CHAT_ID", "TELEGRAM_OWNER_GROUP_ID")} - {""}
    if chat in mine:
        return tag(Telegram(bot.token, chat, app=bot.app), "analysis", push=False)
    return tag(AppOnly(bot.token, bot.app), "analysis")


def owner_from_environment() -> Telegram | None:
    """The bot to the owner's own group (TELEGRAM_OWNER_GROUP_ID; 2026-12-22: only the owner and the
    bot, where their lists are kept, tascreen/market/lists.py), else to their private chat: the lists,
    the watchlist's alerts and the notes on a broken run. The app gets them too."""
    bot = from_environment()
    chat = (os.environ.get("TELEGRAM_OWNER_GROUP_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if bot is None or not chat or not isinstance(bot, Telegram):
        return bot                     # nothing set up (or a test's bot): the same chat
    return PrivateChat(bot.token, chat, app=bot.app)


def from_environment() -> Telegram | None:
    """Where the reports, the alerts and the news go: the owner's app alone (owner, 2026-12-27:
    "delete what you built in Telegram, but for my group with the bot"; until then the big group,
    TELEGRAM_GROUP_ID). On the owner's computer: the chat saved by --setup-telegram."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        from . import appfeed

        return AppOnly(token, appfeed.from_environment())
    path = CREDENTIALS.expanduser()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return Telegram(saved["token"], saved["chat_id"])
    except (OSError, ValueError, KeyError):
        return None


def save_credentials(token: str, chat_id: int) -> Path:
    path = CREDENTIALS.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"token": token, "chat_id": chat_id}), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def alert_message(what: str, run_url: str = "") -> str:
    """One failure note: what broke, and where to look."""
    link = f"\n{run_url}" if run_url else ""
    return f"⚠️ תקלה: {what.strip() or 'ריצה'} לא עובד כרגע ב-GitHub. צריך לבדוק.{link}"


def run_message(summary: dict[str, Any], status: str, run_url: str = "") -> str | None:
    """The owner's message about one GitHub run (None when there is nothing to say)."""
    session = summary.get("session")
    day = "/".join(reversed(session.split("-"))) if session else "?"
    link = f"\n{run_url}" if run_url else ""
    if status != "success" and not summary:
        return f"❌ הריצה ב-GitHub נכשלה לפני שהתחילה לעבוד. צריך לבדוק.{link}"
    if not summary.get("due"):
        return None if status == "success" else f"❌ הריצה ב-GitHub נכשלה.{link}"
    bars = summary.get("bars") or {}
    missing = int(bars.get("deferred", 0)) + int(bars.get("failed", 0))
    scan = summary.get("scan") or {}
    lines = []
    if summary.get("complete"):
        lines.append(f"✅ העדכון היומי ל-{day} הושלם.")
    elif summary.get("update_error"):
        lines.append(f"❌ העדכון היומי ל-{day} נכשל ({summary['update_error']}). הריצה הבאה תנסה שוב.")
    else:
        gap = "חסרה מניה אחת" if missing == 1 else f"חסרות {missing} מניות"
        lines.append(f"⚠️ העדכון היומי ל-{day} לא הושלם: {gap}. הריצה הבאה תשלים את החסר.")
    if scan:
        lines.append(f"סריקה: {count_he(scan.get('symbols_scanned'), 'מניה אחת', 'מניות')}, "
                     f"{count_he(scan.get('detections'), 'זיהוי אחד', 'זיהויים')}.")
    if status != "success":
        lines.append("חלק מהריצה נכשל." + link)
    return "\n".join(lines)

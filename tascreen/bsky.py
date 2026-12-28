"""The news desk's free source: Bluesky's public API (owner, 2026-12-22: "the news keeps
failing").

twitterapi.io, the paid reader of X, shut down for good on 2026-12-19 (every call answers
HTTP 410 "service_discontinued"), and every news pass since then read nothing. Bluesky's
public AppView needs no key and no account: GET app.bsky.feed.getAuthorFeed (actor,
limit, filter=posts_no_replies) answers {"feed": [{"post": {...}, "reason"?: repost}],
"cursor"}; a post has `uri` (at://did/app.bsky.feed.post/RKEY), `author.handle`,
`record.text`, `record.createdAt` (set by the client), `indexedAt` (the server's time),
and an optional `embed`: images ("app.bsky.embed.images#view", each with `fullsize` on
cdn.bsky.app), a link card ("app.bsky.embed.external#view": `external.uri`, `title`,
`description`, `thumb` on cdn.bsky.app), a video ("app.bsky.embed.video#view": `thumbnail` on
video.bsky.app), or media with a quoted post ("...recordWithMedia#view": `media` holds one
of the others). Checked live on 2026-12-22: Reuters, Bloomberg, CNBC, the WSJ, the FT, AP and
MarketWatch post there dozens of times a day, all of them verified accounts.

One account that fails is skipped; only when every account fails does the pass of the news
desk (tascreen/xnews.py) count as failed. There is no search: that needs an account.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable

from .errors import ConfigError, ProviderError

log = logging.getLogger(__name__)

API = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
PHOTO_HOST = "https://cdn.bsky.app/"
THUMB_HOSTS = (PHOTO_HOST, "https://video.bsky.app/", "https://video.cdn.bsky.app/")      # the app shows these (export.py)
HANDLE = re.compile(r"^@?((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61})$")
PAGE = 100                    # the API's most per call
MAX_PAGES = 3                 # an account that posted more than 300 times since the last pass: the newest 300
TEXT_MAX = 1200


def handle_name(raw: str) -> str:
    match = HANDLE.match(str(raw).strip().lower())
    if not match:
        raise ConfigError(f"'{raw}' is not a Bluesky handle (like reuters.com or name.bsky.social)")
    return match.group(1)


def _time(value: str) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _photo(embed: dict) -> str:
    """The first attached picture (not a link card's thumbnail), or ""."""
    if not isinstance(embed, dict):
        return ""
    if isinstance(embed.get("media"), dict):                 # a picture with a quoted post
        return _photo(embed["media"])
    for image in embed.get("images") or []:
        url = str((image or {}).get("fullsize") or "")
        if url.startswith(PHOTO_HOST):
            return url
    return ""


def _card(embed: dict) -> dict:
    if not isinstance(embed, dict):
        return {}
    if isinstance(embed.get("media"), dict):
        return _card(embed["media"])
    card = embed.get("external")
    return card if isinstance(card, dict) else {}


def _thumb(embed: dict) -> str:
    """The picture a post shows without having attached one (owner, 2026-12-28: "bring the picture
    it goes up with"): its link card's, or its video's first frame; "" if none."""
    if not isinstance(embed, dict):
        return ""
    if isinstance(embed.get("media"), dict):
        return _thumb(embed["media"])
    url = str(_card(embed).get("thumb") or embed.get("thumbnail") or "")
    return url if url.startswith(THUMB_HOSTS) else ""


def to_post(item: dict):
    """A feed item as the news desk's Post; None for a repost, a reply or an empty post."""
    from .xnews import Post

    if not isinstance(item, dict) or item.get("reason") or not isinstance(item.get("post"), dict):
        return None
    post, record = item["post"], item["post"].get("record") or {}
    if record.get("reply"):
        return None
    handle = str((post.get("author") or {}).get("handle") or "")
    uri = str(post.get("uri") or "")
    rkey = uri.rsplit("/", 1)[-1]
    if not handle or not rkey:
        return None
    card = _card(post.get("embed"))
    parts = [str(record.get("text") or "").strip()]
    for key in ("title", "description"):              # a headline posted as a link card
        value = str(card.get(key) or "").strip()
        if value and value not in parts[0]:
            parts.append(value)
    text = "\n".join(p for p in parts if p)[:TEXT_MAX]
    if not text:
        return None
    link = str(card.get("uri") or "")
    url = link if link.startswith("https://") else f"https://bsky.app/profile/{handle}/post/{rkey}"
    return Post(id=f"bsky:{handle}/{rkey}", author=handle, text=text, url=url,
                created_at=str(post.get("indexedAt") or record.get("createdAt") or ""),
                photo=_photo(post.get("embed")), thumb=_thumb(post.get("embed")))


class BlueskySource:
    """Reads the chosen accounts' new posts."""

    def __init__(self, *, get: Callable[[str], dict] | None = None):
        self._get = get or self._http
        self.calls = 0
        self.failed: list[str] = []

    @staticmethod
    def _http(url: str) -> dict:
        request = urllib.request.Request(url, headers={"User-Agent": "ta-screener news desk"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ProviderError(f"Bluesky: HTTP {exc.code}") from None
        except (OSError, ValueError) as exc:
            raise ProviderError(f"Bluesky: {type(exc).__name__}") from None

    def _feed(self, handle: str, since: int) -> list:
        posts, cursor = [], ""
        for _ in range(MAX_PAGES):
            params = {"actor": handle, "limit": PAGE, "filter": "posts_no_replies"}
            if cursor:
                params["cursor"] = cursor
            self.calls += 1
            page = self._get(f"{API}?{urllib.parse.urlencode(params)}")
            if not isinstance(page, dict) or not isinstance(page.get("feed"), list):
                raise ProviderError("Bluesky: the feed is not a list")
            older = False
            for item in page["feed"]:
                post = to_post(item)
                at = _time(((item or {}).get("post") or {}).get("indexedAt", "")) if isinstance(item, dict) else None
                if at is not None and at < since:
                    older = True                 # the feed is newest first (a pinned post aside)
                    continue
                if post is not None:
                    posts.append(post)
            cursor = str(page.get("cursor") or "")
            if older or not cursor or not page["feed"]:
                break
        return posts

    def new_posts(self, accounts: list[str], since: int) -> list:
        """Posts by these accounts indexed since the Unix time `since`, oldest first."""
        found, self.failed = {}, []
        for handle in accounts:
            try:
                for post in self._feed(handle, since):
                    found[post.id] = post
            except ProviderError as exc:         # one account down: the others still count
                log.warning("Bluesky %s: %s", handle, exc)
                self.failed.append(handle)
        if accounts and len(self.failed) == len(accounts):
            raise ProviderError(f"Bluesky: every account failed ({len(accounts)})")
        return sorted(found.values(), key=lambda p: (p.created_at, p.id))

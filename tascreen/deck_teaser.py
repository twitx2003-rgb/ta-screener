"""The daily market deck's teaser, for the group (owner, 2026-12-12: "send it to the group;
no more messages in the private chat").

The deck itself is built on the owner's PC (OneDrive\\IDOP\\market_deck.py) and published to
the telegram-market-bot GitHub Pages site. Only this repository's secrets know the group, so
the PC starts deck.yml after publishing, and this reads the published deck.json back from the
site and posts a short teaser with the link. Nothing here is printed but a status line.
"""
from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo

SITE_URL = "https://twitx2003-rgb.github.io/telegram-market-bot/deck/"
ISRAEL = ZoneInfo("Asia/Jerusalem")


def fetch(url: str = SITE_URL + "deck.json", timeout: float = 20) -> dict:
    import requests

    resp = requests.get(url, timeout=timeout, headers={"Cache-Control": "no-cache"},
                        params={"t": datetime.now(ISRAEL).strftime("%Y%m%d%H%M")})
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict) or not data.get("headline"):
        raise ValueError("deck.json has no headline")
    return data


def teaser(data: dict, now: datetime | None = None) -> str:
    """The same teaser the PC used to send: date, headline, mood, three events, the link."""
    now = now or datetime.now(ISRAEL)
    esc = lambda s: html.escape(str(s or ""))  # noqa: E731
    url = f"{SITE_URL}?d={now:%Y-%m-%d}"       # a cache-buster: never yesterday's copy
    lines = [f"🎞 <b>המצגת היומית · {now:%d.%m}</b>", "", f"<b>{esc(data.get('headline'))}</b>"]
    mood = data.get("mood") if isinstance(data.get("mood"), dict) else {}
    if mood.get("label"):
        lines.append(f"מצב רוח בשוק: {esc(mood['label'])}")
    lines.append("")
    for event in (data.get("events") or [])[:3]:
        if isinstance(event, dict) and event.get("title"):
            lines.append(f"• {esc(event['title'])}")
    lines += ["", f'👈 <a href="{esc(url)}">לפתיחת המצגת</a>']
    return "\n".join(lines)

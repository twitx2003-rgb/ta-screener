"""The owner's own price alerts (owner, 2026-12-28: "tell me when NVDA crosses a price").

Set on a stock's screen in the app, kept in `price_alerts.json` on the private state repository's
branch `lists` ({"alerts": [{"id", "symbol", "price", "side", "made"}]}; web/vercel/_app/alarms.js
writes it). The live watch reads them every pass and tells the owner once when a pass's price is at
or past the line, then takes the alert off. Prices are up to 15 minutes late, and only of the
regular session. Never a symbol or a price in a log.
"""
from __future__ import annotations

import html
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from .errors import ProviderError
from .market.lists import Moved, Remote, remote_from_environment

log = logging.getLogger(__name__)

FILE = "price_alerts.json"
SIDES = ("up", "down")
LATE = 16            # minutes: how late the prices are


def clean(data: Any) -> list[dict[str, Any]]:
    """The alerts of the file that have a sensible shape."""
    out = []
    for a in (data or {}).get("alerts") or [] if isinstance(data, dict) else []:
        try:
            price = float(a["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(price) and price > 0 and a.get("side") in SIDES and a.get("id") and ":" in str(a.get("symbol")):
            out.append({**a, "id": str(a["id"]), "symbol": str(a["symbol"]), "price": price})
    return out


class Book:
    """The file on its branch. Without a key (a computer, a test) it is empty."""

    def __init__(self, remote: Remote | None):
        self.remote, self.last = remote, []

    @classmethod
    def from_environment(cls) -> "Book":
        return cls(remote_from_environment())

    def read(self) -> list[dict[str, Any]]:
        """The alerts now; when GitHub does not answer, the last ones read."""
        if self.remote is None:
            return []
        try:
            self.last = clean(self.remote.read(path=FILE)[0])
        except ProviderError as exc:
            log.warning("the price alerts were not read: %s", type(exc).__name__)
        return self.last

    def remove(self, ids: list[str]) -> bool:
        """Take the told ones off; again when the app wrote in between."""
        self.last = [a for a in self.last if a["id"] not in ids]
        try:
            for _ in range(5):
                data, version = self.remote.read(path=FILE)
                if data is None:
                    return True
                left = [a for a in data.get("alerts") or [] if str(a.get("id")) not in ids]
                try:
                    self.remote.write({**data, "alerts": left}, version, FILE, "price alerts told")
                    return True
                except Moved:
                    continue
        except ProviderError as exc:
            log.warning("the told price alerts were not removed: %s", type(exc).__name__)
        return False


def settled(alerts: list[dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
    """Not the ones made in the last LATE minutes: the watch's prices are from before they were set, and
    a stock that has just fallen under a line would be told as crossing it."""
    now, out = now or datetime.now(timezone.utc), []
    for a in alerts:
        try:
            made = datetime.fromisoformat(str(a.get("made")).replace("Z", "+00:00"))
        except ValueError:
            made = None
        if made is None or made.tzinfo is None or now - made >= timedelta(minutes=LATE):
            out.append(a)
    return out


def reached(alerts: list[dict[str, Any]], prices: dict[str, float]) -> list[dict[str, Any]]:
    return [a for a in alerts if (now := prices.get(a["symbol"])) is not None
            and (now >= a["price"] if a["side"] == "up" else now <= a["price"])]


def _price(x: float) -> str:
    return f"{x:,.2f}" if x >= 1 else f"{x:.4f}"


def message(alert: dict[str, Any], now: float) -> str:
    ticker = html.escape(alert["symbol"].split(":")[-1])
    way = "עלתה ל" if alert["side"] == "up" else "ירדה ל"
    return (f"🔔 <b>{ticker} {way}-{_price(now)}</b>\nההתראה שלך: {_price(alert['price'])}. היא נמחקה, ואפשר לקבוע חדשה "
            "במסך המניה.\n<i>המחיר באיחור של כ-15 דקות. לא ייעוץ השקעות.</i>")

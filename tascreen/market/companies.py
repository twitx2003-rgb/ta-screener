"""The universe without TradingView's screener: which stocks are followed, and how big they are.

TradingView stopped giving market caps in November 2026, so the saved universe stood still.
Here each known company's market cap is carried forward by its price:

    cap now = the last known cap x (price now / price on that day), both split-adjusted

That is exact but for shares issued or bought back since, a few percent a year. The known
companies are every one in any saved universe, so one that grew past the floor comes in and one
that fell under it goes out. Names, sectors and industries stay as saved: the money-flow map's
groups depend on them.

Companies listed since are not among them. With FINNHUB_API_KEY, stocks on Nasdaq Trader's
public symbol directory that we do not know are looked up at Finnhub (free: 60 calls a minute),
`LOOKUPS` a run, each remembered. Only a cap reported in US dollars is used: for a foreign
company's receipts Finnhub reports the home currency, and a guess would be wrong by a factor.

The day of each company's next report (`next_earnings`) was TradingView's too. The coming
REPORT_DAYS are read from Finnhub's calendar every night, and a day that has passed is cleared
(2026-12-22: the carried days stood still, and the night's research counts the days to a report).
"""
from __future__ import annotations

import json
import logging
import math
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import pandas as pd

from ..contracts import UNIVERSE
from ..errors import ProviderError
from ..store import Store, _write_json
from .http import Http
from .sources import NY, Source, ny_day

log = logging.getLogger(__name__)

LOOKUPS = 600                   # Finnhub calls a refresh (about 11 minutes)
REPORT_DAYS = 14                # how far ahead the next report's day is asked for every night
LOOKUP_AGAIN_DAYS = 90          # a small company is looked at again after this long
MIN_KEPT_SHARE = 0.7            # a refresh that loses more of the universe than this is refused
DIRECTORY = "https://www.nasdaqtrader.com/dynamic/symdir/"
EXCHANGES = {"N": "NYSE", "A": "AMEX", "P": "AMEX", "Z": "CBOE"}     # otherlisted.txt's letters
# a line of the directory that is not a company's common stock or receipts
NOT_STOCK = ("warrant", "right", "unit", "preferred", "notes", "debenture", "depositary shares", " etn", "fund", "trust")


def known(store: Store) -> pd.DataFrame:
    """Every company in any saved universe: its newest row, with the day it was true
    (`cap_day`: a refresh that carries a cap writes rows of its own, true on that day)."""
    frames = []
    for day in store.universe_days():
        frames.append(store.read_universe(day).assign(cap_day=day))
    if not frames:
        raise ProviderError("no saved universe to carry forward")
    rows = pd.concat(frames, ignore_index=True)
    rows = rows[pd.to_numeric(rows["market_cap"], errors="coerce") > 0]
    return rows.drop_duplicates("symbol", keep="last").reset_index(drop=True)


def carry(rows: pd.DataFrame, bars: dict[str, list[dict]], *, stale_days: int = 7,
          volume_days: int = 10) -> pd.DataFrame:
    """`rows` with today's market cap, close, volume and the average volume of `volume_days`
    sessions (fewer for a new listing). A stock without recent bars (gone, renamed, halted) is
    left out."""
    newest = max((ny_day(b[-1]["t"]) for b in bars.values() if b), default=None)
    out = []
    for row in rows.to_dict("records"):
        series = bars.get(row["symbol"].split(":")[-1]) or []
        if not series or (newest - ny_day(series[-1]["t"])).days > stale_days:
            continue
        then = [b for b in series if ny_day(b["t"]) <= row["cap_day"]]
        if not then:
            continue                       # no price on the cap's own day: nothing to scale by
        last, tail = series[-1], series[-volume_days:]
        out.append({**row, "market_cap": float(row["market_cap"]) * last["c"] / then[-1]["c"],
                    "close": last["c"], "volume": last["v"],
                    "avg_volume": sum(b["v"] for b in tail) / len(tail),
                    # TradingView's own indicators were kept for cross-checks only
                    "tv_rsi": math.nan, "tv_ema50": math.nan, "tv_ema200": math.nan, "tv_rating": math.nan})
    return pd.DataFrame(out, columns=list(rows.columns))


# ------------------------------------------------------------------------ new listings
def _text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return answer.read().decode("utf-8", "replace")


def directory(get: Callable[[str], str] = _text, *, funds: bool = False) -> dict[str, tuple[str, str]]:
    """ticker -> ("EXCHANGE:TICKER", the name), from Nasdaq Trader's daily files: every listed
    US stock but test issues; with `funds`, the ETFs too."""
    out: dict[str, tuple[str, str]] = {}
    for file, exchange_column in (("nasdaqlisted.txt", None), ("otherlisted.txt", "Exchange")):
        try:
            lines = get(DIRECTORY + file).splitlines()
        except (OSError, TimeoutError) as exc:
            raise ProviderError(f"the symbol directory did not answer ({type(exc).__name__})") from None
        head = lines[0].split("|")
        for line in lines[1:]:
            cells = dict(zip(head, line.split("|")))
            ticker = (cells.get("Symbol") or cells.get("ACT Symbol") or "").strip()
            if not ticker or line.startswith("File Creation") or cells.get("Test Issue") != "N" \
                    or (cells.get("ETF") == "Y" and not funds) or "$" in ticker:
                continue
            exchange = "NASDAQ" if exchange_column is None else EXCHANGES.get(cells.get(exchange_column) or "")
            if exchange:
                out[ticker] = (f"{exchange}:{ticker}", str(cells.get("Security Name") or "").strip())
    if len(out) < 1000:
        raise ProviderError(f"the symbol directory holds only {len(out)} stocks")
    return out


class Finnhub:
    PROFILE = "https://finnhub.io/api/v1/stock/profile2"
    CALENDAR = "https://finnhub.io/api/v1/calendar/earnings"

    def __init__(self, key: str, http: Http | None = None):
        self.http = http or Http("finnhub", spacing_s=1.1, headers={"X-Finnhub-Token": key})

    def profile(self, ticker: str) -> dict[str, Any] | None:
        """{"cap": US dollars, "industry", "name"} or None when Finnhub has no dollar cap."""
        answer = self.http.json(self.PROFILE, {"symbol": ticker})
        if not isinstance(answer, dict) or answer.get("currency") != "USD":
            return None
        try:
            cap = float(answer.get("marketCapitalization") or 0) * 1e6       # reported in millions
        except (TypeError, ValueError):
            return None
        return {"cap": cap, "industry": str(answer.get("finnhubIndustry") or ""),
                "name": str(answer.get("name") or "")} if cap > 0 else None

    def logo(self, ticker: str) -> str:
        """The address of the company's logo, "" when Finnhub has none (funds, unknown stocks)."""
        answer = self.http.json(self.PROFILE, {"symbol": ticker})
        return str(answer.get("logo") or "").strip() if isinstance(answer, dict) else ""

    def reports(self, day: date) -> list[dict[str, str]]:
        """The companies that report on `day`: [{"ticker", "when"}], "bmo" before the open, "amc"
        after the close, "" unknown."""
        return [{"ticker": str(r["symbol"]), "when": str(r.get("hour") or "")} for r in self._calendar(day)]

    def results(self, day: date) -> list[dict[str, Any]]:
        """The ones of `day` whose earnings a share are out: [{"ticker", "when", "eps",
        "eps_forecast", "revenue", "revenue_forecast"}], None where Finnhub has no number."""
        return [{"ticker": str(r["symbol"]), "when": str(r.get("hour") or ""), "eps": r["epsActual"],
                 "eps_forecast": r.get("epsEstimate"), "revenue": r.get("revenueActual"),
                 "revenue_forecast": r.get("revenueEstimate")} for r in self._calendar(day) if r.get("epsActual") is not None]

    def _calendar(self, day: date) -> list[dict[str, Any]]:
        """A day at a time: one answer holds 1,500 rows at most, fewer than a busy week has."""
        answer = self.http.json(self.CALENDAR, {"from": day.isoformat(), "to": day.isoformat()})
        rows = answer.get("earningsCalendar") if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            raise ProviderError("finnhub: the earnings calendar has another shape")
        return [r for r in rows if r.get("symbol") and r.get("date") == day.isoformat()]


def next_reports(rows: pd.DataFrame, finnhub: Finnhub | None, today: date) -> pd.DataFrame:
    """`rows` with `next_earnings` as known tonight (after the close of `today`)."""
    found: dict[str, str] = {}
    if finnhub is not None:
        try:
            for day in (today + timedelta(days=i) for i in range(REPORT_DAYS)):
                if day.weekday() < 5:
                    for r in finnhub.reports(day):
                        if day > today or r["when"] == "amc":      # this morning's is behind us
                            found.setdefault(r["ticker"], day.isoformat())
        except ProviderError as exc:
            log.warning("the days of the reports were not refreshed: %s", type(exc).__name__)
    saved = [str(d)[:10] if d is not None and d == d and str(d)[:10] >= today.isoformat() else None
             for d in rows["next_earnings"]]
    return rows.assign(next_earnings=[found.get(s.split(":")[-1], d) for s, d in zip(rows["symbol"], saved)])


def _seen_path(root: Path) -> Path:
    return Path(root) / "companies_seen.json"


def new_listings(store: Store, have: set[str], finnhub: Finnhub, floor: float, today: date, *,
                 listed: dict[str, tuple[str, str]] | None = None, lookups: int = LOOKUPS) -> list[dict[str, Any]]:
    """Rows for companies over `floor` that no saved universe holds."""
    path = _seen_path(store.root)
    try:
        seen = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        seen = {}
    listed = directory() if listed is None else listed
    again = (today - timedelta(days=LOOKUP_AGAIN_DAYS)).isoformat()
    todo = [t for t, (symbol, name) in listed.items()
            if t not in have and seen.get(t, "") < again and not any(w in name.lower() for w in NOT_STOCK)]
    todo.sort(key=lambda t: seen.get(t, ""))
    rows = []
    for ticker in todo[:lookups]:
        try:
            profile = finnhub.profile(ticker)
        except ProviderError as exc:
            log.warning("new listings stopped: %s", type(exc).__name__)
            break
        seen[ticker] = today.isoformat()
        if profile and profile["cap"] >= floor:
            symbol, name = listed[ticker]
            rows.append({"symbol": symbol, "exchange": symbol.split(":")[0], "ticker": ticker,
                         "description": profile["name"] or name, "subtype": "common", "sector": None,
                         "industry": profile["industry"] or None, "currency": "USD", "market_cap": profile["cap"]})
    _write_json(path, seen)
    return rows


# --------------------------------------------------------------------------- the refresh
def refresh(store: Store, source: Source, floor: float, *, drop_exchanges=(), drop_subtypes=(),
            finnhub: Finnhub | None = None, now: datetime | None = None, volume_days: int = 10,
            listed: dict[str, tuple[str, str]] | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """(the universe over `floor`, a summary of counts), not saved."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(NY)).date()
    rows = known(store)
    added = []
    if finnhub is not None:
        try:
            added = new_listings(store, set(rows["ticker"]), finnhub, floor, today, listed=listed)
        except ProviderError as exc:
            log.warning("new listings not checked: %s", exc)
    if added:
        rows = pd.concat([rows, pd.DataFrame(added).assign(cap_day=today)], ignore_index=True)
    rows = rows[~rows["exchange"].isin(drop_exchanges) & ~rows["subtype"].isin(drop_subtypes)]
    tickers = [s.split(":")[-1] for s in rows["symbol"]]
    oldest = min(rows["cap_day"])
    # the average's sessions in calendar days, with room for the holidays between them
    back = timedelta(days=volume_days * 7 // 5 + 12)
    bars = source.daily(tickers, min(oldest - timedelta(days=6), today - back), today)
    carried = carry(rows, bars, volume_days=volume_days)
    kept = carried[carried["market_cap"] >= floor].sort_values("market_cap", ascending=False)
    previous = store.latest_universe()
    before = 0 if previous is None else int((previous[1]["market_cap"] >= floor).sum())
    if len(kept) < MIN_KEPT_SHARE * before:
        raise ProviderError(f"universe refresh refused: {len(kept)} stocks over the floor, {before} before")
    kept = next_reports(kept.reindex(columns=list(UNIVERSE.columns)), finnhub, today)
    frame = kept.reset_index(drop=True)
    old = set() if previous is None else set(previous[1].loc[previous[1]["market_cap"] >= floor, "symbol"])
    summary = {"fetched_at": now.isoformat(timespec="seconds"), "source": source.name, "min_market_cap": floor,
               "known": int(len(rows)), "with_prices": int(len(carried)), "kept": int(len(frame)),
               "in": len(set(frame["symbol"]) - old), "out": len(old - set(frame["symbol"])),
               "new_listings": len(added)}
    return UNIVERSE.validate(frame), summary

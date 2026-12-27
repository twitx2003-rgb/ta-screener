"""The night's data for the owner's app (tascreen/web/app/), from what the runs already keep:
no price source is asked for anything, nothing is worked out twice.

    snapshot.json          the bot's list with its levels, the money-flow map, what became of the
                           stocks that were sent, the market's breadth
    stocks/<letter>.json   every followed stock: closes of half a year, its place in the map, its
                           chart patterns
    symbols.json           [ticker, name] of all of them, for the search
    analyses.json          the technical analysis of every stock on the lists (its chart: img/<day>/)
    logos.json, logos/     the companies' logos (tascreen/market/logos.py)

Only on the branch `app` of the private state repository (tascreen/appfeed.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any, Callable

import pandas as pd

from . import appfeed, flow, followup, setups_list
from .analyst import load_rules, writer
from .analyst.chart import render
from .analyst.facts import analyse
from .errors import ProviderError
from .market_hours import next_sessions, session_bounds
from .store import Store
from .web.data import ScanView
from .web.labels import INDUSTRIES, SECTORS

log = logging.getLogger(__name__)

CLOSES = 126                       # half a year of sessions
SPARK = 45                         # the small line beside a stock on the list
PATTERNS_SHOWN = 4
SESSIONS_AHEAD = 12                # the trading days the app knows, holidays and short days too
MARKET_TZ = "America/New_York"


def _num(x: Any, digits: int = 2) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, digits) if math.isfinite(x) else None


def _price(x: Any) -> float | None:
    value = _num(x, 6)
    return value if value is None else round(value, 4 if abs(value) < 1 else 2)


def _text(x: Any) -> str | None:
    return x.strip() if isinstance(x, str) and x.strip() else None


def _closes(bars: pd.DataFrame | None, upto: date) -> pd.DataFrame | None:
    if bars is None or bars.empty:
        return None
    return bars.loc[bars["timestamp"].dt.date <= upto]


def stocks(store: Store, view: ScanView, snap: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """ticker -> what its page shows."""
    d = view.detections
    chart = d.loc[(d["family"] == "chart") & d["status"].isin(["breakout", "forming"])]
    patterns: dict[str, list[dict]] = {}
    for r in chart.to_dict("records"):
        have = patterns.setdefault(r["symbol"], [])
        if len(have) < PATTERNS_SHOWN:
            line = r["breakout_price"] if r["status"] == "breakout" else r["trigger_down" if r["direction"] == "bearish"
                                                                            else "trigger_up"]
            have.append({"name": r["name_he"], "status": r["status"], "direction": r["direction"],
                         "line": _price(line), "target": _price(r.get("target")), "day": r["event_day"].isoformat()})
    rated = (snap or {}).get("stocks") or {}
    out = {}
    for row in view.stocks.to_dict("records"):
        bars = _closes(store.read_bars(row["symbol"]), view.day)
        if bars is not None and len(bars) >= 2:
            one = page(row, bars, patterns.get(row["symbol"], []), rated.get(row["symbol"]))
            out[one["ticker"]] = one
    return out


def page(row: dict[str, Any], bars: pd.DataFrame, patterns: list[dict] = (), x: dict[str, Any] | None = None) -> dict[str, Any]:
    """What one stock's screen shows; of a stock the scan does not cover, `row` has its name at most."""
    close, last, year = bars["close"].astype(float), bars.tail(CLOSES), bars.tail(252)
    averages = {str(n): _price(close.tail(n).mean()) for n in (20, 50, 150) if len(close) >= n}
    one = {"symbol": row["symbol"], "ticker": row["symbol"].split(":")[-1], "name": _text(row.get("description")),
           "group": INDUSTRIES.get(row.get("industry") or "") or SECTORS.get(row.get("sector") or ""),
           "cap": _num(row.get("market_cap"), 0), "day": last["timestamp"].iloc[-1].date().isoformat(),
           "close": _price(close.iloc[-1]), "change": _num((close.iloc[-1] / close.iloc[-2] - 1) * 100),
           "volume": _num(row.get("rel_volume")), "averages": averages,
           "high": _price(year["high"].max()), "low": _price(year["low"].min()),
           "days": [t.strftime("%y%m%d") for t in last["timestamp"]], "closes": [_price(c) for c in last["close"]],
           "earnings": _day(row.get("next_earnings")), "patterns": list(patterns)}
    if x:
        one.update(rs=x.get("rs"), missing=x.get("missing") or [], passes=bool(x.get("passes")))
    return {k: v for k, v in one.items() if v is not None}


def _day(value: Any) -> str | None:
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    return None if stamp is pd.NaT else stamp.date().isoformat()


def bot_list(store: Store, view: ScanView, break_atr: float, line_pct: tuple[float, float] = (2.0, 2.0)) -> dict[str, Any]:
    """The bot's list: each stock with why it is there, its level, its exit (a close more than
    `break_atr` ATRs under the level: setups_list.review; none yet for one that waits under its
    breakout line) and its target. First the ones at their breakout line (`at_line`: from
    `line_pct`[0] % under it to `line_pct`[1] % over it), the nearest first; then the newest."""
    state = setups_list.read(store.root)
    names = dict(zip(view.stocks["symbol"], view.stocks["description"])) if "description" in view.stocks else {}
    entries = []
    for e in state.get("entries") or []:
        bars = _closes(store.read_bars(e["symbol"]), view.day)
        level, atr = e.get("watch"), e.get("atr")
        has_level, waits = e.get("level") != "none" and _num(level) is not None, e.get("broke") is False
        one = {"symbol": e["symbol"], "ticker": e["symbol"].split(":")[-1], "name": _text(names.get(e["symbol"])),
               "kind": e.get("kind"), "kind_he": setups_list.KIND_HE.get(e.get("kind") or "", ""),
               "text": e.get("text"), "since": e.get("since"), "mine": bool(e.get("from_lists")),
               "target": _price(e.get("target")), "level": _price(level) if has_level else None,
               "exit": _price(float(level) - break_atr * float(atr)) if has_level and not waits and _num(atr) is not None else None}
        if bars is not None and len(bars) > 1:
            close = bars["close"].astype(float)
            one.update(close=_price(close.iloc[-1]), change=_num((close.iloc[-1] / close.iloc[-2] - 1) * 100),
                       spark=[_price(c) for c in close.tail(SPARK)])
            if has_level and e.get("level") == "line":
                one["from_line"] = _num((close.iloc[-1] / float(level) - 1) * 100)
                one["at_line"] = -line_pct[0] <= one["from_line"] <= line_pct[1] or None
        entries.append({k: v for k, v in one.items() if v is not None})
    entries.sort(key=lambda e: (e.get("since") or "", e["ticker"]), reverse=True)
    entries.sort(key=lambda e: (0, abs(e["from_line"])) if e.get("at_line") else (1, 0.0))
    left = [{"ticker": e["symbol"].split(":")[-1], "reason": setups_list.REASONS.get(e.get("reason"), "")}
            for e in state.get("events") or [] if e.get("what") == "removed"]
    return {"day": state.get("day"), "entries": entries, "left": left}


def analyses(store: Store, view: ScanView, symbols: list[str], to_png: Callable[[str], bytes] | None,
             workers: int = 4, names: dict[str, str] | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, bytes]]:
    """(ticker -> {"day", "parts", "image"}, the charts' files): the analysis of each of `symbols` as
    the $SYMBOL one, but in the program's own words (writer.plain): no model, so it is there for all
    of them. One that fails is left out, and one whose chart fails goes without it. A stock the scan
    does not cover (one of the owner's own) brings its screen with it, "stock"; `names`: their names."""
    names = {**(names or {}), **(dict(zip(view.stocks["symbol"], view.stocks["description"])) if "description" in view.stocks else {})}
    covered = set(view.stocks["symbol"])
    rules = load_rules()

    def one(symbol: str) -> tuple[str, dict[str, Any], bytes | None] | None:
        try:
            bars = _closes(store.read_bars(symbol), view.day)
            if bars is None or len(bars) < 60:
                return None
            analysis = analyse(bars, symbol)
            written = writer.plain(analysis, rules=rules, name=_text(names.get(symbol)))
            parts = [{"part": p["part"], "signal": p["signal"], "title": p["title"], "text": p["text"]} for p in written["parts"]]
        except Exception as exc:  # noqa: BLE001 - one stock never stops the rest
            log.warning("the analysis of %s failed: %s", symbol, type(exc).__name__)
            return None
        png = None
        if to_png is not None:
            try:
                cited = {c for p in written["parts"] for c in p["cites"]}
                png = to_png(render(bars, analysis, name=written["name"], cited=cited))
            except Exception as exc:  # noqa: BLE001
                log.warning("the chart of %s failed: %s", symbol, type(exc).__name__)
        text = {"day": analysis.last_day, "parts": parts}
        if symbol not in covered:
            text["stock"] = page({"symbol": symbol, "description": names.get(symbol)}, bars)
        return symbol.split(":")[-1], text, png

    out, files = {}, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for found in pool.map(one, dict.fromkeys(symbols)):
            if found is None:
                continue
            ticker, text, png = found
            if png:
                text["image"] = f"img/{view.day.isoformat()}/{hashlib.sha256(png).hexdigest()[:16]}.png"
                files[text["image"]] = png
            out[ticker] = text
    return out, files


BATCH, PAUSE_S = 50, 60.0        # GitHub refuses many new files at once (240 charts, 2026-12-27)


def save_analyses(branch: appfeed.Branch, found: dict[str, dict[str, Any]], pictures: dict[str, bytes],
                  sleep: Callable[[float], None] = time.sleep) -> int:
    """The analyses onto the app's branch, some at a time with a pause between them, so a refusal
    costs the last ones alone; a chart that is there already is not sent again. When all are
    saved, the analyses of stocks on no list any more go. Returns how many charts were sent."""
    have = {x.get("image") for x in (branch.read("analyses.json", branch.head()) or {}).values()}
    new = {p: data for p, data in pictures.items() if p not in have}
    due, sent = [t for t, x in found.items() if x.get("image") in new], 0
    ready = {t: x for t, x in found.items() if x.get("image") not in new}

    def write(files: dict[str, bytes], only: bool) -> None:
        now = dict(ready)
        dump = lambda all_: json.dumps(all_, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()  # noqa: E731
        for wait in (PAUSE_S, 2 * PAUSE_S, None):
            try:
                return branch.write(files, lambda head: {"analyses.json": dump(
                    now if only else {**(branch.read("analyses.json", head) or {}), **now})})
            except ProviderError:
                if wait is None:
                    raise
                sleep(wait)

    for start in range(0, len(due), BATCH):
        if start:
            sleep(PAUSE_S)
        some = due[start:start + BATCH]
        ready.update({t: found[t] for t in some})
        files = {found[t]["image"]: new[found[t]["image"]] for t in some}
        write(files, only=start + BATCH >= len(due))
        sent += len(files)
    if not due:
        write({}, only=True)
    return sent


def _group(g: dict[str, Any]) -> dict[str, Any]:
    names = INDUSTRIES if g.get("kind") == "industry" else SECTORS
    return {"name": names.get(g["name"], g["name"]), "r63": _num((g.get("r63") or 0) * 100, 1),
            "flow": _num(g.get("flow"), 3), "quadrant": g.get("quadrant")}


def money(snap: dict[str, Any] | None) -> dict[str, Any] | None:
    if not snap or not snap.get("stocks"):
        return None
    lead = set(snap.get("leading_industries") or [])
    industries = snap.get("industries") or []
    best = sorted((s for s in snap.get("passing") or [] if s in snap["stocks"]), key=lambda s: -snap["stocks"][s]["rs"])
    return {"day": snap["day"], "market": {k: _num((v or 0) * 100, 1) for k, v in (snap.get("benchmark") or {}).items()},
            "leading": [_group(g) for g in industries if g["name"] in lead][:8],
            "fading": [_group(g) for g in reversed(industries)
                       if g.get("quadrant") in ("lagging", "weakening") and (g.get("flow") or 0) < 0][:5],
            "stocks": [{"ticker": snap["stocks"][s]["ticker"], "rs": snap["stocks"][s]["rs"]} for s in best[:12]],
            "passing": len(snap.get("passing") or []), "followed": len(snap["stocks"])}


def results(store: Store, target: date, benchmark: str) -> dict[str, Any]:
    """What became of everything sent in the last weeks (tascreen/followup.py)."""
    items = followup.followed(store, target)
    rows = [{"ticker": x["symbol"].split(":")[-1], "kind": x["kind"], "kind_he": followup.KIND_HE[x["kind"]],
             "day": x["day"], "event": x["event"], "end": x["end"].isoformat(), "pct": _num(x["pct"], 1),
             "entry": _price(x["entry"]), "last": _price(x["last"]), "exit": _price(x.get("exit")),
             "target": _price(x.get("target"))} for x in followup.newest(items)]
    rows.sort(key=lambda x: (x["event"] is not None, -(x["pct"] or 0)))
    table = followup.results(items, store.read_bars(benchmark))
    return {"items": rows, "table": [{"kind": k, "name": followup.KINDS_HE[k], **{
        f: (_num(v, 1) if isinstance(v, float) else v) for f, v in r.items()}} for k, r in table.items()]}


def build(store: Store, view: ScanView, *, benchmark: str, break_atr: float,
          now: datetime | None = None, line_pct: tuple[float, float] = (2.0, 2.0)) -> dict[str, bytes]:
    """path -> content of every file of the night."""
    snap = flow.read(store.root, view.day.isoformat())
    every = stocks(store, view, snap)
    above = view.stocks["close"] > view.stocks["sma150"]
    known = view.stocks["sma150"].notna()
    snapshot = {"day": view.day.isoformat(),
                "at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
                "sessions": [[t.astimezone(timezone.utc).isoformat() for t in session_bounds(d, MARKET_TZ)]
                             for d in [view.day, *next_sessions(view.day, SESSIONS_AHEAD)]],
                "breadth": _num(above[known].mean() * 100, 0) if known.any() else None,
                "list": bot_list(store, view, break_atr, line_pct), "flow": money(snap),
                "results": results(store, view.day, benchmark)}
    files: dict[str, Any] = {"snapshot.json": snapshot,
                             "symbols.json": [[t, x.get("name") or ""] for t, x in sorted(every.items())],
                             "quotes.json": {t: [x["close"], x.get("change")] for t, x in sorted(every.items())}}
    for ticker, one in sorted(every.items()):
        files.setdefault(f"stocks/{shard(ticker)}.json", {})[ticker] = one
    return {p: json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            for p, data in files.items()}


def first(files: dict[str, bytes]) -> list[str]:
    """The stocks the app shows first: the bot's list, the money flow, what was sent."""
    snapshot = json.loads(files["snapshot.json"])
    return [x["ticker"] for part in (snapshot["list"]["entries"], snapshot["list"]["left"], (snapshot["flow"] or {}).get("stocks") or [],
                                     snapshot["results"]["items"]) for x in part]


def by_size(files: dict[str, bytes]) -> list[str]:
    every = {t: one.get("cap") or 0 for path, data in files.items() if path.startswith("stocks/")
             for t, one in json.loads(data).items()}
    return sorted(every, key=lambda t: -every[t])


def shard(ticker: str) -> str:
    return ticker[0].upper() if ticker[:1].isascii() and ticker[:1].isalpha() else "0"


def publish(feed: appfeed.Feed, files: dict[str, bytes], today: date) -> dict[str, Any]:
    feed.branch.write(files)
    out: dict[str, Any] = {"files": len(files)}
    if today.weekday() == 5:                 # Saturday: the quiet day
        out["pruned"] = feed.branch.prune(today)
    return out

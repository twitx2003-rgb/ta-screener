"""The bot's own TradingView watchlist: the owner's setups only (owner, 2026-10-05: "focus on
the setups I gave you, accurate and good, as I defined them, without wedges"; the list
itself: 2026-10-02, "refreshes itself and does not keep what did not work out").

The setups, from the chart analyst's own facts (analyst/support.py), each in an uptrend (the
close above a rising 150-day average) and on stocks the bot follows (the universe's market-cap
and volume floors):
- ma150: a test of the 150-day average that held in the last `entry_sessions` sessions, the
  bounce on at least `min_bounce_volume` times the average volume; also a breakout above
  the 150-day average whose retest held so;
- ma20: the same on the 20-day average while it rises, the bounce on at least
  `ma20_bounce_volume` (owner, 2026-10-06, after the study: high volume only, and a first hold
  is enough; `ma20_needs_strong` brings back "holds in a row");
- retest: a chart-pattern breakout (not a wedge, `exclude_patterns`) or a resistance-zone
  breakout whose retest held so;
- breakout: a chart-pattern breakout (not a wedge) in the last `entry_sessions` sessions, on
  at least `min_breakout_volume` times the average volume: on the list to follow its retest;
- line (owner, 2026-12-27: "not stretched, exactly at the breakout line"): a forming pattern whose
  breakout line is at most `alerts.verge_pct` over the close, on a stock that passes the money-flow
  filter (`line_setups`). It waits (`broke` false) until a close over the line; from then on it is held
  like every breakout.

Near the line only (the same request): a setup on a line goes in at most `alerts.max_above_pct` over
it (`near_line`), and an entry more than `leave_above_pct` over its line leaves.

In a weak market (under `weak_market_pct` of the followed stocks above their 150-day average)
only the 150-day holds go in (owner, 2026-10-06, after the study: the other setups failed most
there). An entry that no longer meets the list's rules (`qualifies`) leaves at the review.

At least `min_size` entries (owner, 2026-10-06: "at least ten stocks"): when the strict
setups above are fewer, the list is filled with the same setups at the owner's own words,
the bounce on volume that is not weak (`fill_bounce_volume`) up to `fill_sessions` sessions
back (a fresh breakout on at least average volume), best first; they are marked `filled`.

Once per session, after the evening report:
1. Review (our rules, not Bulkowski's): an entry leaves when a session closes more than
   `support_break_atr` (analyst rules) below its level (the average, or the broken line
   followed with its slope), when a pattern's target is reached (it worked), after
   `keep_sessions` sessions without a new hold, or when the scan no longer covers the stock.
   And (owner, 2026-11-04: "edit the whole list by the rules we made") when it no longer
   passes the whole money-flow filter or is stretched (opportunities.stretched); what was sent
   tonight stays the night.
2. In: tonight's setups, on stocks that pass and are not stretched, and all the night's
   opportunities (opportunities.find; the ones sent are only part of them); a stock already on
   the list is renewed (a breakout whose retest held becomes a retest). The oldest leave first
   over `max_size`.
3. TradingView: missing symbols are added, and symbols this bot added that left are removed;
   a symbol the owner put there by hand stays. Only this list's id can be edited
   (tv.mcp_client.OwnListSession).
4. What changed goes to the owner's PRIVATE chat.

The stocks scanned: the ones the scan covers, plus the US-listed stocks and funds on the
owner's own TradingView lists (all but this one; `owner_lists`, owner 2026-10-06: "research
all the stocks on all my watchlists") that trade at least the universe's volume floor. Their
entries say so (`from_lists`).

And `open_after_minutes` after the open (owner, 2026-10-06: "update at the open and the
close"; the live watch runs it, without bars): an entry whose price is already more than
`support_break_atr` ATRs under the level it was left with last night (`watch`, `atr`)
leaves, and the list is refilled from last night's next-best candidates (`pool`) still
above their level, up to `min_size`.

The entries are kept in the private state repo (data/setups_list.json); public logs get
counts only. The daily deck shows the list, without prices and without the stocks that are
there from the owner's own lists (deck.bot_list; owner, 2026-12-23).
"""
from __future__ import annotations

import html
import json
import math
import os
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from .fields import pick
from .indicators import atr as atr_series
from .indicators import sma
from .patterns.levels import day_of
from .store import _write_json
from .tv.data import fetch_in_session
from .web.data import ScanView

NAME = "הבוט: סטאפים ופריצות"        # the list's name in TradingView, given when it was created
GET = "mcp-watchlist-get-watchlist"   # {"watchlist": {"id", "name", "symbols": [...]}} (live, 2026-10-02)
ADD = "mcp-watchlist-add-to-watchlist"
REMOVE = "mcp-watchlist-remove-from-watchlist"
LISTS = "mcp-watchlist-list-watchlists"   # {"watchlists": [{"id", "name", "symbols", ...}]} (live, 2026-10-06)
# 1: the research team's picks; 2 (2026-10-05): the owner's setups; 3 (2026-10-06): his own lists
# and foreign companies scanned too. A new version rebuilds the list at once (run.py).
VERSION = 7                 # 7: at the breakout line (2026-12-27)
                            # 4: the recommended stocks too (2026-10-31); 5: the whole filter, none stretched (2026-11-04)
                            # 6: only the pick exchanges, Nasdaq (owner, 2026-11-24)
# one entry a stock: the first of these it shows; the last four are the stocks the bot
# recommended in Telegram (owner, 2026-10-31: "every stock you send me goes into TradingView")
KINDS = ("line", "retest", "ma150", "breakout", "ma20", "alert", "pick", "opp", "flow")

KIND_HE = {"line": "על קו הפריצה", "ma150": "ממוצע 150", "ma20": "ממוצע 20", "retest": "בדיקה אחרי פריצה", "breakout": "פריצה",
           "alert": "התראת פריצה", "pick": "בחירת דוח הערב", "opp": "הזדמנות בממוצע עולה",
           "flow": "מובילה בזרימת הכסף"}
SENT_TEXT = {"alert": "נשלחה כהתראת פריצה בזמן המסחר", "pick": "נבחרה בדוח הערב",
             "opp": "נשלחה כהזדמנות: חזרה לממוצע עולה",
             "flow": "מובילה בזרימת הכסף (מפת השבוע)"}
REASONS = {
    "fell_ma": "נסגרה מתחת לממוצע: התמיכה נשברה",
    "fell_back": "נסגרה מתחת לקו שנפרץ: הפריצה לא החזיקה",
    "target": "הגיעה ליעד ✅",
    "stale": "הסטאפ כבר לא טרי: לא התחדש בימים האחרונים",
    "room": "פינוי מקום לחדשות",
    "unfollowed": "כבר לא ברשימת המניות של הבוט (מחזור מסחר או שווי)",
    "redefined": "לא עומדת בהגדרות החדשות של הרשימה",
    "opened_below": "נפתחה מתחת לרמה שלה: התמיכה נשברה בפתיחה",
    "trend": "המגמה העולה נשברה (מתחת לממוצעים הארוכים או רחוק מהשיא)",
    "flow": "לא עוברת יותר את מסנן זרימת הכסף",
    "stretched": "מתוחה מדי: רחוקה מממוצע 50",
    "ran": "כבר רצה רחוק מקו הפריצה",
    "away": "התרחקה מתחת לקו הפריצה",
    "exchange": "הרשימה עכשיו רק למניות נאסד״ק",
}
WEAK_MARKET_KINDS = ("ma150",)            # what may go in while the market is weak


# ------------------------------------------------------------------ state
def path(data_dir: Path) -> Path:
    return data_dir / "setups_list.json"


def read(data_dir: Path) -> dict[str, Any]:
    try:
        state = json.loads(path(data_dir).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def write(data_dir: Path, state: dict[str, Any]) -> None:
    _write_json(path(data_dir), state)


# ------------------------------------------------------------------ the owner's lists
def owner_symbols(payload: dict, *, exclude: set[str], exchanges: tuple[str, ...]) -> list[str]:
    """Every symbol on the owner's TradingView lists but `exclude` (this list's id), on
    `exchanges` only, section headers dropped; sorted, each once."""
    out = set()
    for wl in pick(payload, ["watchlists"], context=LISTS) or []:
        if str(pick(wl, ["id"], context=LISTS)) in exclude:
            continue
        for s in pick(wl, ["symbols"], context=LISTS) or []:
            if isinstance(s, str) and ":" in s and not s.startswith("###") and s.split(":")[0] in exchanges:
                out.add(s)
    return sorted(out)


def liquid(bars: pd.DataFrame | None, floor: float, day: date, *, days: int = 10) -> bool:
    """Bars up to `day` whose last `days` sessions average at least `floor` shares a day."""
    if bars is None or len(bars) < 10 or day_of(bars["timestamp"].iloc[-1]) != day:
        return False
    return float(bars["volume"].tail(days).mean()) >= floor


# ------------------------------------------------------------------ the setups of one stock
def _finite(x: Any) -> bool:
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _dm(day: str) -> str:
    return f"{day[8:10]}/{day[5:7]}"


def qualifies(entry: dict[str, Any], cfg) -> bool:
    """Whether an entry still meets the list's rules as they are now (a rule tightened since
    it went in takes it out): no excluded pattern, a 20-day bounce on enough volume."""
    if entry.get("pattern") in cfg.exclude_patterns:
        return False
    if entry.get("kind") == "ma20" and _finite(entry.get("volume")):
        return float(entry["volume"]) >= cfg.ma20_bounce_volume
    return True


def setups_of(bars: pd.DataFrame, analysis, cfg, *, weak_market: bool = False) -> list[dict[str, Any]]:
    """The owner's setups in one stock's analysis, best first (KINDS order). Each: kind, text,
    volume (the bounce's or the breakout's, x the 50-day average), since (the session that
    made it), the level to watch and, for a pattern, its key and target."""
    from .analyst.facts import _broken_line

    facts, drawings = analysis.facts, analysis.drawings
    value = lambda key: (facts.get(key) or {}).get("value")          # noqa: E731
    vs150 = value("vs_sma150_pct")
    if not (_finite(vs150) and float(vs150) > 0 and value("sma150.direction") == "עולה"):
        return []                                          # only in an uptrend
    days = bars["timestamp"].map(day_of).astype(str).tolist()
    last = len(days) - 1
    atr = float(value("atr")) if _finite(value("atr")) else math.nan
    out: list[dict[str, Any]] = []

    def strict(ago: int, vol: float, floor: float) -> bool:
        return ago <= cfg.entry_sessions and vol >= floor

    def held(key: str) -> tuple[int, float] | None:
        """(sessions ago, the bounce's volume) of a hold decided lately on volume that is not
        weak (the filling threshold; `strict` tells the list's own)."""
        text, ago, vol = str(value(key) or ""), value(f"{key}_sessions_ago"), value(f"{key}_volume_ratio")
        if ("החזיק" in text and "נשבר" not in text and isinstance(ago, int) and ago <= cfg.fill_sessions
                and _finite(vol) and float(vol) > cfg.fill_bounce_volume):
            return ago, float(vol)
        return None

    def line_of(key: str) -> dict[str, Any]:
        """A pattern's broken line, as tonight's value and its slope a session."""
        d = drawings[key]
        index = {day: i for i, day in enumerate(days)}
        b = index.get(str(d.get("breakout_day")))
        at = _broken_line(d.get("lines") or [], float(d["breakout"]), index, b if b is not None else last)
        slope = float(at(last) - at(last - 1))
        return {"level": "line", "line": float(at(last)), "slope": slope, "line_day": days[last],
                "watch": float(at(last)) + slope}

    patterns = [k for k, d in drawings.items() if d.get("type") == "pattern" and d.get("family") == "chart"
                and d.get("direction") == "bullish" and d.get("status") == "breakout"
                and d.get("pattern") not in cfg.exclude_patterns and _finite(d.get("breakout"))]
    for key in patterns:                                   # a pattern's breakout retested
        if (h := held(f"{key}.retest")) is not None:
            out.append({"kind": "retest", "pattern": drawings[key]["pattern"],
                        "text": f"{value(f'{key}.retest')} (תבנית {value(f'{key}.name')})",
                        "volume": h[1], "since": days[last - h[0]], "target": value(f"{key}.target"),
                        "strict": strict(*h, cfg.min_bounce_volume), **line_of(key)})
    for key in sorted(k.rsplit(".", 1)[0] for k in facts if k.startswith("zone_") and k.endswith(".retest")):
        if (h := held(f"{key}.retest")) is not None:       # a resistance zone's breakout retested
            out.append({"kind": "retest", "pattern": None, "text": str(value(f"{key}.retest")),
                        "volume": h[1], "since": days[last - h[0]], "target": None,
                        "strict": strict(*h, cfg.min_bounce_volume),
                        "level": "line", "line": float(value(f"{key}.high")), "slope": 0.0,
                        "line_day": days[last], "watch": float(value(f"{key}.high"))})
    if (h := held("sma150.cross.retest")) is not None:     # a breakout above the 150-day retested
        out.append({"kind": "ma150", "text": str(value("sma150.cross.retest")), "volume": h[1],
                    "since": days[last - h[0]], "strict": strict(*h, cfg.min_bounce_volume),
                    "level": "ma", "n": 150, "watch": value("sma150")})
    for n in (150, 20):                                    # a test of an average that held
        k = f"sma{n}.support"
        ago, vol = value(f"{k}.sessions_ago"), value(f"{k}.last_volume_ratio")
        strong = str(value(f"{k}.strength") or "").startswith("תמיכה חזקה")
        floor = cfg.fill_bounce_volume if n == 150 else cfg.ma20_bounce_volume
        twenty = n == 150 or (value(f"sma{n}.direction") == "עולה" and (strong or not cfg.ma20_needs_strong))
        if (value(f"{k}.last_result") == "החזיק" and isinstance(ago, int) and ago <= cfg.fill_sessions
                and _finite(vol) and (float(vol) > floor if n == 150 else float(vol) >= floor) and twenty):
            out.append({"kind": f"ma{n}", "text": str(value(f"{k}.state")) + (" (תמיכה חזקה)" if strong else ""),
                        "volume": float(vol), "since": days[last - ago],
                        "strict": strict(ago, float(vol), cfg.min_bounce_volume if n == 150 else cfg.ma20_bounce_volume),
                        "level": "ma", "n": n, "watch": value(f"sma{n}")})
    for key in patterns:                                   # a fresh breakout on high volume
        since, vol = value(f"{key}.sessions_since_breakout"), value(f"{key}.breakout_volume_ratio")
        if (isinstance(since, int) and since <= cfg.fill_sessions and _finite(vol) and float(vol) >= 1.0
                and str(value(f"{key}.state")) == "המחיר מעל קו הפריצה"):
            volume = value(f"{key}.breakout_volume")
            out.append({"kind": "breakout", "pattern": drawings[key]["pattern"],
                        "text": (f"פריצה מתבנית {value(f'{key}.name')} ב-{_dm(days[last - since])}"
                                 + (f" בנפח {volume}" if volume else "")),
                        "volume": float(vol), "since": days[last - since], "target": value(f"{key}.target"),
                        "strict": strict(since, float(vol), cfg.min_breakout_volume), **line_of(key)})
    if weak_market:
        out = [s for s in out if s["kind"] in WEAK_MARKET_KINDS]
    for s in out:
        s["atr"] = atr
    out.sort(key=rank)
    return out


def rank(s: dict[str, Any]) -> tuple:
    """Best first: the list's own thresholds, then the kind (KINDS), the newest, the busiest."""
    return (not s.get("strict", True), KINDS.index(s["kind"]), -date.fromisoformat(s["since"]).toordinal(),
            -(s.get("volume") or 0.0))


def _one(job: tuple[str, str, Any]) -> tuple[str, dict[str, Any] | None, str | None]:
    """One stock in a worker process: (symbol, its best setup or None, an error class name)."""
    from .analyst.facts import analyse
    from .store import Store

    root, symbol, cfg, weak = job
    try:
        bars = Store(Path(root)).read_bars(symbol)
        if bars is None or len(bars) < 160:
            return symbol, None, None
        found = setups_of(bars, analyse(bars, symbol), cfg, weak_market=weak)
        return symbol, (found[0] if found else None), None
    except Exception as exc:                               # one stock never stops the rest
        return symbol, None, type(exc).__name__


def find_setups(root: Path, symbols: list[str], cfg, workers: int | None = None, *,
                weak_market: bool = False) -> tuple[dict[str, dict], dict[str, int]]:
    """{symbol: its best setup} over `symbols` (the analyst on each, `workers` processes), and
    counts for the public log (errors by class name)."""
    jobs = [(str(root), s, cfg, weak_market) for s in symbols]
    workers = max(1, min(int(workers or cfg.workers), os.cpu_count() or 1))
    if workers == 1:
        results = map(_one, jobs)
    else:
        pool = ProcessPoolExecutor(max_workers=workers)
        results = pool.map(_one, jobs, chunksize=8)
    found, errors = {}, {}
    try:
        for symbol, setup, error in results:
            if error:
                errors[error] = errors.get(error, 0) + 1
            elif setup is not None:
                found[symbol] = setup
    finally:
        if workers > 1:
            pool.shutdown()
    return found, {"analysed": len(jobs), "setups": len(found), **{f"error {k}": v for k, v in errors.items()}}


# ------------------------------------------------------------------ the review
def _close(view: ScanView, symbol: str) -> float | None:
    """The session's close, only when the stock's last bar is the scan's session."""
    s = view.stocks
    rows = s.loc[s["symbol"] == symbol]
    if not len(rows):
        return None
    row = rows.iloc[0]
    if str(row.get("last_date", ""))[:10] != view.day.isoformat() or not _finite(row.get("close")):
        return None
    return float(row["close"])


def _after(bars: pd.DataFrame, day: str) -> pd.DataFrame:
    """The bars of the sessions after `day`, up to the newest."""
    if bars is None or bars.empty or not day:
        return pd.DataFrame(columns=["high"])
    return bars.loc[bars["timestamp"].map(day_of) > date.fromisoformat(day[:10])]


def level_now(entry: dict[str, Any], bars: pd.DataFrame) -> float:
    """The level an entry stands on, tonight: its average, or its line moved by its slope
    (NaN for an entry without a level: a pick or a money-flow leader)."""
    if entry.get("level") == "ma":
        return float(sma(bars["close"], int(entry["n"])).iloc[-1])
    if entry.get("level") != "line":
        return math.nan
    return float(entry["line"]) + float(entry.get("slope") or 0.0) * len(_after(bars, entry["line_day"]))


def line_setups(day: str, verge: list[dict], allowed: set[str] | None, bars_of: Callable) -> dict[str, dict[str, Any]]:
    """The stocks right under a breakout line (alerts.on_the_verge, nearest first), as the list's
    setups; one a stock. Only the `allowed` (the money-flow filter; None: all)."""
    out: dict[str, dict[str, Any]] = {}
    for v in verge:
        if v["symbol"] in out or (allowed is not None and v["symbol"] not in allowed):
            continue
        bars = bars_of(v["symbol"])
        if bars is None or bars.empty:
            continue
        out[v["symbol"]] = {"kind": "line", "pattern": v["pattern"], "text": f"ממש מתחת לקו הפריצה של {v['name']}",
                            "since": day, "strict": True, "volume": 0.0, "level": "line", "line": float(v["line"]),
                            "slope": 0.0, "line_day": day, "watch": float(v["line"]), "broke": False,
                            "target": float(v["target"]) if _finite(v.get("target")) else None,
                            "atr": float(atr_series(bars, 14).iloc[-1])}
    return out


def merge_found(own: dict[str, dict], sent: dict[str, dict], lines: dict[str, dict], others: dict[str, dict]) -> dict[str, dict]:
    """One setup a stock, of tonight's: the analyst's strict ones on a line, then what was sent on a
    line (an alert, a pick), the ones waiting at their line, the analyst's bounces, what else was
    sent, the opportunities, and last what only fills a short list."""
    by_line = lambda e: e.get("level") == "line"  # noqa: E731
    strict = {s: e for s, e in own.items() if e.get("strict", True)}
    out: dict[str, dict] = {}
    for part in ({s: e for s, e in strict.items() if by_line(e)}, {s: e for s, e in sent.items() if by_line(e)}, lines, strict,
                 {s: e for s, e in sent.items() if e["kind"] != "flow"}, others, sent, own):
        for symbol, e in part.items():
            out.setdefault(symbol, e)
    return out


def near_line(setup: dict[str, Any], close: Any, max_above_pct: float) -> bool:
    """Whether a setup standing on a breakout line may go in: the close not far over the line."""
    line = setup.get("line")
    return not (setup.get("level") == "line" and _finite(close) and _finite(line)
                and float(close) > float(line) * (1 + max_above_pct / 100))


def sent_setups(day: str, *, picks: list[dict], live: dict[str, dict], leaders: list[str],
                allowed: set[str] | None, opps: dict[str, dict] | None = None) -> dict[str, dict[str, Any]]:
    """The stocks the bot recommended in Telegram on `day`, as the list's setups (owner,
    2026-10-31): the live breakout alerts (standing on their line: a close back through it
    takes them out), the evening research's picks, the evening's opportunities (standing on
    their average; tascreen/opportunities.py) and the weekly money-flow map's leaders (no
    level: they leave when the uptrend breaks or after `keep_sessions`). Only the stocks that
    pass the money-flow filter (`allowed`; None: all). The pattern is kept as
    `source_pattern`: the list's own rule against wedges is for its setups, not for these."""
    out: dict[str, dict[str, Any]] = {}

    def put(symbol: str, kind: str, **more: Any) -> None:
        if (allowed is None or symbol in allowed) and symbol not in out:
            out[symbol] = {"kind": kind, "text": SENT_TEXT[kind], "since": day, "strict": True, "volume": 0.0,
                           "level": "none", **more}

    for key, alert in sorted(live.items()):
        symbol, _, pattern = key.partition("|")
        line = alert.get("line") if isinstance(alert, dict) else None
        if _finite(line):
            put(symbol, "alert", source_pattern=pattern or None, level="line", line=float(line), slope=0.0,
                line_day=day, watch=float(line))
        else:
            put(symbol, "alert", source_pattern=pattern or None)
    for p in picks:
        if p.get("day") == day and p.get("symbol"):
            line = {"level": "line", "line": float(p["line"]), "slope": 0.0, "line_day": day, "watch": float(p["line"]),
                    "broke": p.get("kind") == "breakout"} if _finite(p.get("line")) else {}
            put(p["symbol"], "pick", source_pattern=p.get("pattern"), **line)
    for symbol, o in sorted((opps or {}).items()):
        put(symbol, "opp", text=f"נשלחה כהזדמנות: חזרה לממוצע {o['n']} העולה", level="ma", n=int(o["n"]),
            watch=float(o["average"]), atr=float(o["atr"]))
    for symbol in leaders:
        put(symbol, "flow")
    return out


def opp_setups(day: str, found: list[dict]) -> dict[str, dict[str, Any]]:
    """The night's opportunities (opportunities.find) as the list's setups, in words that do
    not say they were sent: most of them were not."""
    setups = sent_setups(day, picks=[], live={}, leaders=[], allowed=None, opps={o["symbol"]: o for o in found})
    return {s: {**e, "text": f"הזדמנות: חזרה לממוצע {e['n']} העולה"} for s, e in setups.items()}


def _removed(entry: dict[str, Any], reason: str) -> dict[str, Any]:
    """`from_lists` goes along: the public deck never shows a stock of the owner's own lists."""
    return {"symbol": entry["symbol"], "kind": entry.get("kind"), "what": "removed", "reason": reason,
            "from_lists": bool(entry.get("from_lists"))}


def review(entries: list[dict], view: ScanView, bars_of: Callable, *, break_atr: float,
           keep_sessions: int, extra: list[str] | tuple = (),
           qualify: Callable[[dict], bool] = lambda e: True,
           trending: set[str] | None = None, passing: set[str] | None = None,
           stretched: set[str] | frozenset = frozenset(),
           exchanges: tuple[str, ...] = (), leave_above_pct: float | None = None,
           wait_below_pct: float = 5.0) -> tuple[list[dict], list[dict]]:
    """(entries kept, events): each event is {"symbol", "kind", "what": "removed", "reason"}.
    `extra`: the owner's stocks followed beside the scan's. `trending`: the stocks still in
    the money-flow map's uptrend (tascreen/flow.py; None: not checked). `passing`: the stocks
    passing the whole filter (None: not checked). `stretched`: the ones too far over their
    50-day average; an entry from tonight stays the night (the owner's "what you send goes on
    the list"). `leave_above_pct`: an entry on a breakout line leaves this far over it. One still
    waiting under its line (`broke` false) leaves `wait_below_pct` under it. An entry without the session's close is kept as it is (a gap in the data)."""
    kept, events = [], []
    followed = set(view.stocks["symbol"]) | set(extra)
    for e in entries:
        def drop(reason: str) -> None:
            events.append(_removed(e, reason))

        if exchanges and e["symbol"].split(":")[0] not in exchanges:   # owner, 2026-11-24: Nasdaq only
            drop("exchange")
            continue
        if e["symbol"] not in followed:                    # left the universe (e.g. the volume floor)
            drop("unfollowed")
            continue
        if not qualify(e):                                  # the rules tightened since it went in
            drop("redefined")
            continue
        if trending is not None and e["symbol"] not in trending:   # owner, 2026-10-28: uptrends only
            drop("trend")
            continue
        if passing is not None and e["symbol"] not in passing:     # owner, 2026-11-04: the whole filter
            drop("flow")
            continue
        if e["symbol"] in stretched and e.get("since") != view.day.isoformat():
            drop("stretched")
            continue
        close, bars = _close(view, e["symbol"]), bars_of(e["symbol"])
        if close is None and bars is not None and len(bars) and day_of(bars["timestamp"].iloc[-1]) == view.day:
            close = float(bars["close"].iloc[-1])  # a stock of the owner's lists: not in the scan
        if close is None or bars is None or bars.empty:
            kept.append(e)
            continue
        atr = float(atr_series(bars, 14).iloc[-1])
        level = level_now(e, bars)
        after = _after(bars, e["since"])
        if e.get("level") == "line" and _finite(level):
            if leave_above_pct is not None and close > level * (1 + leave_above_pct / 100):
                drop("ran")
                continue
            if e.get("broke") is False:
                if close < level * (1 - wait_below_pct / 100):
                    drop("away")
                    continue
                e = {**e, "broke": close > level}
        if _finite(atr) and _finite(level) and e.get("broke") is not False and close < level - break_atr * atr:
            drop("fell_ma" if e.get("level") == "ma" else "fell_back")
        elif _finite(e.get("target")) and len(after) and float(after["high"].max()) >= float(e["target"]):
            drop("target")
        elif len(after) > keep_sessions:
            drop("stale")
        else:                                  # the level the open is checked against tomorrow
            watch = level + (float(e.get("slope") or 0.0) if e.get("level") == "line" else 0.0)
            kept.append({**e, "watch": watch, "atr": atr})
    return kept, events


def cap(entries: list[dict], max_size: int) -> tuple[list[dict], list[dict]]:
    """The newest `max_size` entries; the oldest leave first (then the weakest volume)."""
    if len(entries) <= max_size:
        return entries, []
    ordered = sorted(entries, key=lambda e: (e["since"], e.get("volume") or 0.0, e["symbol"]))
    out = ordered[: len(entries) - max_size]
    gone = {e["symbol"] for e in out}
    return ([e for e in entries if e["symbol"] not in gone],
            [_removed(e, "room") for e in out])


def refresh(state: dict[str, Any], found: dict[str, dict], view: ScanView, bars_of: Callable, cfg, *,
            break_atr: float, extra: list[str] | tuple = (), trending: set[str] | None = None,
            passing: set[str] | None = None, stretched: set[str] | frozenset = frozenset(),
            exchanges: tuple[str, ...] = ()) -> dict[str, Any]:
    """The new state after the session: review, tonight's setups in (or renewing an entry),
    then the cap. `events` lists what changed (added / renewed / removed). A list from before
    the owner's setups (version 1) is replaced: its entries leave unless they show one now."""
    events: list[dict] = []
    entries = list(state.get("entries") or [])
    legacy = state.get("version") in (None, 1)       # the research team's picks: replaced
    adopt = legacy or bool(state.get("adopt"))
    if legacy:
        events += [_removed(e, "redefined") for e in entries if e["symbol"] not in found]
        entries = []
    kept, gone = review(entries, view, bars_of, break_atr=break_atr, keep_sessions=cfg.keep_sessions,
                        extra=extra, qualify=lambda e: qualifies(e, cfg), trending=trending,
                        passing=passing, stretched=stretched, exchanges=exchanges,
                        leave_above_pct=cfg.leave_above_pct)
    mine, before = set(extra), {e["symbol"]: e for e in entries}
    events += gone
    by = {e["symbol"]: e for e in kept}
    ranked = sorted(found.items(), key=lambda item: (rank(item[1]), item[0]))
    for symbol, setup in ranked:
        old = by.get(symbol)
        if not setup.get("strict", True) and old is None:
            continue                               # a filling candidate: only if the list is short
        if old is None and symbol in before:
            # last night's setup is over and tonight's is on: it never left (2026-12-22: four
            # stocks stood under both "in" and "out" of one message, and twice in the coach's record)
            old, events = before[symbol], [e for e in events if e["symbol"] != symbol]
        if old is not None and setup["kind"] == "line" and old.get("kind") == "line" and old.get("pattern") == setup.get("pattern"):
            setup = {**setup, "since": old["since"]}    # still waiting at the same line: nothing new to tell
        entry = {"symbol": symbol, **setup, "added": (old or {}).get("added", view.day.isoformat()),
                 "from_lists": symbol in mine}
        if old is None:
            events.append({"symbol": symbol, "kind": setup["kind"], "what": "added", "text": setup["text"],
                           "from_lists": symbol in mine})
        elif (old.get("kind"), old.get("since")) != (setup["kind"], setup["since"]):
            events.append({"symbol": symbol, "kind": setup["kind"], "what": "renewed", "text": setup["text"],
                           "from_lists": symbol in mine})
        by[symbol] = entry
    for symbol, setup in ranked:                   # at least min_size (owner, 2026-10-06)
        if len(by) >= cfg.min_size:
            break
        if symbol not in by:
            by[symbol] = {"symbol": symbol, **setup, "added": view.day.isoformat(), "filled": True,
                          "from_lists": symbol in mine}
            events.append({"symbol": symbol, "kind": setup["kind"], "what": "filled", "text": setup["text"],
                           "from_lists": symbol in mine})
    entries, room = cap(list(by.values()), cfg.max_size)
    events += room
    added = {e["symbol"] for e in entries}
    pool = [{"symbol": s, **c, "from_lists": s in mine} for s, c in ranked if s not in added][: cfg.pool_size]
    managed = sorted(set(state.get("managed") or []) | added)
    return {"version": VERSION, "id": cfg.id, "day": view.day.isoformat(), "entries": entries,
            "pool": pool, "managed": managed, "events": events, "synced": False, "adopt": adopt}


def open_review(state: dict[str, Any], prices: dict[str, float], cfg, *, break_atr: float,
                day: str) -> dict[str, Any]:
    """At the open: an entry already through last night's level by more than `break_atr`
    ATRs leaves; then the pool's best still above their level fill the list to min_size.
    Prices missing for a stock leave it as it is."""
    events: list[dict] = []
    entries: list[dict] = []
    for e in state.get("entries") or []:
        price, watch, atr = prices.get(e["symbol"]), e.get("watch"), e.get("atr")
        if e.get("broke") is not False and _finite(price) and _finite(watch) and _finite(atr) and float(price) < float(watch) - break_atr * float(atr):
            events.append(_removed(e, "opened_below"))
        else:
            entries.append(e)
    have = {e["symbol"] for e in entries}
    pool = []
    for c in state.get("pool") or []:
        price = prices.get(c["symbol"])
        if (len(entries) < cfg.min_size and c["symbol"] not in have and _finite(price)
                and _finite(c.get("watch")) and float(price) >= float(c["watch"])
                and near_line({**c, "line": c["watch"]}, price, cfg.leave_above_pct)):
            entries.append({**c, "added": day, "filled": True})
            have.add(c["symbol"])
            events.append({"symbol": c["symbol"], "kind": c["kind"], "what": "filled", "text": c["text"],
                           "from_lists": bool(c.get("from_lists"))})
        elif c["symbol"] not in have:
            pool.append(c)
    return {**state, "entries": entries, "pool": pool, "events": events, "open_day": day, "synced": False,
            "managed": sorted(set(state.get("managed") or []) | have)}


# ------------------------------------------------------------------ TradingView
def symbols_of(payload: dict) -> list[str]:
    wl = pick(payload, ["watchlist"], context=GET)
    raw = pick(wl, ["symbols"], context=GET) or []
    return [s for s in raw if isinstance(s, str) and ":" in s and not s.startswith("###")]


async def sync(session, list_id: str, wanted: list[str], managed: list[str], delays, *,
               adopt: bool = False) -> dict[str, int]:
    """Make the TradingView list hold `wanted`: add what is missing, remove what this bot
    added and no longer wants. A symbol the owner added by hand stays (`others` counts them).
    With `adopt` (the first sync of a new list version), everything already on the list counts
    as the bot's: on 2026-10-06 the list was rebuilt from the owner's computer before the
    cloud's first run."""
    current = symbols_of(await fetch_in_session(session, GET, {"watchlist_id": list_id}, delays=delays))
    if adopt:
        managed = sorted(set(managed) | set(current))
    add = [s for s in wanted if s not in current]
    remove = [s for s in current if s in set(managed) and s not in set(wanted)]
    if add:
        await fetch_in_session(session, ADD, {"watchlist_id": list_id, "symbols": add}, delays=delays)
    if remove:
        await fetch_in_session(session, REMOVE, {"watchlist_id": list_id, "symbols": remove}, delays=delays)
    return {"added": len(add), "removed": len(remove), "others": len(set(current) - set(wanted) - set(remove))}


# ------------------------------------------------------------------ the message
def _ticker(symbol: str) -> str:
    return html.escape(symbol.split(":", 1)[-1])


def message(state: dict[str, Any], *, at_open: bool = False) -> str | None:
    """The private chat's note on what changed; None when nothing did."""
    events = state.get("events") or []
    if not events:
        return None
    from .alerts import list_place

    lines = [f"📋 <b>רשימת הסטאפים {list_place()} עודכנה" + (" בפתיחת המסחר" if at_open else "") + "</b>"]
    for what, head in (("added", "נכנסו:"), ("renewed", "התחדשו:"),
                       ("filled", "נכנסו כדי שיהיו לפחות 10 (מחזור לא חלש, או קפיצה מהימים האחרונים):")):
        part = [e for e in events if e["what"] == what]
        if part:
            lines += ["", f"<b>{head}</b>"]
            lines += [f"• {_ticker(e['symbol'])} ({KIND_HE.get(e['kind'], '')}"
                      f"{' · מהרשימות שלך' if e.get('from_lists') else ''}): {html.escape(e['text'])}" for e in part]
    removed = [e for e in events if e["what"] == "removed"]
    if removed:
        lines += ["", "<b>יצאו:</b>"]
        lines += [f"• {_ticker(e['symbol'])}: {REASONS.get(e['reason'], e['reason'])}" for e in removed]
    entries = state.get("entries") or []
    counts = {k: sum(e.get("kind") == k for e in entries) for k in KINDS}
    parts = [f"{counts[k]} {KIND_HE[k]}" for k in KINDS if counts[k]]
    lines += ["", f"ברשימה עכשיו: {len(entries)} מניות" + (f" ({', '.join(parts)})." if parts else ".")]
    return "\n".join(lines)

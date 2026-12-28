"""What became of the stocks the group was sent (owner, 2026-12-22, after the review of
September to December: half of the opportunities closed under their exit, most within a week,
and nobody said so; and nothing compared what was sent with the market).

- Every evening (`ended`, `notice`): the ones that closed under their exit or reached their
  target, in one message, each once.
- After the week's last session (`results`, `weekly_message`): what everything sent in the last
  WINDOW sessions made, against the S&P 500 over the same days, the losers included.

What is followed, from the nightly records (data/alerts/<day>.json, data/research/picks.json):
the evening's picks, the opportunities and the session's alerts. Never the owner's own lists.

- The exit is the level the message named: an opportunity's `stop`, a pattern's invalidation
  level. It is reached by a close under it. The target is the pattern's (the measure rule), and
  a high at it is enough. Both in one session count as the exit, as in the ledger (outcomes.py).
- A pick's levels are the ones saved with it, else (before 2026-12-22) the ledger's; an alert's
  are the ledger's, when the breakout was confirmed at the close.
- A result runs from the open after the message (an alert: from its price) to the close of the
  session of the exit or the target, else to the last close, WINDOW sessions at most. The
  market's runs over the same days. No costs, no taxes.
- The research team picks the same stock evening after evening (one was picked six times and rose
  40%: counted six times it turned the month's picks from about zero to +3%). So a stock counts
  once a kind, from its first sending; and its newest sending's levels are the ones it is held to.
"""
from __future__ import annotations

import html
import json
import logging
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from . import alerts
from .hebrew import count_he
from .market_hours import is_trading_day
from .store import Store, _write_json

log = logging.getLogger(__name__)

WINDOW = 20                    # sessions a stock is followed after it was sent
SHOWN, OPEN_SHOWN = 20, 40     # lines of one kind in a message, tickers in the open list
KIND_HE = {"pick": "מובחרת", "opp": "הזדמנות", "live": "התראה מהמסחר"}
KINDS_HE = {"pick": "המובחרות של הערב", "opp": "ההזדמנויות", "live": "ההתראות מהמסחר"}


def _finite(x: Any) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ the record
def path(root: Path) -> Path:
    return Path(root) / "followup.json"


def read(root: Path) -> dict[str, Any]:
    try:
        return json.loads(path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write(root: Path, state: dict[str, Any]) -> None:
    _write_json(path(root), state)


# ------------------------------------------------------------------ what was sent
def sessions_until(day: date, count: int) -> list[date]:
    """The last `count` trading days up to `day`, the oldest first."""
    out, at = [], day
    while len(out) < count:
        if is_trading_day(at):
            out.append(at)
        at -= timedelta(days=1)
    return out[::-1]


def sent(store: Store, days: list[date]) -> list[dict[str, Any]]:
    """What the group was sent on `days`: {"id", "kind", "day", "symbol", "pattern"}, a session
    alert's "price", "exit" and "target" when known, and what tells whether the stock split since
    ("scale", "close", or "average" with its "n")."""
    from . import research

    wanted = {d.isoformat() for d in days}
    known: dict[tuple, dict] = {}
    ledger = store.read_ledger()
    if ledger is not None and not ledger.empty:
        since = (min(days) - timedelta(days=30)).isoformat()       # a pick's breakout is up to a week older
        rows = ledger.loc[(ledger["direction"] == "bullish") & (ledger["breakout_day"].astype(str).str[:10] >= since)]
        for r in rows.to_dict("records"):
            levels = {"exit": r.get("invalidation"), "target": r.get("target"), "scale": r.get("scale")}
            known[(r["symbol"], r["pattern"], "start", str(r.get("start_day"))[:10])] = levels
            known[(r["symbol"], r["pattern"], "day", str(r["breakout_day"])[:10])] = levels
    out = []

    def put(kind: str, day: str, symbol: str, pattern: str | None = None, **more: Any) -> None:
        out.append({"id": "|".join((kind, day, symbol, pattern or "")), "kind": kind, "day": day,
                    "symbol": symbol, "pattern": pattern, **{k: v for k, v in more.items() if _finite(v)}})

    for p in research.read_picks(store):
        if p.get("day") in wanted and p.get("symbol"):
            levels = p if _finite(p.get("exit")) else known.get((p["symbol"], p.get("pattern"), "start", p.get("start"))) or {}
            put("pick", p["day"], p["symbol"], p.get("pattern"),
                **{k: levels.get(k) for k in ("exit", "target", "close", "scale")})
    for d in days:
        record = alerts.read_sent(store, d)
        for symbol, o in (record.get("opportunities") or {}).items():
            put("opp", d.isoformat(), symbol, exit=o.get("stop"), close=o.get("close"),
                average=o.get("average"), n=o.get("n"))
        for key, info in (record.get("live") or {}).items():
            symbol, _, pattern = key.partition("|")
            if _finite((info or {}).get("price")):
                put("live", d.isoformat(), symbol, pattern, price=info["price"],
                    **known.get((symbol, pattern, "day", d.isoformat()), {}))
    return out


def _scale(item: dict[str, Any], bars: pd.DataFrame, at: int) -> float | None:
    """Today's price units over those of the day it was sent (a split rescales the stored bars);
    None when an alert's price does not fit its own session."""
    k = 1.0
    if "scale" in item:
        k = float(item["scale"])
    elif item.get("close"):
        k = float(bars["close"].iloc[at]) / float(item["close"])
    elif item.get("average") and at + 1 >= int(item.get("n") or 0) > 0:
        k = float(bars["close"].iloc[at + 1 - int(item["n"]):at + 1].mean()) / float(item["average"])
    if abs(k - 1) < 0.005:
        k = 1.0
    if "price" in item and not (float(bars["low"].iloc[at]) * 0.98 <= float(item["price"]) * k
                                <= float(bars["high"].iloc[at]) * 1.02):
        return None
    return k


def follow(item: dict[str, Any], bars: pd.DataFrame | None, upto: date) -> dict[str, Any] | None:
    """The item with what became of it by `upto`'s close: `entry`, `last` (the close its result
    ends on), `pct`, `event` ("exit", "target" or None), `first` and `end` (days), `exit` and
    `target` in today's prices. None: no session since, or the bars do not hold its day."""
    if bars is None or bars.empty:
        return None
    days = list(bars["timestamp"].dt.date)
    day = date.fromisoformat(item["day"])
    if day not in days:
        return None
    at = days.index(day)
    after = [i for i in range(at + 1, len(days)) if days[i] <= upto][:WINDOW]
    k = _scale(item, bars, at)
    if not after or k is None:
        return None
    out = {**item, **{name: float(item[name]) * k for name in ("exit", "target") if name in item}}
    entry = float(item["price"]) * k if "price" in item else float(bars["open"].iloc[after[0]])
    if not (_finite(entry) and entry > 0):
        return None
    event, end = None, after[-1]
    for i in after:
        if "exit" in out and float(bars["close"].iloc[i]) < out["exit"]:
            event, end = "exit", i
        elif "target" in out and float(bars["high"].iloc[i]) >= out["target"]:
            event, end = "target", i
        if event:
            break
    last = float(bars["close"].iloc[end])
    return {**out, "entry": entry, "last": last, "pct": (last / entry - 1) * 100, "event": event,
            "first": days[after[0]], "end": days[end], "sessions": after.index(end) + 1}


def followed(store: Store, target: date) -> list[dict[str, Any]]:
    """Everything sent in the last WINDOW sessions before `target`, with what became of it."""
    out = []
    for item in sent(store, sessions_until(target, WINDOW + 1)[:-1]):
        got = follow(item, store.read_bars(item["symbol"]), target)
        if got is not None:
            out.append(got)
    return out


def newest(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each stock's newest sending (the evening's after the session's)."""
    return list({x["symbol"]: x for x in sorted(items, key=lambda x: (x["day"], x["kind"] != "live"))}.values())


def firsts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each stock's first sending of a kind."""
    return list({(x["kind"], x["symbol"]): x for x in sorted(items, key=lambda x: x["day"], reverse=True)}.values())


# ------------------------------------------------------------------ the evening's notice
def ended(items: list[dict[str, Any]], state: dict[str, Any], target: date) -> list[dict[str, Any]]:
    """The stocks whose newest sending reached its exit or its target and was not told yet. On
    the first night only the night's own: what ended while nobody was following is not news."""
    told = state.get("told")
    return [x for x in newest(items) if x["event"] and x["id"] not in (told or {})
            and (told is not None or x["end"] == target)]


def mark(items: list[dict[str, Any]], state: dict[str, Any], target: date) -> dict[str, Any]:
    """The record after the notice: every one that has ended is told; the old ones are dropped."""
    told = {**(state.get("told") or {}), **{x["id"]: x["end"].isoformat() for x in items if x["event"]}}
    oldest = (target - timedelta(days=90)).isoformat()
    return {**state, "told": {k: v for k, v in told.items() if v >= oldest}}


def _dm(day: str | date) -> str:
    d = date.fromisoformat(day) if isinstance(day, str) else day
    return f"{d:%d/%m}"


def notice(target: date, items: list[dict[str, Any]], names: dict[str, str]) -> str:
    """The evening's message (HTML). `names`: the patterns' Hebrew names."""
    lines = [f"📌 <b>מה קרה למניות ששלחנו · {_dm(target)}</b>"]
    for event, head in (("target", "🟢 <b>הגיעו ליעד</b>"), ("exit", "🔴 <b>נסגרו מתחת לנקודת היציאה</b>")):
        part = sorted((x for x in items if x["event"] == event), key=lambda x: -x["pct"])
        if not part:
            continue
        lines += ["", head]
        for x in part[:SHOWN]:
            pattern = names.get(x.get("pattern") or "")
            level = (f"היעד {alerts._price(x['target'])}, סגירה {alerts._price(x['last'])}" if event == "target"
                     else f"סגירה {alerts._price(x['last'])}, היציאה הייתה {alerts._price(x['exit'])}")
            lines.append(f"• {alerts._link(x['symbol'])} · {KIND_HE[x['kind']]} מ-{_dm(x['day'])}"
                         f"{f' ({html.escape(pattern)})' if pattern else ''}: {level} · {x['pct']:+.1f}%")
        if len(part) > SHOWN:
            lines.append(f"ועוד {len(part) - SHOWN}.")
    lines += ["", "<i>האחוז: מהפתיחה שאחרי ההודעה (בהתראה מהמסחר: ממחיר ההתראה) עד הסגירה הזאת. לא ייעוץ השקעות.</i>"]
    return "\n".join(lines)


# ------------------------------------------------------------------ the week's summary
def _market(x: dict[str, Any], index: dict[date, tuple[float, float]]) -> float | None:
    """The index over the item's days: from the open of its first session (an alert, sent during a
    session: from that session's close)."""
    start = index.get(date.fromisoformat(x["day"]), (None, None))[1] if x["kind"] == "live" \
        else index.get(x["first"], (None, None))[0]
    end = index.get(x["end"], (None, None))[1]
    return (end / start - 1) * 100 if _finite(start) and _finite(end) and start > 0 else None


def results(items: list[dict[str, Any]], benchmark: pd.DataFrame | None) -> dict[str, dict[str, Any]]:
    """A row a kind, a stock once: how many, the average result and the index's over the same
    days, how many rose, reached the target, fell to the exit."""
    index = {} if benchmark is None else {
        t.date(): (float(o), float(c)) for t, o, c in zip(benchmark["timestamp"], benchmark["open"], benchmark["close"])}
    out = {}
    for kind in KIND_HE:
        part = [(x, m) for x in firsts(items) if x["kind"] == kind and (m := _market(x, index)) is not None]
        if part:
            out[kind] = {"n": len(part), "pct": sum(x["pct"] for x, _ in part) / len(part),
                         "market": sum(m for _, m in part) / len(part), "up": sum(x["pct"] > 0 for x, _ in part),
                         "target": sum(x["event"] == "target" for x, _ in part),
                         "exit": sum(x["event"] == "exit" for x, _ in part)}
    return out


def weekly_message(target: date, items: list[dict[str, Any]], table: dict[str, dict[str, Any]]) -> str:
    """The week's summary (HTML): each kind against the index, the best, the worst, what is open."""
    lines = [f"📊 <b>סיכום שבועי: מה עשו המניות ששלחנו · {_dm(target)}</b>",
             "כל מה שנשלח ב-4 השבועות האחרונים, מהפתיחה שאחרי ההודעה הראשונה ועד היציאה, היעד או הסגירה האחרונה."]
    for kind, r in table.items():
        ends = [count_he(r["target"], "אחת הגיעה ליעד", "הגיעו ליעד")] if r["target"] else []
        ends += [count_he(r["exit"], "אחת נסגרה מתחת ליציאה", "נסגרו מתחת ליציאה")] if r["exit"] else []
        lines += ["", f"<b>{KINDS_HE[kind]}</b> · {count_he(r['n'], 'מניה אחת', 'מניות')}",
                  f"בממוצע {r['pct']:+.1f}% · מדד S&amp;P 500 באותם ימים {r['market']:+.1f}%",
                  " · ".join([f"{r['up']} מתוך {r['n']} בעלייה" if r["n"] > 1 else "בעלייה" if r["up"] else "בירידה", *ends])]
    # by the first sending of any kind, so that a stock is not both among the best and the worst
    ranked = sorted({x["symbol"]: x for x in sorted(items, key=lambda x: x["day"], reverse=True)}.values(),
                    key=lambda x: -x["pct"])
    if len(ranked) >= 6:
        some = lambda part: ", ".join(f"{alerts._link(x['symbol'])} {x['pct']:+.1f}%" for x in part)  # noqa: E731
        lines += ["", f"הכי חזקות: {some(ranked[:3])}", f"הכי חלשות: {some(ranked[:-4:-1])}"]
    still = sorted((x for x in newest(items) if not x["event"] and "exit" in x and x["sessions"] < WINDOW),
                   key=lambda x: -x["pct"])
    if still:
        more = f" ועוד {len(still) - OPEN_SHOWN}" if len(still) > OPEN_SHOWN else ""
        lines += ["", f"<b>עדיין מעל נקודת היציאה ({len(still)}):</b> "
                      + ", ".join(html.escape(x["symbol"].split(":")[-1]) for x in still[:OPEN_SHOWN]) + more]
    lines += ["", "<i>בלי עמלות ומסים. תוצאות העבר לא מבטיחות כלום להמשך. לא ייעוץ השקעות.</i>"]
    return "\n".join(lines)


def run_notice(store: Store, target: date, bot: Any, names: dict[str, str],
               push: Callable[[Path, str], None] = lambda p, w: None) -> dict[str, Any]:
    """The evening's step, once a session, after the evening report. Counts only in the return
    (the public log)."""
    state = read(store.root)
    if state.get("day") == target.isoformat():
        return {"status": "already done"}
    if not alerts.read_sent(store, target).get("evening"):
        return {"status": "waiting for the evening report"}
    items = followed(store, target)
    again = {x["symbol"] for x in sent(store, [target])}       # sent again tonight: held to the new levels
    news = [x for x in ended(items, state, target) if x["symbol"] not in again]
    if news:
        bot.send(notice(target, news, names), html=True)
    write(store.root, {**mark(items, state, target), "day": target.isoformat()})
    push(path(store.root), "follow-up sent")               # never twice, even if the run dies
    # the steps in counts too, so that a night with nothing to tell can be believed (2026-12-28)
    return {"status": "sent" if news else "nothing ended", "followed": len(items),
            "with_exit": sum("exit" in x for x in items), "with_target": sum("target" in x for x in items),
            "ended": sum(bool(x["event"]) for x in newest(items)), "sent_again": len(ended(items, state, target)) - len(news),
            "exits": sum(x["event"] == "exit" for x in news), "targets": sum(x["event"] == "target" for x in news)}

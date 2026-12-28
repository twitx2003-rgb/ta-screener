"""Made-up data for the owner's app, to run it on a computer without a secret or a network:

    python tests/app_dev/seed.py DIR && node tests/app_dev/server.js DIR

The companies, the prices and the news are invented (public repository: no vendor data). The night's
files go through the real `appdata.build`-shaped functions where that is cheap, the messages through
the real `appfeed.item`. The scene is a Tuesday in the middle of the session: SCENE.
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent)]

import test_chart_svg as shapes  # noqa: E402
from tascreen import alerts, appdata, appfeed, setups_list  # noqa: E402
from tascreen.market_hours import next_sessions, session_bounds  # noqa: E402

SCENE = datetime(2026, 12, 29, 16, 40, tzinfo=timezone.utc)
NIGHT = date(2026, 12, 28)
NAMES = [("AURX", "Aurora Chips", "מוליכים למחצה"), ("BRKN", "Brackenfield Energy", "נפט וגז"), ("CLDR", "Calder Networks", "ציוד תקשורת"),
         ("DUNE", "Dunemark Software", "תוכנה"), ("EVLN", "Evelyn Therapeutics", "ביוטכנולוגיה"), ("FJRD", "Fjord Shipping", "הובלה ימית"),
         ("GLSS", "Glasswing Optics", "מוליכים למחצה"), ("HRTH", "Hearthstone Homes", "בנייה למגורים"), ("IRNW", "Ironwood Steel", "פלדה"),
         ("KSTL", "Kestrel Defense", "ביטחון ותעופה"), ("LUMN", "Lumenor Power", "חשמל"), ("MRDN", "Meridian Bancorp", "בנקים"),
         ("NVLT", "Novalight Systems", "מוליכים למחצה"), ("ORCA", "Orca Marine Robotics", "ביטחון ותעופה"), ("PLMR", "Palmyra Foods", "מזון"),
         ("QRTZ", "Quartzline Data", "תוכנה"), ("RDGE", "Ridgeway Rail", "רכבות"), ("SLTE", "Slate & Finch Retail", "קמעונאות"),
         ("TMBR", "Timberlake Paper", "אריזות"), ("VELA", "Vela Aerospace", "ביטחון ותעופה")]
R = "\u200f"


def sessions_back(last: date, count: int) -> list[date]:
    day, out = last - timedelta(days=int(count * 1.6)), []
    while (day := next_sessions(day, 1)[0]) <= last:
        out.append(day)
    return out[-count:]


def stocks() -> dict[str, dict]:
    days, out = sessions_back(NIGHT, 260), {}
    for i, (ticker, name, group) in enumerate(NAMES):
        rng = np.random.default_rng(100 + i)
        drift = 0.0018 if i % 5 else -0.0009
        c = (24 + 19.7 * i) * np.exp(np.cumsum(rng.normal(drift, 0.013, 260)))
        good = i % 5 != 0
        missing = [] if good and i % 3 else ["ud"] if good else ["template", "steady", "group"]
        line = round(float(c[-40:-3].max()), 2)
        patterns = [{"name": ["משולש עולה", "ספל עם ידית", "תחתית כפולה"][i % 3], "status": "breakout" if i % 2 else "forming", "direction": "bullish",
                     "line": line, "target": round(line * 1.12, 2), "day": days[-3].isoformat()}] if i % 4 else []
        out[ticker] = {"symbol": f"NASDAQ:{ticker}", "ticker": ticker, "name": name, "group": group, "cap": (7 + 61.3 * (i % 7)) * 1e9 * (4 if i == 12 else 1),
                       "day": NIGHT.isoformat(), "close": round(float(c[-1]), 2), "change": round(float(c[-1] / c[-2] - 1) * 100, 2),
                       "volume": round(0.6 + 0.23 * (i % 8), 2), "averages": {str(n): round(float(c[-n:].mean()), 2) for n in (20, 50, 150)},
                       "high": round(float(c.max() * 1.01), 2), "low": round(float(c.min() * 0.99), 2),
                       "days": [d.strftime("%y%m%d") for d in days[-126:]], "closes": [round(float(x), 2) for x in c[-126:]],
                       "earnings": (NIGHT + timedelta(days=20 + i)).isoformat(), "patterns": patterns, "rs": 97 - i if good else 41 + i, "missing": missing,
                       "passes": not missing}
    return out


def snapshot(every: dict[str, dict]) -> dict:
    entries = []
    for n, (t, kind) in enumerate([("NVLT", "line"), ("KSTL", "opp"), ("GLSS", "breakout"), ("DUNE", "ma20"), ("VELA", "flow"), ("CLDR", "retest"), ("RDGE", "ma150"), ("ORCA", "pick")]):
        s, spread = every[t], [0.035, 0.062, 0.018, 0.044, 0, 0.027, 0.05, 0.071][n]
        words = {"line": "ממש מתחת לקו הפריצה של משולש עולה", "alert": "נשלחה כהתראת פריצה בזמן המסחר", "opp": "נשלחה כהזדמנות: חזרה לממוצע עולה", "breakout": "פרצה משולש עולה, במחזור גבוה פי 1.8 מהרגיל",
                 "ma20": "נתמכה בממוצע 20 וחזרה לעלות", "flow": "מובילה בזרימת הכסף (מפת השבוע)", "retest": "חזרה לקו שנפרץ והחזיקה מעליו", "ma150": "נתמכה בממוצע 150",
                 "pick": "נבחרה בדוח הערב"}
        e = {"symbol": s["symbol"], "ticker": t, "name": s["name"], "kind": kind, "kind_he": setups_list.KIND_HE[kind], "text": words[kind],
             "since": (NIGHT - timedelta(days=[0, 0, 0, 3, 4, 5, 6, 7][n])).isoformat(), "mine": n == 6, "close": s["close"], "change": s["change"], "spark": s["closes"][-45:]}
        if spread:
            e.update(level=round(s["close"] * (1 - spread * 0.6), 2), exit=round(s["close"] * (1 - spread), 2), target=round(s["close"] * (1.05 + spread), 2))
        if n in (0, 2):                       # at the line: one under it, one just over
            e.update(level=round(s["close"] * (1.012 if n == 0 else 0.994), 2), from_line=-1.19 if n == 0 else 0.6, at_line=True)
        if n == 0:
            del e["exit"]                     # it waits: no exit yet
        entries.append(e)
    entries.sort(key=lambda e: not e.get("at_line"))
    group = lambda name, r: {"name": name, "r63": r, "flow": 0.01, "quadrant": "leading"}  # noqa: E731
    done = [("NVLT", "live", 0, None, 4.2), ("KSTL", "opp", 0, None, 1.1), ("GLSS", "pick", 3, "target", 11.6), ("DUNE", "opp", 4, None, 3.4), ("CLDR", "live", 5, None, -0.8),
            ("RDGE", "opp", 9, None, 2.7), ("BRKN", "live", 11, "exit", -4.9), ("PLMR", "pick", 13, "exit", -3.6)]
    he = {"pick": "מובחרת", "opp": "הזדמנות", "live": "התראה מהמסחר"}
    return {"day": NIGHT.isoformat(), "at": "2026-12-28T21:50:00+00:00",
            "sessions": [[t.astimezone(timezone.utc).isoformat() for t in session_bounds(d, "America/New_York")] for d in [NIGHT, *next_sessions(NIGHT, 12)]],
            "breadth": 58, "list": {"day": NIGHT.isoformat(), "entries": entries, "left": [{"ticker": "BRKN", "reason": "נסגרה מתחת לקו שנפרץ: הפריצה לא החזיקה"}, {"ticker": "TMBR", "reason": "הגיעה ליעד"}]},
            "flow": {"day": NIGHT.isoformat(), "market": {"r21": 1.4, "r63": 5.2, "r126": 9.8}, "leading": [group("מוליכים למחצה", 24.1), group("ביטחון ותעופה", 18.3), group("ציוד תקשורת", 15.9), group("רכבות", 12.2), group("חשמל", 9.4)],
                     "fading": [], "stocks": [{"ticker": t, "rs": every[t]["rs"]} for t in ("BRKN", "CLDR", "EVLN", "FJRD", "HRTH", "IRNW", "MRDN", "NVLT")], "passing": 11, "followed": 20},
            "results": {"items": [{"ticker": t, "kind": k, "kind_he": he[k], "day": (NIGHT - timedelta(days=d)).isoformat(), "event": e, "end": NIGHT.isoformat(), "pct": p} for t, k, d, e, p in done],
                        "table": [{"kind": "pick", "name": "המובחרות של הערב", "n": 14, "up": 8, "pct": 1.9, "market": 1.1}, {"kind": "opp", "name": "ההזדמנויות", "n": 23, "up": 13, "pct": 1.4, "market": 1.2},
                                  {"kind": "live", "name": "ההתראות מהמסחר", "n": 17, "up": 8, "pct": -0.3, "market": 0.9}]}}


def pictures() -> dict[str, bytes]:
    out = {}
    for name, (knots, pattern) in {"triangle": (shapes.ASC_TRIANGLE, "ascending_triangle"), "cup": (shapes.CUP, "cup_with_handle"), "double": (shapes.DOUBLE_BOTTOM, "double_bottom")}.items():
        bars, record = shapes._detect(knots, pattern)
        out[name] = alerts.default_png(alerts.pattern_chart(bars, record))
    return out


def logos(app: Path) -> dict[str, str]:
    """Made-up marks for most of the companies, through the real tile()."""
    from tascreen.market.logos import tile

    shapes_ = ['<circle cx="50" cy="50" r="40" fill="{c}"/>', '<path d="M10 90L50 10l40 80z" fill="{c}"/>',
               '<rect width="100" height="100" fill="{c}"/><path d="M20 50h60M50 20v60" stroke="#fff" stroke-width="14"/>',
               '<path d="M0 40h200v20H0z" fill="{c}"/><path d="M40 20h30v60H40z" fill="{c}"/>']
    colours, out = ["#D9480F", "#1864AB", "#2B8A3E", "#862E9C", "#0B7285", "#C92A2A", "#FFFFFF"], {}
    (app / "logos").mkdir(parents=True, exist_ok=True)
    for i, (ticker, _, _) in enumerate(NAMES):
        if i % 6 == 5:
            out[ticker] = ""
            continue
        body = shapes_[i % 4].replace("{c}", colours[i % 7])
        png = tile(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {200 if i % 4 == 3 else 100} 100">{body}</svg>'.encode())
        if png is None:
            continue
        out[ticker] = hashlib.sha256(png).hexdigest()[:16]
        (app / f"logos/{out[ticker]}.png").write_bytes(png)
    return out


def analyses(app: Path) -> dict[str, dict]:
    """The analyses of the stocks on the list, by the real program on made-up bars."""
    import tempfile
    from types import SimpleNamespace

    import pandas as pd
    import synth

    from tascreen.store import Store

    with tempfile.TemporaryDirectory() as folder:
        store, wanted = Store(Path(folder)), ["NVLT", "KSTL", "GLSS", "DUNE", "VELA", "CLDR", "RDGE"]
        for i, t in enumerate(wanted):
            knots = [(0, 60 + i), (70, 80 + i), (95, 74 + i), (150, 98 + i), (175, 90 + i), (205, 104 + i), (222, 97 + i), (259, 106 + i * 1.3)]
            bars = synth.from_knots(knots, noise=0.6, wiggle=0.8)
            store.write_bars("NASDAQ:" + t, bars.assign(symbol="NASDAQ:" + t))
        day = bars["timestamp"].iloc[-1].date()
        view = SimpleNamespace(day=day, stocks=pd.DataFrame({"symbol": ["NASDAQ:" + t for t in wanted], "description": [n for t in wanted for x, n, _ in NAMES if x == t]}))
        found, charts = appdata.analyses(store, view, list(view.stocks["symbol"]), alerts.default_png)
    for path, png in charts.items():
        (app / path).parent.mkdir(parents=True, exist_ok=True)
        (app / path).write_bytes(png)
    return found


def messages(every: dict[str, dict]) -> list[tuple[datetime, str, str, list[str], bool]]:
    def at(back: int, hour: int, minute: int) -> datetime:      # Israel time, `back` days before the scene
        day = SCENE.astimezone(appfeed.HOME) - timedelta(days=back)
        return day.replace(hour=hour, minute=minute, second=0)

    link = '<a href="https://example.com/post">↗</a>'
    p = lambda t: f"{every[t]['close']:.2f}"  # noqa: E731

    def crossing(t: str, when: str, above: float) -> str:         # alerts.crossing_caption
        line = every[t]["close"]
        return (f"<b>⚡ פריצה תוך כדי מסחר · {when} שעון ניו יורק</b>\n<a href=\"https://finance.yahoo.com/chart/{t}\">{t}</a> · {every[t]['name']} · קו {line:.2f} · "
                f"מחיר {line * (1 + above / 100):.2f} (+{above}% מעל) · יעד {line * 1.09:.2f} (כלל המדידה)\n<i>לא סופי עד הסגירה. המחירים באיחור של כ-15 דקות. לא ייעוץ השקעות.</i>")

    news = lambda mark, head, line, why: f"{R}{mark} <b>{head}</b>\n{R}{line} {link}\n{R}💡 {why}"  # noqa: E731
    return [
        (at(3, 23, 58), "evening", "<b>🏆 המובחרות של יום שישי</b>\nמצאנו שתי פריצות שעומדות בכל הכללים.\n\n🏆 <b>1.</b> CLDR · Calder Networks\nיצאה ממשולש עולה במחזור כפול מהרגיל.\nיציאה: סגירה מתחת לקו.", ["triangle"], False),
        (at(1, 13, 35), "market", f"🌅 <b>לפני הפתיחה</b> (07:30 שעון ניו יורק) · מחירי טרום מסחר, לא סופיים\n🧭 <b>למה:</b> החוזים עולים קלות לפני נתוני האבטלה.\n\n🟢 <b>עולות</b>\n• GLSS {R}+4.1%\n• NVLT +2.6%\n\n🔴 <b>יורדות</b>\n• PLMR \u22123.2%", [], False),
        (at(1, 18, 12), "live", crossing("CLDR", "11:12", 0.4), ["triangle"], False),
        (at(1, 23, 52), "evening", f"<b>🏆 המובחרות של יום שני</b>\nשלוש מניות פרצו, אחת עומדת בכל הכללים.\n\n🏆 <b>1.</b> ORCA · Orca Marine Robotics\nספל עם ידית, קו הפריצה {p('ORCA')}.\nבענף שהכסף זורם אליו, חזקה מ-94% מהשוק.\n\nיציאה: סגירה מתחת לקו הפריצה.", ["cup"], False),
        (at(1, 23, 54), "opp", f"🎯 <b>הזדמנויות · מניות חזקות שלא מתוחות · 28/12</b>\n\n• <b>KSTL</b> · ביטחון ותעופה · חוזק יחסי 88\nחזרה לממוצע 20 עולה, {p('KSTL')}. יציאה 4.1% מתחת.\n\n• <b>HRTH</b> · בנייה למגורים · חוזק יחסי 90\nחזרה לממוצע 50 עולה, {p('HRTH')}. יציאה 6.3% מתחת.", ["double", "cup"], False),
        (at(1, 23, 56), "followup", "📌 <b>מה קרה למניות ששלחנו · 28/12</b>\n🟢 <b>הגיעו ליעד</b>\n• GLSS: נשלחה ב-25/12, +11.6%\n\n🔴 <b>נסגרו מתחת לנקודת היציאה</b>\n• BRKN: נשלחה ב-17/12, \u22124.9%", [], False),
        (at(1, 23, 59), "lists", "📋 <b>רשימת הסטאפים עודכנה</b>\n\n<b>נכנסו:</b>\n• NVLT (התראת פריצה): נשלחה כהתראת פריצה בזמן המסחר\n• KSTL (הזדמנות בממוצע עולה)\n\n<b>יצאו:</b>\n• BRKN: נסגרה מתחת לקו שנפרץ", [], True),
        (at(1, 21, 5), "news", news("🟠", "חברת הרכבות Ridgeway העלתה תחזית", "החברה צופה עלייה של 9% בהכנסות השנה.", "זו העלאה שנייה ברבעון, אחרי שנתיים בלי אף אחת."), [], False),
        (at(0, 9, 20), "news", news("🔵", "בורסות אסיה ננעלו בעליות קלות", "המדד המוביל עלה 0.4%.", "שבוע המסחר מקוצר, והמחזורים נמוכים."), [], False),
        (at(0, 13, 32), "market", "🌅 <b>לפני הפתיחה</b> (07:30 שעון ניו יורק) · מחירי טרום מסחר, לא סופיים\n🧭 <b>למה:</b> מניות השבבים מובילות אחרי דוח חזק של Novalight.\n\n🟢 <b>עולות</b>\n• NVLT +6.8%\n• AURX +2.9%\n\n🔴 <b>יורדות</b>\n• BRKN \u22122.1%", [], False),
        (at(0, 15, 31), "news", news("🔴", "האינפלציה בארה״ב ירדה ל-2.1%", "מדד המחירים עלה בנובמבר פחות מהצפוי.", "זו הקריאה הנמוכה מזה שלוש שנים. השוק מתמחר עכשיו הורדת ריבית כבר בינואר."), ["https://cdn.bsky.app/a"], False),
        (at(0, 16, 5), "news", news("🟠", "Novalight הכפילה את ההזמנות לשבבי זיכרון", "ההנהלה מסרה שהקיבולת ל-2027 כבר נמכרה.", "המתחרה Aurora Chips מדווחת בעוד שבועיים, וזה הרמז הראשון על הביקוש.") + "\n\n" + news("🔵", "Fjord Shipping הזמינה ארבע אוניות", "ההשקעה תתפרס על שלוש שנים.", "האוניות ייכנסו לשירות ב-2029."), [], False),
        (at(0, 17, 6), "live", crossing("NVLT", "10:06", 1.3), ["cup"], False),
        (at(0, 18, 21), "live", crossing("QRTZ", "11:21", 0.6), ["triangle"], False),
    ]


ANALYSIS = "<b>📊 ניתוח טכני · {t}</b>\nהמגמה עולה, והמניה נחה מעל ממוצע 20.\n\n🟢 <b>תרחיש חיובי:</b> סגירה מעל השיא האחרון פותחת דרך לעלייה נוספת.\n🔴 <b>תרחיש שלילי:</b> סגירה מתחת לממוצע 50 שוברת את המבנה.\n\n<i>לא ייעוץ השקעות.</i>"
ANSWER = "<b>למה השוק עולה?</b>\nבעיקר בגלל נתון האינפלציה: הוא יצא נמוך מהצפוי, והשוק מתמחר הורדת ריבית מוקדמת. מניות השבבים מובילות אחרי הדוח של Novalight."


def main(out: Path) -> None:
    every, app = stocks(), out / "app"
    files: dict[str, object] = {"app/snapshot.json": snapshot(every), "app/symbols.json": [[t, x["name"]] for t, x in sorted(every.items())],
                                "app/quotes.json": {t: [x["close"], x["change"]] for t, x in every.items()},
                                "app/reports.json": {"NVLT": ["2026-12-30", "bmo"], "GLSS": ["2026-12-29", "amc"], "DUNE": ["2027-01-02", ""], "AURX": ["2027-01-11", "amc"]},
                                "lists/price_alerts.json": {"alerts": [{"id": "p1", "symbol": "NASDAQ:NVLT", "price": 9999.5, "side": "up", "made": "2026-12-28T10:00:00Z"}]},
                                "main/data/market/latest.json": {"moment": "session", "at": "2026-12-29T16:30:00+00:00", "indexes": {"SPY": 0.9, "QQQ": 1.4, "DIA": 0.3, "IWM": -0.2}},
                                "lists/lists.json": {"lists": [{"id": "11", "name": "Watchlist", "symbols": ["NASDAQ:NVLT", "NASDAQ:RDGE", "###Software", "NASDAQ:DUNE", "NYSE:MRDN", "NYSE:SLTE"]},
                                                              {"id": "12", "name": "Long term", "symbols": ["NASDAQ:GLSS"]}]}}
    for t, one in every.items():
        files.setdefault(f"app/stocks/{appdata.shard(t)}.json", {})[t] = one
    files["app/logos.json"] = logos(app)
    shots = pictures()
    files["app/analyses.json"] = analyses(app)
    days: dict[str, list] = {}
    for at, kind, text, names, private in sorted(messages(every), key=lambda m: m[0]):
        day, paths = f"{at:%Y-%m-%d}", []
        for n in names:
            if n.startswith("https://"):
                paths.append(n)
                continue
            path = f"img/{day}/{hashlib.sha256(shots[n]).hexdigest()[:16]}.png"
            (app / path).parent.mkdir(parents=True, exist_ok=True)
            (app / path).write_bytes(shots[n])
            paths.append(path)
        days.setdefault(day, []).append(appfeed.item(kind, text, paths, at, is_html=True, private=private, push=True))
    files.update({f"app/feed/{d}.json": x for d, x in days.items()})
    files["scene.json"] = {"now": SCENE.isoformat(), "analysis": ANALYSIS, "answer": ANSWER}
    for path, data in files.items():
        (out / path).parent.mkdir(parents=True, exist_ok=True)
        (out / path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

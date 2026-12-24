"""The daily market deck: what Claude is given, what the slides may rely on, the site's files,
the teaser, and the guard that starts it (invented companies and numbers only)."""
from __future__ import annotations

import dataclasses
import json
import re
from datetime import date, datetime, timezone

import pandas as pd
import pytest

import run
from tascreen import deck, github, setups_list
from tascreen.contracts import UNIVERSE
from tascreen.errors import ProviderError
from tascreen.store import Store
from tascreen.xnews import Post

NOON = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)          # 12:00 in Israel, a Wednesday


def _event(title, tickers=(), summary="קרה משהו"):
    return {"title": title, "summary": summary, "why": "כי", "tag": "מאקרו", "impact": "high", "tickers": list(tickers)}


def _answer(**changes):
    quote = {"name": "S&P 500", "value": "1,234", "change": "+0.1%", "direction": "up"}
    theme = {"title": "נושא", "analysis": "ניתוח", "signal": "neutral", "watch": "רמה"}
    return {"headline": "הכותרת </script><b>", "dek": "משפט", "mood": {"label": "זהיר", "score": 130, "why": "ככה"},
            "market_summary": "נסגר", "market_us": [quote] * 6, "commodities": [quote],
            "events": [_event("זנטריקה מדווחת", ["ZQX"]), _event("הפד"), _event("שוב זנטריקה", ["ZQX"]), _event("נפט"), "junk"],
            "stock_stories": [{"ticker": t, "move": "+1%", "direction": "up", "story": "עלתה"} for t in ("ZQX", "QZV", "VXQ")],
            "horizons": {"now": [theme] * 5, "near": [theme]}, "calendar": [], "risks": [], "opportunities": None,
            "takeaway": "השורה התחתונה", **changes}


class Llm:
    def __init__(self, answer):
        self.answer, self.asked = answer, {}

    def complete(self, **asked):
        self.asked = asked
        return self.answer, {"web_searches": 7}


def test_the_slides_get_one_item_a_company_and_a_sane_number_of_rows():
    slides, usage = deck.write(Llm(_answer()), "facts", searches=9)
    assert [e["title"] for e in slides["events"]] == ["זנטריקה מדווחת", "הפד", "נפט"]
    assert [s["ticker"] for s in slides["stock_stories"]] == ["QZV", "VXQ"]          # ZQX has its event
    assert len(slides["market_us"]) == 4 and slides["mood"]["score"] == 100
    assert {k: len(v) for k, v in slides["horizons"].items()} == {"now": 3, "near": 1, "far": 0}
    assert slides["opportunities"] == [] and usage["web_searches"] == 7


def test_the_request_states_the_limits_in_the_prompt_and_the_shape_in_the_schema():
    llm = Llm(_answer())
    deck.write(llm, "facts", searches=9)
    assert "at most 9 web searches" in llm.asked["system"] and "{{" not in llm.asked["system"]
    assert set(llm.asked["schema"]["required"]) == set(_answer())


@pytest.mark.parametrize("gap", [{"headline": ""}, {"events": [_event("אחד")]}, {"market_us": []}, {"takeaway": None}])
def test_a_deck_without_its_main_slides_is_not_published(gap):
    with pytest.raises(ProviderError):
        deck.write(Llm(_answer(**gap)), "facts", searches=9)


def test_the_news_posts_are_about_money_one_a_company_a_few_an_outlet():
    def post(i, text, author="reuters.com"):
        return Post(id=str(i), author=author, text=text, url="", created_at=f"2026-12-23T0{i}:00:00Z")

    class Source:
        def new_posts(self, accounts, since):
            assert since == int(NOON.timestamp()) - 24 * 3600 and "reuters.com" in accounts
            return ([post(1, "Nvidia shares fall"), post(2, "A film festival opens"), post(3, "Nvidia profit\nrises", "cnbc.com")]
                    + [post(4, f"oil price story {n}", "wsj.com") for n in range(9)])

    lines = deck.news_posts(Source(), NOON)
    assert "- [CNBC] Nvidia profit rises" in lines and not any("fall" in line or "film" in line for line in lines)
    assert sum("[WSJ]" in line for line in lines) == deck.PER_OUTLET


def test_the_request_names_the_last_session_the_holidays_and_the_reports():
    row = {"symbol": "ZQX", "name": "Zentrica", "cap": 50e9, "when": "amc"}
    reports = deck.reports_ahead(lambda day: [row] if day == date(2026, 12, 28) else [], date(2026, 12, 23))
    assert reports == ["- 28.12: ZQX (Zentrica), after the close"]
    text = deck.request(NOON, [], reports, market_tz="America/New_York", session_close="16:15")
    assert "Wednesday 23.12.2026, 12:00 in Israel" in text and "last completed US session: Tuesday 22.12.2026" in text
    assert "closed on: Friday 25.12, Friday 01.01." in text and "close early (13:00 New York) on: Thursday 24.12." in text
    assert reports[0] in text and "(none)" in text


def test_the_site_has_the_deck_its_archive_copy_and_links_to_earlier_days(tmp_path):
    for day in ("2026-12-12", "2026-12-22", "2026-12-23"):
        (tmp_path / "archive").mkdir(exist_ok=True)
        (tmp_path / "archive" / f"{day}.html").write_text("old", encoding="utf-8")
    slides = deck.publish(tmp_path, deck.tidy(_answer()), NOON)
    assert (slides["date"], slides["weekday"], slides["generated"]) == ("23.12.2026", "רביעי", "12:00")

    def shown(name):
        text = (tmp_path / name).read_text(encoding="utf-8")
        blob = re.search(r'<script id="deck-data" type="application/json">(.*?)</script>', text, re.S).group(1)
        assert "<" not in blob and "__DECK_DATA__" not in text
        return json.loads(blob)

    assert shown("index.html")["headline"] == "הכותרת </script><b>"
    assert shown("index.html")["archive"] == [{"date": "22.12", "href": "archive/2026-12-22.html"},
                                              {"date": "12.12", "href": "archive/2026-12-12.html"}]
    assert shown("archive/2026-12-23.html")["archive"][0]["href"] == "2026-12-22.html"
    assert json.loads((tmp_path / "deck.json").read_text(encoding="utf-8")) == slides


def _listed(symbol, kind="ma20", *, added="2026-12-18", text="ממוצע 20 יום החזיק כתמיכה", **more):
    return {"symbol": f"NASDAQ:{symbol}", "kind": kind, "text": text, "added": added, "from_lists": False,
            "watch": 41.25, "line": 41.25, "atr": 1.75, "volume": 2.5, **more}


def _state(**changes):
    zone = "המחיר חזר לבדוק את האזור שנפרץ (41.25-42.75) ב-21/12, החזיק מעליו וקפץ בנפח גבוה, פי 2.5 מהממוצע"
    return {"version": setups_list.VERSION, "day": "2026-12-22", "open_day": "2026-12-22",
            "entries": [_listed("ZQX", "retest", added="2026-12-22", text=zone), _listed("VXQ"), _listed("QZV", "opp"),
                        _listed("XMINE", added="2026-12-22", from_lists=True), _listed("XOLD", from_lists=None)],
            "pool": [_listed("XNEXT")], "managed": ["NASDAQ:XMINE"],
            "events": [{"symbol": "NASDAQ:XOUT", "what": "removed", "reason": "fell_ma", "from_lists": False},
                       {"symbol": "NASDAQ:XMINE2", "what": "removed", "reason": "fell_ma", "from_lists": True},
                       {"symbol": "NASDAQ:XOLD2", "what": "removed", "reason": "fell_ma"},
                       {"symbol": "NASDAQ:ZQX", "what": "added", "text": zone, "from_lists": False}], **changes}


NAMES = {"NASDAQ:ZQX": "Zentrica Holdings, Inc.", "NASDAQ:XMINE": "Private Corp."}


def test_the_list_slide_has_no_price_and_none_of_the_owners_own_stocks():
    """The site is public: whatever is not in this answer is not on it."""
    assert deck.bot_list(_state(), NAMES) == {
        "as_of": "לסגירה של 22.12", "count": 3,
        "new": [{"ticker": "ZQX", "name": "Zentrica",
                 "why": "המחיר חזר לבדוק את האזור שנפרץ ב-21/12, החזיק מעליו וקפץ בנפח גבוה"}],
        "groups": [{"name": "החזיקו על ממוצע 20 יום", "stocks": [{"ticker": "VXQ", "name": ""}]},
                   {"name": "חזרו לממוצע עולה", "stocks": [{"ticker": "QZV", "name": ""}]}],
        "left": [{"why": "נסגרה מתחת לממוצע: התמיכה נשברה", "tickers": ["XOUT"]}]}
    assert [kind for kind, _ in deck.LIST_GROUPS] == list(setups_list.KINDS)     # nobody on it goes unseen


def test_the_list_slide_after_the_open_says_so_and_without_a_list_there_is_none():
    filled = [*_state()["entries"], _listed("XNEXT", "opp", added="2026-12-23", text="הזדמנות: חזרה לממוצע 50 העולה")]
    got = deck.bot_list(_state(open_day="2026-12-23", entries=filled), NAMES)
    assert got["as_of"] == "לפתיחת המסחר ב־23.12"
    assert [(s["ticker"], s["why"]) for s in got["new"]][0] == ("XNEXT", "חזרה לממוצע 50 העולה")
    for none in ({}, _state(day=None), _state(entries=[]), _state(entries=[_listed("XMINE", from_lists=True)])):
        assert deck.bot_list(none, NAMES) is None


def test_the_site_gets_the_deck_as_it_was_written_with_the_bots_list(capsys, tmp_path):
    """2026-12-24: deck_write put 39 stocks in the file, deck_publish tidied it again, and the
    list was not on the site."""
    source, site = tmp_path / "deck.json", tmp_path / "site"
    written = {**deck.tidy(_answer()), "bot_list": deck.bot_list(_state(), NAMES)}
    source.write_text(json.dumps(written), encoding="utf-8")
    assert run.deck_publish(str(source), str(site)) == 0
    assert capsys.readouterr().out.strip().endswith(", list=3")
    published = json.loads((site / "deck.json").read_text(encoding="utf-8"))
    assert published.items() >= written.items()
    pages = [site / "index.html", *(site / "archive").glob("*.html")]
    assert len(pages) == 2 and all('"bot_list"' in p.read_text(encoding="utf-8") for p in pages)
    source.write_text(json.dumps(deck.tidy(_answer())), encoding="utf-8")       # no list that day
    assert run.deck_publish(str(source), str(site)) == 0
    assert capsys.readouterr().out.strip().endswith(", list=none")


@pytest.mark.parametrize("text, said", [
    ("המחיר חזר לבדוק את ממוצע 150 יום ב-21/12, החזיק מעליו וקפץ בנפח מעט מעל הממוצע (פי 1.2)",
     "המחיר חזר לבדוק את ממוצע 150 יום ב-21/12, החזיק מעליו וקפץ בנפח מעט מעל הממוצע"),
    ("פריצה מתבנית דגל ב-21/12 בנפח נמוך, כ-20% מתחת לממוצע", "פריצה מתבנית דגל ב-21/12 בנפח נמוך"),
    ("נשלחה כהזדמנות: חזרה לממוצע 20 העולה", "חזרה לממוצע 20 העולה"),
    ("נבחרה בדוח הערב", "נבחרה בדוח הערב"), (None, ""),
    ("המחיר מעל 41.25", ""), ("המחיר מעל 1,041", ""), ("עלתה 4%", "")])     # a wording not known yet
def test_a_reason_never_carries_a_number_of_the_price_source(text, said):
    assert deck._reason(text) == said


def test_the_teaser_waits_until_the_new_deck_is_served():
    old, new = {"date": "22.12.2026", "generated": "12:04"}, {"date": "23.12.2026", "generated": "12:04"}
    answers, slept = iter([OSError("down"), old, new]), []

    def read():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    deck.wait_until_served(new, read=read, sleep=slept.append)
    assert len(slept) == 2
    with pytest.raises(ProviderError):
        deck.wait_until_served(new, read=lambda: old, sleep=slept.append, tries=3)


def test_the_teaser_has_the_headline_three_events_and_a_fresh_link():
    data = {"headline": "S&P <up>", "mood": {"label": "אופטימי"},
            "events": [{"title": f"e{i}"} for i in range(5)] + ["junk"]}
    text = deck.teaser(data, now=NOON)
    assert "23.12" in text and "<b>S&amp;P &lt;up&gt;</b>" in text and "אופטימי" in text
    assert "• e2" in text and "• e3" not in text
    assert 'href="https://twitx2003-rgb.github.io/ta-screener/?d=2026-12-23"' in text


def test_the_teaser_goes_to_the_group_a_trial_to_nobody_and_a_failure_prints_its_class(monkeypatch, capsys, tmp_path):
    from tascreen import notify

    sent = []

    class Bot:
        def send(self, text, html=False):
            sent.append((text, html))

    monkeypatch.setattr(notify, "from_environment", lambda: Bot())
    monkeypatch.setattr(deck, "wait_until_served", lambda slides: None)
    deck.publish(tmp_path, deck.tidy(_answer()), NOON)
    assert run.deck_teaser(str(tmp_path), trial=True) == 0 and sent == []
    assert run.deck_teaser(str(tmp_path)) == 0 and len(sent) == 1 and sent[0][1] is True

    def late(slides):
        raise ProviderError("a detail that stays out of the public log")

    monkeypatch.setattr(deck, "wait_until_served", late)
    assert run.deck_teaser(str(tmp_path)) == 1 and len(sent) == 1
    assert capsys.readouterr().out.splitlines() == ["deck-teaser: status=trial", "deck-teaser: status=sent",
                                                    "deck-teaser: status=error ProviderError"]


def test_the_deck_is_started_once_a_day_from_its_hour(monkeypatch, capsys):
    started, asked, runs = [], [], []
    monkeypatch.setattr(github, "dispatch", lambda workflow, inputs: started.append((workflow, inputs)) or 204)
    monkeypatch.setattr(github, "runs_since", lambda workflow, since: asked.append(since) or list(runs))
    settings = run.load_settings()
    for early_or_late in (datetime(2026, 12, 23, 9, 49, tzinfo=timezone.utc), datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)):
        run.ensure_deck(settings, now=early_or_late)
    assert started == [] and asked == []
    run.ensure_deck(settings, now=NOON)
    assert started == [("deck.yml", {})] and asked[0].astimezone(timezone.utc) == datetime(2026, 12, 23, 9, 50, tzinfo=timezone.utc)
    broke = {"status": "completed", "conclusion": "failure", "updated_at": "2026-12-23T09:58:00Z"}
    capsys.readouterr()
    for found, said in (([{"status": "in_progress", "conclusion": None}], "running"),
                        ([{"status": "completed", "conclusion": "success"}], "done"),
                        ([broke], "waiting (1 failed, the last 2 min ago)"), ([broke] * 2, "gave up (2 runs failed)")):
        runs[:] = found
        run.ensure_deck(settings, now=NOON)
        assert capsys.readouterr().out.strip() == f"ensure-deck: {said}"
    assert len(started) == 1


def test_the_deck_is_written_without_a_source_that_fails(monkeypatch, capsys, tmp_path):
    """The posts and the reports only help: Claude searches the web itself."""
    from tascreen import bsky, llm

    def down(self, accounts, since):
        raise ProviderError("every account failed")

    claude = Llm(_answer())
    monkeypatch.setattr(bsky.BlueskySource, "new_posts", down)
    monkeypatch.setattr(llm, "ClaudeCodeLLM", lambda **k: claude)
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    out, settings = tmp_path / "deck.json", dataclasses.replace(run.load_settings(), root=tmp_path)
    assert run.deck_write(settings, str(out)) == 0
    assert capsys.readouterr().out.strip() == "deck-write: status=ok, posts=failed, reports=0, list=none, events=3, searches=7"
    slides = json.loads(out.read_text(encoding="utf-8"))
    assert slides["takeaway"] and "bot_list" not in slides and "(none)" in claude.asked["user"]
    # the bot's list joins the slides once Claude is done: its web tools never hear of it
    companies = pd.DataFrame([{**dict.fromkeys(UNIVERSE.columns, 1.0), "symbol": s, "exchange": "NASDAQ",
                               "ticker": s.split(":")[1], "description": name} for s, name in NAMES.items()])
    Store(settings.data_dir).write_universe(date(2026, 12, 22), companies, {})
    setups_list.path(settings.data_dir).write_text(json.dumps(_state()), encoding="utf-8")
    assert run.deck_write(settings, str(out)) == 0
    assert ", list=3, " in capsys.readouterr().out and "ZQX" not in str(claude.asked)
    assert json.loads(out.read_text(encoding="utf-8"))["bot_list"] == deck.bot_list(_state(), NAMES)
    claude.answer = _answer(headline="")
    assert run.deck_write(settings, str(tmp_path / "no.json")) == 1 and not (tmp_path / "no.json").exists()
    assert capsys.readouterr().out.strip() == "deck-write: status=error ProviderError"


def test_only_the_deck_gets_web_tools():
    from tascreen.llm import ClaudeCodeLLM

    def args(**more):
        return ClaudeCodeLLM(model="m", effort="low", command=["claude"], environ={}, **more)._args("s", {}, "json")

    plain, web = args(), args(tools=deck.WEB_TOOLS)
    assert plain[plain.index("--tools") + 1] == "" and "--allowedTools" not in plain
    assert web[web.index("--tools") + 1] == web[web.index("--allowedTools") + 1] == "WebSearch,WebFetch"

"""Breaking news: what a round does with the posts it reads (a fake reader), Claude's picks
(SyntheticLLM), the message, and what is remembered between runs. Synthetic posts only; the
reader itself is in test_bsky.py."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from tascreen import xnews
from tascreen.config import XNewsSettings
from tascreen.errors import ConfigError, ProviderError
from tascreen.llm import SyntheticLLM

NOW = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)


PHOTO = "https://cdn.bsky.app/img/synthetic.jpg"


def row(post_id, author="NewsDesk", text="Company A raises guidance", photo=""):
    return xnews.Post(id=post_id, author=author, text=text, url=f"https://x.com/{author}/status/{post_id}",
                      created_at="2026-01-05T14:58:00Z", photo=photo)


def photo_row(post_id):
    return row(post_id, photo=PHOTO)


class FakeReader:
    """tascreen/bsky.py's BlueskySource: the given reads, one after another."""

    def __init__(self, *reads):
        self.reads, self.asked, self.calls = list(reads), [], 0

    def new_posts(self, accounts, since):
        self.calls += 1
        self.asked.append((tuple(accounts), since))
        return self.reads.pop(0) if self.reads else []


def picker(*picks):
    return SyntheticLLM(lambda system, user, schema: {"picks": list(picks)})


def run(tmp_path, reader, llm, sent, accounts=("NewsDesk",), **kw):
    made = []

    def factory():
        made.append(llm)
        return llm

    summary = xnews.run_once(accounts=list(accounts), source=reader,
                             llm_factory=factory, send=sent.append, state_path=tmp_path / "state.json",
                             now=kw.pop("now", NOW), min_importance=kw.pop("min_importance", 4),
                             daily_read_cap=kw.pop("daily_read_cap", 1000),
                             fetch=kw.pop("fetch", lambda url: None), **kw)       # never online
    return summary, made


def test_only_important_posts_are_sent_once(tmp_path):
    page = [row("11"), row("12", text="gm everyone"), row("13", text="lunch")]
    llm = picker({"post_id": "11", "importance": 5, "summary_he": "חברה A העלתה תחזית <חשוב>"},
                 {"post_id": "12", "importance": 2, "summary_he": "ברכת בוקר"})
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["read"] == 3 and summary["new"] == 3 and summary["sent"] == 1
    assert len(sent) == 1 and "https://x.com/NewsDesk/status/11" in sent[0]
    assert "&lt;חשוב&gt;" in sent[0] and "ברכת בוקר" not in sent[0]              # escaped, and 2 < 4
    # the same posts again: nothing new, so no model call and no message
    summary, made = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["new"] == 0 and made == [] and len(sent) == 1


def test_an_invented_or_broken_pick_is_rejected(tmp_path):
    llm = picker({"post_id": "999", "importance": 5, "summary_he": "לא קיים"},
                 {"post_id": "21", "importance": 9, "summary_he": "ציון שבור"},
                 {"post_id": "22", "importance": 4, "summary_he": ""})
    sent = []
    summary, _ = run(tmp_path, FakeReader([row("21"), row("22")]), llm, sent)
    assert summary["rejected"] == 3 and summary["sent"] == 0 and sent == []


def test_each_round_reads_from_a_little_before_the_last_one(tmp_path):
    accounts, stamp = ("reuters.com", "cnbc.com"), int(NOW.timestamp())
    reader = FakeReader([row("31"), row("32")])
    summary, _ = run(tmp_path, reader, picker(), [], accounts=accounts)
    assert summary["calls"] == 1 and summary["read"] == 2
    assert reader.asked == [(accounts, stamp - 900 - xnews.OVERLAP_S)]              # the first round: 15 minutes
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["since"] == stamp and state["seen"] == ["31", "32"]
    run(tmp_path, reader, picker(), [], accounts=accounts, now=datetime(2026, 1, 5, 15, 10, tzinfo=timezone.utc))
    assert reader.asked[1] == (accounts, stamp - xnews.OVERLAP_S)


def test_a_failed_send_is_retried_next_run(tmp_path):
    page = [row("41")]
    llm = picker({"post_id": "41", "importance": 5, "summary_he": "חדשה"})

    def broken(text):
        raise ProviderError("Telegram sendMessage: HTTP 502")

    with pytest.raises(ProviderError):
        xnews.run_once(accounts=["NewsDesk"], source=FakeReader(page),
                       llm_factory=lambda: llm, send=broken, state_path=tmp_path / "state.json",
                       now=NOW, min_importance=4, daily_read_cap=1000)
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["sent"] == 1 and len(sent) == 1


def test_the_daily_cap_stops_reading(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"reads": {"day": "2026-01-05", "posts": 50}}),
                                         encoding="utf-8")
    reader = FakeReader()
    summary, _ = run(tmp_path, reader, picker(), [], daily_read_cap=50)
    assert summary["read_status"] == "daily cap" and reader.asked == []
    summary, _ = run(tmp_path, reader, picker(), [], daily_read_cap=50,
                     now=datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc))      # a new day
    assert "read_status" not in summary and summary["status"] == "ok"


def test_claude_is_asked_every_20_minutes_at_most(tmp_path):
    """Posts read in between wait and are judged together; the daily cap is kept."""
    llm = picker({"post_id": "52", "importance": 5, "summary_he": "חדשה"})
    sent = []
    first, made = run(tmp_path, FakeReader([row("51")]), llm, sent,
                      llm_min_interval_s=1200)
    assert first["judged"] == 1 and len(made) == 1
    ten = datetime(2026, 1, 5, 15, 10, tzinfo=timezone.utc)
    waiting, made = run(tmp_path, FakeReader([row("52")]), llm, sent,
                        now=ten, llm_min_interval_s=1200)
    assert waiting["judged"] == 0 and waiting["waiting"] == 1 and made == [] and sent == []
    twenty = datetime(2026, 1, 5, 15, 20, tzinfo=timezone.utc)
    later, made = run(tmp_path, FakeReader([row("53")]), llm, sent,
                      now=twenty, llm_min_interval_s=1200)
    assert later["judged"] == 2 and later["sent"] == 1 and "52" in llm.calls[-1] and "53" in llm.calls[-1]
    assert later["claude_today"] == 2
    capped, made = run(tmp_path, FakeReader([row("54")]), llm, sent,
                       now=datetime(2026, 1, 5, 16, 0, tzinfo=timezone.utc), llm_daily_cap=2)
    assert capped["status"] == "claude daily cap" and made == [] and capped["waiting"] == 1


def test_the_usage_limit_pauses_claude_for_an_hour(tmp_path):
    from tascreen.llm import UsageLimit

    def limited(system, user, schema):
        raise UsageLimit("Claude usage limit reached")

    page = [row("61")]
    summary, _ = run(tmp_path, FakeReader(page), SyntheticLLM(limited), [])
    assert summary["status"] == "claude limit" and summary["waiting"] == 1
    llm = picker({"post_id": "61", "importance": 5, "summary_he": "חדשה"})
    soon, made = run(tmp_path, FakeReader(), llm, [], now=datetime(2026, 1, 5, 15, 30, tzinfo=timezone.utc))
    assert made == [] and soon["waiting"] == 1
    sent = []
    back, _ = run(tmp_path, FakeReader(), llm, sent, now=datetime(2026, 1, 5, 16, 1, tzinfo=timezone.utc))
    assert back["sent"] == 1 and len(sent) == 1


def _limited():
    from tascreen.llm import UsageLimit

    def answer(system, user, schema):
        raise UsageLimit("Claude usage limit reached")
    return SyntheticLLM(answer)


def _at(hour, minute=0, day=5):
    return datetime(2026, 1, day, hour, minute, tzinfo=timezone.utc)


def test_the_owner_hears_once_that_claude_is_away_and_once_that_it_is_back(tmp_path):
    told = []

    def go(when, llm, *posts):
        return run(tmp_path, FakeReader(list(posts)), llm, [], now=when, tell=told.append)[0]

    go(_at(20), _limited(), row("1"))
    assert told == []                                       # a short limit is not worth a message
    assert go(_at(21, 1), _limited(), row("2"))["claude_away"] == "told" and "נגמרה" in told[0]
    go(_at(23), _limited(), row("3"))
    go(_at(4, 0, day=6), _limited(), row("4"))              # a new day's counts keep what is known
    assert len(told) == 1
    back = go(_at(9, 0, day=6), picker(), row("5"))
    assert back["claude_back"] == "told" and "13 שעות" in told[1]
    go(_at(10, 0, day=6), _limited(), row("6"))
    assert len(told) == 2


def test_a_note_the_app_did_not_take_is_tried_again(tmp_path):
    def refuse(text):
        raise ProviderError("the app did not take it")

    run(tmp_path, FakeReader([row("1")]), _limited(), [], now=_at(15), tell=refuse)
    out, _ = run(tmp_path, FakeReader([row("2")]), _limited(), [], now=_at(16, 1), tell=refuse)
    assert "claude_away" not in out
    told = []
    run(tmp_path, FakeReader([row("3")]), _limited(), [], now=_at(17, 2), tell=told.append)
    assert len(told) == 1


def test_urgent_news_goes_without_claude_and_only_once(tmp_path):
    sent, fed = [], "Fed cuts interest rates by a quarter point"
    out, _ = run(tmp_path, FakeReader([row("1"), row("2", text=fed), row("3", text="Federal Reserve lowers rates, <b>first</b> since spring")]),
                 _limited(), sent, now=_at(15))
    assert out["urgent"] == 1 and out["waiting"] == 2 and len(sent) == 1
    assert "🔴" in sent[0] and "<b>first</b>" not in sent[0]
    again, _ = run(tmp_path, FakeReader([]), _limited(), sent, now=_at(15, 10))
    assert "urgent" not in again and len(sent) == 1         # the same event from another account
    llm = picker()
    run(tmp_path, FakeReader([]), llm, sent, now=_at(16, 5))
    if fed in sent[0]:                                      # Claude is told what went, and does not judge it again
        assert fed in llm.calls[-1]
    assert xnews.load_state(tmp_path / "state.json")["day_log"][0]["sent"] is True


def test_urgent_news_when_the_days_calls_are_used_up_but_not_while_claude_reads(tmp_path):
    sent = []
    run(tmp_path, FakeReader([row("1")]), picker(), sent, now=_at(15))
    waiting, _ = run(tmp_path, FakeReader([row("2", text="Stocks plunge as trading opens")]), picker(), sent,
                     now=_at(15, 10), llm_min_interval_s=1800)
    assert "urgent" not in waiting and sent == []           # Claude reads it in 20 minutes
    capped, _ = run(tmp_path, FakeReader([]), picker(), sent, now=_at(15, 40), llm_daily_cap=1)
    assert capped["urgent"] == 1 and len(sent) == 1


@pytest.mark.parametrize("text, kind", [
    ("BREAKING: Fed holds interest rates steady", "fed"),
    ("US inflation rose 3.1% in May, more than expected", "data"),
    ("Company A agrees to buy Company B for $24.5 billion in cash", "deal"),
    ("Company A files for Chapter 11", "bankruptcy"),
    ("Trading halted on all US exchanges", "halt"),
    ("White House announces new tariffs on imported cars", "tariffs"),
    ("Company A to buy Company B for $2 billion", None),
    ("Company A to buy back $20 billion of its shares", None),
    ("Fed may cut rates in June", None),
    ("Why the Fed cuts rates before elections", None),
    ("Stocks could plunge if the talks fail", None),
    ("Will the Fed cut rates?", None),
    ("Company A raises guidance", None),
])
def test_what_is_urgent_by_the_posts_own_words(text, kind):
    from tascreen import urgent

    assert urgent.kind(text) == kind


def test_account_names_are_checked():
    assert XNewsSettings(accounts=["@Reuters.com", "name.bsky.social", "reuters.com"]).accounts == ("reuters.com", "name.bsky.social")
    for bad in (["not an account"], "reuters.com", ["NewsDesk"]):
        with pytest.raises(ConfigError):
            XNewsSettings(accounts=bad)
    with pytest.raises(ConfigError):
        XNewsSettings(min_importance=6)
    with pytest.raises(ConfigError):
        XNewsSettings(claude_daily_cap=10, claude_evening_reserve=10)


def test_a_long_message_fits_telegram():
    picks = [(row(str(n)), {"importance": 4, "summary_he": "א" * 400}) for n in range(20)]
    assert len(xnews.message(picks)) <= 4000


def test_after_three_months_the_owner_is_told_once_and_nothing_is_read(tmp_path):
    sent = []
    kw = dict(until="2026-01-05", state_path=tmp_path / "state.json", send=sent.append)
    assert not xnews.past_end(now=NOW, **kw) and sent == []                   # the last day still runs
    later = datetime(2026, 1, 6, 10, 0, tzinfo=timezone.utc)
    assert not xnews.past_end(now=later, **{**kw, "until": ""}) and sent == []        # no end date
    assert xnews.past_end(now=later, **kw) and xnews.past_end(now=later, **kw)
    assert sent == [xnews.ENDED_TEXT]
    with pytest.raises(ConfigError):
        XNewsSettings(until="three months")


def test_each_story_of_a_round_goes_with_its_own_picture(tmp_path):
    # owner, 2026-12-28: a story comes with the picture its post went up with
    page = [photo_row("91"), row("92")]
    llm = picker({"post_id": "91", "importance": 5, "summary_he": "חדשה עם גרף"},
                 {"post_id": "92", "importance": 4, "summary_he": "חדשה בלי תמונה"})
    sent, photos = [], []
    summary, state = run(tmp_path, FakeReader(page), llm, sent, send_photo=lambda u, c: photos.append((u, c)))
    assert summary["sent"] == 2 and summary["photos"] == 1
    # no account name; the headline in bold, each line opened with a right-to-left mark
    assert photos == [(PHOTO, '\u200f🔴 <b>חדשה עם גרף</b> <a href="https://x.com/NewsDesk/status/91">↗</a>')]
    assert sent == ['\u200f🟠 <b>חדשה בלי תמונה</b> <a href="https://x.com/NewsDesk/status/92">↗</a>']


def test_a_lone_story_with_a_photo_goes_as_the_photo(tmp_path):
    sent, photos = [], []
    summary, _ = run(tmp_path, FakeReader([photo_row("93")]),
                     picker({"post_id": "93", "importance": 5, "summary_he": "חדשה עם גרף"}), sent,
                     send_photo=lambda u, c: photos.append((u, c)))
    assert summary["photos"] == 1 and sent == []
    assert photos == [(PHOTO,
                       '\u200f🔴 <b>חדשה עם גרף</b> <a href="https://x.com/NewsDesk/status/93">↗</a>')]


def test_a_photo_telegram_cannot_fetch_goes_as_text(tmp_path):
    def refused(url, caption):
        raise ProviderError("Telegram sendPhoto: wrong file identifier")

    sent = []
    summary, _ = run(tmp_path, FakeReader([photo_row("95")]),
                     picker({"post_id": "95", "importance": 5, "summary_he": "חדשה"}), sent, send_photo=refused)
    assert summary["photos"] == 0 and len(sent) == 1 and "status/95" in sent[0]


def test_a_waiting_post_keeps_its_photo(tmp_path):
    llm = picker({"post_id": "97", "importance": 5, "summary_he": "חדשה"})
    run(tmp_path, FakeReader([row("96")]), llm, [], llm_min_interval_s=1200)
    run(tmp_path, FakeReader([photo_row("97")]), llm, [],
        now=datetime(2026, 1, 5, 15, 10, tzinfo=timezone.utc), llm_min_interval_s=1200)       # waits
    photos = []
    run(tmp_path, FakeReader(), llm, [], now=datetime(2026, 1, 5, 15, 20, tzinfo=timezone.utc),
        llm_min_interval_s=1200, send_photo=lambda u, c: photos.append(u))
    assert photos == [PHOTO]


def test_a_chart_gets_one_line_saying_what_it_shows(tmp_path):
    def answer(system, user, schema):
        if "images" in schema["properties"]:
            return {"images": [{"post_id": "101", "image_he": "גרף של תשואת האג\"ח ל-10 שנים בשנה האחרונה"},
                               {"post_id": "999", "image_he": "המצאה"}]}
        return {"picks": [{"post_id": "101", "importance": 5, "summary_he": "התשואה קפצה"},
                          {"post_id": "102", "importance": 5, "summary_he": "תמונה של מנכ\"ל"}]}

    llm = SyntheticLLM(answer)
    sent = []
    page = [photo_row("101"), photo_row("102")]
    summary, _ = run(tmp_path, FakeReader(page), llm, [], send_photo=lambda u, c: sent.append(c),
                     fetch=lambda url: ("image/jpeg", b"synthetic"))
    assert summary["explained"] == 1 and llm.images == [2] and summary["claude_today"] == 2
    first, second = sent
    assert first.endswith("\n\u200f📊 גרף של תשואת האג&quot;ח ל-10 שנים בשנה האחרונה")
    assert "📊" not in second                                           # not a chart: no line


def test_the_news_goes_out_even_if_the_picture_look_fails(tmp_path):
    def answer(system, user, schema):
        if "images" in schema["properties"]:
            raise ProviderError("Claude Code returned an error (error_during_execution): x")
        return {"picks": [{"post_id": "111", "importance": 5, "summary_he": "חדשה"}]}

    photos = []
    summary, _ = run(tmp_path, FakeReader([photo_row("111")]),
                     SyntheticLLM(answer), [], send_photo=lambda u, c: photos.append(c),
                     fetch=lambda url: ("image/png", b"synthetic"))
    assert summary["explain_error"] == "ProviderError" and len(photos) == 1 and "📊" not in photos[0]


def test_only_the_news_sites_own_pictures_are_fetched():
    assert xnews.fetch_image("https://evil.example/x.jpg") is None


def test_a_short_analysis_goes_under_the_news_unless_it_gives_advice(tmp_path):
    llm = picker({"post_id": "121", "importance": 5, "summary_he": "חברה A העלתה תחזית",
                  "analysis_he": "העלאת תחזית מצביעה על ביקוש חזק; מניות הענף רגישות לזה"},
                 {"post_id": "122", "importance": 5, "summary_he": "חברה B הורידה תחזית",
                  "analysis_he": "כדאי למכור את המניה"})
    sent = []
    run(tmp_path, FakeReader([row("121"), row("122")]), llm, sent)
    first, second = sent
    assert first.endswith("↗</a>\n\u200f💡 העלאת תחזית מצביעה על ביקוש חזק; מניות הענף רגישות לזה")
    assert "💡" not in second and "למכור" not in second


def test_on_the_weekend_only_the_dramatic_goes_out(tmp_path):
    llm = picker({"post_id": "131", "importance": 3, "summary_he": "עדכון רגיל"},
                 {"post_id": "132", "importance": 4, "summary_he": "חשוב לשבוע הבא"})
    page = [row("131"), row("132")]
    saturday = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)
    sent = []
    run(tmp_path, FakeReader(page), llm, sent, now=saturday, min_importance=3)
    assert len(sent) == 1 and "חשוב לשבוע הבא" in sent[0]
    assert llm.calls[-1].startswith("It is the weekend")
    sent = []
    run(tmp_path / "weekday", FakeReader(page), llm, sent, min_importance=3)        # a Monday
    assert "עדכון רגיל" in sent[1] and not llm.calls[-1].startswith("It is the weekend")


def test_after_a_night_only_the_last_hour_is_read(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"since": int(NOW.timestamp()) - 17 * 3600}),
                                         encoding="utf-8")
    reader = FakeReader()
    run(tmp_path, reader, picker(), [])
    since = int(NOW.timestamp()) - xnews.MAX_LOOKBACK_S - xnews.OVERLAP_S
    assert reader.asked[0][1] == since


def test_one_story_from_three_accounts_goes_out_once_with_its_sources(tmp_path):
    page = [row("141", author="DeItaone"), row("142", author="zerohedge"),
                       row("143", author="markets")]
    llm = picker({"post_id": "141", "importance": 5, "summary_he": "המדד עלה", "analysis_he": "",
                  "same_story_as": "", "repeat_of_sent": False},
                 {"post_id": "142", "importance": 5, "summary_he": "כפול", "analysis_he": "",
                  "same_story_as": "141", "repeat_of_sent": False},
                 {"post_id": "143", "importance": 3, "summary_he": "כפול", "analysis_he": "",
                  "same_story_as": "142", "repeat_of_sent": False})           # a chain ends at 141
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["sent"] == 1 and summary["merged"] == 2 and "כפול" not in sent[0]
    assert sent[0].startswith("\u200f🔴 <b>המדד עלה</b>") and "DeItaone" not in sent[0].split("<a")[0]
    assert sent[0].count("↗") == 1                                     # the main post's link only


def test_a_repeat_of_what_was_sent_is_dropped_and_the_sent_list_is_shown(tmp_path):
    llm = picker({"post_id": "151", "importance": 5, "summary_he": "הפד הוריד ריבית", "analysis_he": "",
                  "same_story_as": "", "repeat_of_sent": False})
    run(tmp_path, FakeReader([row("151")]), llm, [])
    llm2 = picker({"post_id": "152", "importance": 5, "summary_he": "שוב הריבית", "analysis_he": "",
                   "same_story_as": "", "repeat_of_sent": True})
    sent = []
    later = datetime(2026, 1, 5, 15, 40, tzinfo=timezone.utc)
    summary, _ = run(tmp_path, FakeReader([row("152")]), llm2, sent,
                     now=later)
    assert summary["repeats"] == 1 and sent == []
    shown = json.loads(llm2.calls[-1])["already_sent"]
    assert shown == [{"author": "NewsDesk", "summary_he": "הפד הוריד ריבית", "topic": "", "minutes_ago": 40}]
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert [r["id"] for r in state["recent"]] == ["151", "152"]          # kept for the explainer


def test_only_the_best_few_go_out_and_the_budget_refills():
    posts = [row(str(i), author=f"Desk{i}") for i in range(5)]

    def pk(post, importance, sources=0):
        return (post, {"importance": importance, "summary_he": "x", "analysis_he": "",
                       "sources": [("Other", "https://x.com/Other/status/9")] * sources})

    day, t0, cap = "2027-01-15", 1_800_000_000, {"max_per_round": 2, "daily_max": 12}
    picks = [pk(posts[0], 3), pk(posts[1], 4), pk(posts[2], 3, 2), pk(posts[3], 5), pk(posts[4], 4, 1)]
    out, budget, held = xnews.ration(picks, {}, t0, day, **cap)
    assert [p.id for p, _ in out] == ["3", "4"] and held == 3     # the 5, then the 4 told by two accounts
    out, budget, held = xnews.ration([pk(posts[0], 4), pk(posts[1], 5)], budget, t0 + 600, day, **cap)
    assert [p.id for p, _ in out] == ["1"] and held == 1          # 10 minutes later: only a 5
    out, budget, _ = xnews.ration([pk(posts[0], 3)], budget, t0 + 600 + 6000, day, **cap)
    assert len(out) == 1 and budget["sent"] == 2                  # 100 minutes on: one regular story
    full = {"tokens": 2, "at": t0, "day": day, "sent": 12}
    assert [p.id for p, _ in xnews.ration([pk(posts[0], 4), pk(posts[1], 5)], full, t0, day, **cap)[0]] == ["1"]
    assert len(xnews.ration([pk(posts[0], 4)], full, t0, "2027-01-16", **cap)[0]) == 1    # a new day


def test_every_pick_is_logged_for_the_morning_digest(tmp_path):
    page = [row(str(n), author=f"Desk{n}") for n in range(1, 5)]
    llm = picker(*[{"post_id": str(n), "importance": 4, "summary_he": f"ידיעה {n}", "analysis_he": ""}
                   for n in range(1, 5)])
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["sent"] == 2 and summary["held_back"] == 2                  # the budget: two a round
    log = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["day_log"]
    assert [r["id"] for r in log] == ["1", "2", "3", "4"] and sum(r["sent"] for r in log) == 2
    assert log[0]["summary_he"] == "ידיעה 1" and log[0]["importance"] == 4 and log[0]["url"].endswith("/1")


def test_the_updates_rated_2_are_kept_for_the_digest_but_never_sent(tmp_path):
    page = [row("1"), row("2", author="Desk2")]
    llm = picker({"post_id": "1", "importance": 4, "summary_he": "חשוב", "analysis_he": ""},
                 {"post_id": "2", "importance": 2, "summary_he": "עדכון מעניין", "analysis_he": ""})
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent, min_importance=3)
    assert summary["sent"] == 1 and "עדכון מעניין" not in sent[0]
    log = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["day_log"]
    assert [(r["id"], r["importance"], r["sent"]) for r in log] == [("1", 4, True), ("2", 2, False)]


def _deduper(seen):
    """A fake deduper: a post is a repeat when any story was shown as already sent."""
    def answer(system, user, schema):
        data = json.loads(user)
        seen.append(data["already_sent"])
        return {"picks": [{"post_id": p["post_id"], "importance": 5, "summary_he": f"סיפור {p['post_id']}",
                           "analysis_he": "", "same_story_as": "",
                           "repeat_of_sent": bool(data["already_sent"])} for p in data["posts"]]}
    return SyntheticLLM(answer)


def test_a_story_sent_three_hours_ago_is_still_shown_and_its_repeat_dropped(tmp_path):
    # invented: a yield record sent by one account, repeated 3 h later by another with another year
    first = row("161", author="DeskOne", text="Bond yield at highest since 1998")
    again = row("162", author="DeskTwo", text="Bond yield at highest since 1996")
    shown = []
    sent = []
    run(tmp_path, FakeReader([first]), _deduper(shown), sent,
        accounts=("DeskOne", "DeskTwo"))
    assert len(sent) == 1
    later = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)                       # three hours on
    summary, _ = run(tmp_path, FakeReader([again]), _deduper(shown), sent,
                     accounts=("DeskOne", "DeskTwo"), now=later)
    assert shown[-1] == [{"author": "DeskOne", "summary_he": "סיפור 161", "topic": "", "minutes_ago": 180}]
    assert summary["repeats"] == 1 and summary["sent"] == 0 and len(sent) == 1


def test_a_story_older_than_the_window_is_forgotten(tmp_path):
    stamp = int(NOW.timestamp())
    (tmp_path / "state.json").write_text(json.dumps({"sent_recent": [
        {"at": stamp - xnews.SENT_WINDOW_S - 60, "author": "Old", "summary_he": "ישן"},
        {"at": stamp - xnews.SENT_WINDOW_S + 60, "author": "Kept", "summary_he": "עדיין"}]}), encoding="utf-8")
    shown = []
    run(tmp_path, FakeReader([row("171")]), _deduper(shown), [])
    assert [r["author"] for r in shown[-1]] == ["Kept"]
    assert xnews.SENT_WINDOW_S >= 8 * 3600                     # a whole session, not two hours


def test_the_sent_list_is_capped_in_the_prompt_and_in_the_state(tmp_path):
    stamp = int(NOW.timestamp())
    rows = [{"at": stamp - 3600 + i, "author": f"Desk{i}", "summary_he": f"סיפור {i}"} for i in range(100)]
    (tmp_path / "state.json").write_text(json.dumps({"sent_recent": rows}), encoding="utf-8")
    shown = []
    run(tmp_path, FakeReader([row("181")]), _deduper(shown), [])
    assert len(shown[-1]) == xnews.SENT_SHOWN_MAX and shown[-1][-1]["author"] == "Desk99"   # the newest
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert len(state["sent_recent"]) == xnews.SENT_RECENT_KEPT


def test_two_accounts_with_different_figures_are_one_story(tmp_path):
    # invented: the same remark, reported with different before/after odds
    page = [row("191", author="DeskOne", text="Hike odds fall to 55% from 80%"),
                       row("192", author="DeskTwo", text="Hike odds fall to 41% from 78%")]
    llm = picker({"post_id": "191", "importance": 5, "summary_he": "הסיכוי להעלאה ירד מ-80% ל-55%",
                  "analysis_he": "", "same_story_as": "", "repeat_of_sent": False},
                 {"post_id": "192", "importance": 5, "summary_he": "הסיכוי ירד מ-78% ל-41%",
                  "analysis_he": "", "same_story_as": "191", "repeat_of_sent": False})
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent, accounts=("DeskOne", "DeskTwo"))
    assert summary["sent"] == 1 and "41%" not in sent[0] and "55%" in sent[0]


def test_the_deduper_is_told_a_different_figure_is_a_repeat_and_an_update_says_so():
    assert "different figures" in xnews.SYSTEM and "revision" in xnews.SYSTEM
    assert '"עדכון:"' in xnews.SYSTEM and "in the last\nday" in xnews.SYSTEM
    assert "another outlet confirming" in xnews.SYSTEM and "When in doubt, it is a repeat" in xnews.SYSTEM


def test_an_empty_analysis_sends_the_news_without_a_line(tmp_path):
    llm = picker({"post_id": "201", "importance": 5, "summary_he": "חברה C הודיעה על רכישה",
                  "analysis_he": "  "})
    sent = []
    run(tmp_path, FakeReader([row("201")]), llm, sent)
    assert "חברה C הודיעה על רכישה" in sent[0] and "💡" not in sent[0]


def test_the_screener_asks_for_new_context_or_nothing():
    from tascreen import agents
    text = agents.card("news-screener")["prompt"]
    assert "must not restate" in text and 'empty string ""' in text
    assert "משפיע על המגזר" in text and "ומניות רגישות לריבית" in text


def test_every_hebrew_writer_shares_the_same_style_block():
    from tascreen import agents

    def glossary(name):
        text = agents.card(name)["prompt"]
        return " ".join(text[text.index("- Every sentence has a verb"):text.index("X = ציוץ.")].split())

    block = glossary("news-screener")
    for name in ("chief-strategist", "chart-reader", "digest-editor", "market-explainer"):
        assert glossary(name) == block, name
    assert "No semicolon" in block and "never first in a sentence" in block and "מינוס 2.6%" in block


def test_the_screener_writes_its_line_like_a_news_desk():
    from tascreen import agents
    text = agents.card("news-screener")["prompt"]
    assert "never the X account's name" in text and '"זנטריקה (ZQX)"' in text
    assert '"לפי הציוץ"' in text and "Present tense" in text and "No teaser" in text


def test_a_news_line_is_bold_escaped_and_right_to_left():
    post = xnews.Post(id="1", author="NewsDesk", text="t", url="https://x.com/NewsDesk/status/1?a=1&b=2",
                      created_at="")
    pick_ = {"importance": 3, "summary_he": "Zentrica <Labs> מעלה תחזית", "analysis_he": "לראשונה מאז 2019",
             "image_he": "גרף ההכנסות"}
    text = xnews.item(post, pick_, with_image=True)
    assert text == ('\u200f🔵 <b>Zentrica &lt;Labs&gt; מעלה תחזית</b> '
                    '<a href="https://x.com/NewsDesk/status/1?a=1&amp;b=2">↗</a>\n'
                    '\u200f💡 לראשונה מאז 2019\n\u200f📊 גרף ההכנסות')
    assert all(line.startswith(xnews.RLM) for line in text.split("\n"))


def test_style_slips_are_counted_but_the_news_still_goes_out():
    posts = [row("161")]
    llm = picker({"post_id": "161", "importance": 5, "summary_he": "ה-Fed השאיר את הריבית",
                  "analysis_he": "ה-swaps מתמחרים הורדה", "same_story_as": "", "repeat_of_sent": False})
    counts: dict[str, int] = {}
    picks, _ = xnews.triage(posts, llm, 3, counts=counts)
    assert len(picks) == 1 and counts["style_slips"] == 2


def test_within_one_importance_a_company_story_goes_first():
    posts = [row(str(i), author=f"Desk{i}") for i in range(3)]
    macro = (posts[0], {"importance": 4, "summary_he": "מדד ה-CPI עלה", "analysis_he": "", "sources": []})
    company = (posts[1], {"importance": 4, "summary_he": "מניית ZQX זינקה", "analysis_he": "", "sources": []})
    big = (posts[2], {"importance": 5, "summary_he": "הפד הוריד ריבית", "analysis_he": "", "sources": []})
    sent, _, held = xnews.ration([macro, company, big], {"tokens": 2.0, "at": 0}, 0, "2026-01-05",
                                 max_per_round=4, daily_max=30)
    assert [k["summary_he"] for _, k in sent] == ["הפד הוריד ריבית", "מניית ZQX זינקה"] and held == 1
    assert xnews.names_company({"summary_he": "ISM ו-PCE"}) is False


# ------------------------------------------------- the round's photos
def _pick(summary="חדשה", importance=4):
    return {"importance": importance, "summary_he": summary, "analysis_he": "", "sources": []}


def test_a_lone_story_without_a_photo_goes_as_text():
    sent = []
    assert xnews.deliver([(row("201"), _pick())], sent.append, lambda u, c: pytest.fail("no photo")) == 0
    assert len(sent) == 1 and "status/201" in sent[0]


def test_a_link_cards_picture_goes_too_and_costs_no_second_look():
    import dataclasses

    photos, card = [], dataclasses.replace(row("202"), thumb=PHOTO)
    assert xnews.deliver([(card, _pick()), (photo_row("203"), _pick("א" * 1500))], pytest.fail, lambda u, c: photos.append((u, c))) == 2
    assert [u for u, _ in photos] == [PHOTO, PHOTO] and len(photos[1][1]) > 1500          # a long text keeps its picture
    assert xnews.explain_images([(card, _pick())], None, lambda url: pytest.fail("a stock photo is not explained")) == 0
    assert xnews._row_post(xnews._post_row(card, 5)) == card


def test_only_a_failure_on_the_first_story_sends_the_round_again():
    sent = []

    def second_fails(text):
        if sent:
            raise ProviderError("the app did not take the message")
        sent.append(text)

    def fails(text):
        raise ProviderError("the app did not take the message")

    picks = [(row("209"), _pick()), (row("210"), _pick())]
    assert xnews.deliver(picks, second_fails, None) == 0 and len(sent) == 1
    with pytest.raises(ProviderError):
        xnews.deliver(picks, fails, None)


def test_the_command_reads_judges_and_sends_with_the_real_settings(tmp_path, monkeypatch, capsys):
    """run.py --xnews end to end, with everything outward replaced."""
    import dataclasses

    import run as cli
    from tascreen import bsky, llm, notify

    class Bot:
        sent = []

        def send(self, text, html=False):
            self.sent.append(text)

        def send_photo_url(self, url, caption, html=False):
            self.sent.append((url, caption))

    settings = dataclasses.replace(cli.load_settings(), root=tmp_path)
    reader = FakeReader([photo_row("501")])
    monkeypatch.setattr(bsky, "BlueskySource", lambda: reader)
    monkeypatch.setattr(llm, "ClaudeCodeLLM", lambda **k: picker({"post_id": "501", "importance": 5, "summary_he": "חדשה"}))
    monkeypatch.setattr(notify, "from_environment", lambda: Bot())
    monkeypatch.setattr(xnews, "fetch_image", lambda url: None)
    assert cli.xnews_pass(settings) == 0
    line = capsys.readouterr().out.strip()
    assert line.startswith("xnews: accounts=") and "read=1" in line and "sent=1" in line and line.endswith("status=ok")
    assert "חדשה" not in line and Bot.sent[0][0] == PHOTO and "reuters.com" in reader.asked[0][0]


def test_a_blocked_private_chat_does_not_stop_the_groups_news(tmp_path):
    from tascreen.errors import ProviderError

    def blocked(text):
        raise ProviderError("Telegram sendMessage: HTTP 403 Forbidden: bot was blocked by the user")

    llm = picker({"post_id": "11", "importance": 5, "summary_he": "חברת ZQX העלתה תחזית", "analysis_he": "",
                  "same_story_as": "", "repeat_of_sent": False},
                 {"post_id": "12", "importance": 3, "summary_he": "חברת ZQX במסיבת עיתונאים", "analysis_he": "",
                  "same_story_as": "", "repeat_of_sent": False})
    sent = []
    summary, _ = run(tmp_path, FakeReader([row("11", text="ZQX up"), row("12", text="ZQX event")]), llm, sent,
                     holdings=["ZQX"], send_private=blocked)
    assert summary["sent"] == 1 and len(sent) == 1 and summary["private_error"] == "ProviderError"
    assert (tmp_path / "state.json").exists()                          # the round was saved


# ------------------------------------------------- one failed pass never stops the loop
def test_a_failed_read_is_counted_and_the_same_window_is_read_again(tmp_path):
    class Down(FakeReader):
        def new_posts(self, accounts, since):
            raise ProviderError("Bluesky: every account failed (10)")

    summary, _ = run(tmp_path, Down(), picker(), [])
    assert summary["read_error"] == "ProviderError" and summary["status"] == "ok"
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["since"] < int(NOW.timestamp())                           # the window is read again


def test_a_failed_claude_call_keeps_the_posts_for_the_next_try(tmp_path):
    def broken(system, user, schema):
        raise ProviderError("Claude Code returned an error (error_during_execution): x")

    summary, _ = run(tmp_path, FakeReader([row("302")]),
                     SyntheticLLM(broken), [])
    assert summary["judge_error"] == "ProviderError" and summary["status"] == "claude failed"
    assert summary["waiting"] == 1


def test_calls_are_kept_for_the_evening_before_the_close(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"llm": {"day": "2026-01-05", "calls": 50, "last": 0}}),
                                         encoding="utf-8")
    llm = picker({"post_id": "21", "importance": 5, "summary_he": "חדשה"})
    page = [row("21")]
    summary, _ = run(tmp_path, FakeReader(page), llm, [], now=NOW.replace(hour=20, minute=30), llm_daily_cap=60,
                     llm_evening_reserve=15)                                                # 15:30 New York
    assert summary["status"] == "claude kept for the evening" and summary["judged"] == 0
    summary, _ = run(tmp_path, FakeReader(), llm, [], now=NOW.replace(hour=21, minute=30), llm_daily_cap=60,
                     llm_evening_reserve=15)                                                # 16:30 New York
    assert summary["judged"] == 1


# --- the night, one running story, and the bold headline (owner, 2026-11-14; invented data) ---

def _story(post_id, importance, topic="", headline=""):
    return {"post_id": post_id, "importance": importance, "summary_he": f"סיפור {post_id}", "analysis_he": "",
            "same_story_as": "", "repeat_of_sent": False, "headline_he": headline,
            "topic": topic}


def test_at_night_only_the_dramatic_goes_out_one_a_round(tmp_path):
    night = datetime(2026, 1, 6, 0, 30, tzinfo=timezone.utc)                      # 02:30 in Israel
    page = [row("401"), row("402"), row("403")]
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), picker(_story("401", 5), _story("402", 5), _story("403", 4)),
                     sent, now=night, night_hours=("22:00", "07:00"))
    assert summary["night"] is True and summary["sent"] == 1 and "סיפור 401" in sent[0]
    assert xnews.is_night(datetime(2026, 1, 6, 4, 59, tzinfo=timezone.utc), "22:00", "07:00")        # 06:59
    assert not xnews.is_night(datetime(2026, 1, 6, 5, 0, tzinfo=timezone.utc), "22:00", "07:00")     # 07:00
    assert xnews.is_night(datetime(2026, 1, 5, 20, 0, tzinfo=timezone.utc), "22:00", "07:00")        # 22:00
    day = datetime(2026, 1, 6, 10, 0, tzinfo=timezone.utc)
    sent2 = []
    summary2, _ = run(tmp_path / "day", FakeReader(page), picker(_story("401", 5), _story("402", 5), _story("403", 4)),
                      sent2, now=day, night_hours=("22:00", "07:00"), max_per_round=4)
    assert "night" not in summary2 and summary2["sent"] == 3


def test_one_running_story_waits_between_its_messages():
    posts = [row(str(i)) for i in range(5)]
    stamp = 1_800_000_000

    def pk(post, importance, topic):
        return (post, {"importance": importance, "summary_he": "x", "topic": topic, "sources": []})

    sent = [{"at": stamp - 3600, "topic": "zqx-ceo-exit"}]
    kept, held = xnews.topic_gate([pk(posts[0], 4, "zqx-ceo-exit"), pk(posts[1], 5, "zqx-ceo-exit"),
                                   pk(posts[2], 4, "fed-rates"), pk(posts[3], 3, "fed-rates"), pk(posts[4], 4, "")],
                                  sent, stamp)
    assert [p.id for p, _ in kept] == ["1", "2", "4"] and held == 2      # a 5 passes; one per topic a round
    full = [{"at": stamp - h * 5 * 3600, "topic": "oil-iran"} for h in (1, 2, 3)]   # three in the last day
    assert xnews.topic_gate([pk(posts[0], 4, "oil-iran")], full, stamp) == ([], 1)


def test_one_company_does_not_fill_the_feed():
    posts = [row(str(i)) for i in range(6)]
    stamp = 1_800_000_000

    def pk(post, importance, headline, summary="x"):
        return (post, {"importance": importance, "headline_he": headline, "summary_he": summary,
                       "topic": "", "sources": []})

    # different topics, same company: the 5 goes first and the company's other stories wait;
    # other companies and stories without a company (CPI is not one) pass
    kept, held = xnews.company_gate([pk(posts[0], 4, "ZQX חתמה על עסקה"), pk(posts[1], 4, "ZQX בסין"),
                                     pk(posts[2], 5, "ZQX קורסת"), pk(posts[3], 4, "WVB מזנקת"),
                                     pk(posts[4], 3, "הריבית לא זזה"), pk(posts[5], 4, "CPI גבוה")],
                                    [], stamp)
    assert [p.id for p, _ in kept] == ["2", "3", "4", "5"] and held == 2
    # without a 5, one story a company a round
    kept, held = xnews.company_gate([pk(posts[0], 4, "ZQX חתמה על עסקה"), pk(posts[1], 4, "ZQX בסין")], [], stamp)
    assert [p.id for p, _ in kept] == ["0"] and held == 1
    # too soon after the last ZQX story (old records have no headline: the summary is read)
    recent = [{"at": stamp - 3600, "summary_he": "סיכום על ZQX"}]
    assert xnews.company_gate([pk(posts[0], 4, "ZQX שוב")], recent, stamp) == ([], 1)
    # spaced out, but already COMPANY_DAILY_MAX today
    day = [{"at": stamp - h * 4 * 3600, "headline_he": "ZQX"} for h in (1, 2)]
    assert xnews.company_gate([pk(posts[0], 4, "ZQX שוב")], day, stamp) == ([], 1)
    # yesterday's stories do not count
    old = [{"at": stamp - 30 * 3600, "headline_he": "ZQX"} for _ in range(3)]
    assert len(xnews.company_gate([pk(posts[0], 4, "ZQX שוב")], old, stamp)[0]) == 1


def test_a_bold_headline_over_the_news_line(tmp_path):
    sent = []
    run(tmp_path, FakeReader([row("411")]),
        picker(_story("411", 5, topic="ZQX CEO!", headline="מנכ\"ל זנטריקה מתפטר.")), sent)
    assert sent[0].startswith("‏🔴 <b>מנכ&quot;ל זנטריקה מתפטר</b>\n‏סיפור 411 <a href=")
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["sent_recent"][-1]["topic"] == ""                         # not a valid key: no topic


def test_an_important_post_is_judged_without_waiting_for_the_round(tmp_path):
    """Owner, 2026-12-28: news sooner, out of the same calls a day."""
    kw = {"llm_min_interval_s": 1800, "hot_interval_s": 300, "hot_daily_max": 1}
    reads = [[row("1", text="A quiet day")], [row("2", text="Another quiet day")], [row("3", text="BREAKING: Acme to buy Zenith")],
             [row("4", text="BREAKING: one more")]]
    calls = [run(tmp_path, FakeReader(rows), picker(), [], now=NOW + timedelta(minutes=m), **kw)[0]
             for rows, m in zip(reads, (0, 6, 12, 18))]
    assert [c["judged"] for c in calls] == [1, 0, 2, 0]                     # the fourth: the day's one hot round was used
    assert calls[2]["hot"] == 1 and calls[2]["claude_today"] == 2
    from tascreen import urgent

    assert urgent.hot("$ZQX names a new chief", ["ZQX"]) and not urgent.hot("A quiet day", ["ZQX"])

"""Breaking news from X: reading (a fake reader), Claude's picks (SyntheticLLM), the
message, and what is remembered between runs. Synthetic posts only."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from tascreen import xnews
from tascreen.config import XNewsSettings
from tascreen.errors import ConfigError, ProviderError
from tascreen.llm import SyntheticLLM

KEY = "fake-x-key-for-tests-0123456789"
NOW = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)


def row(post_id, author="NewsDesk", text="Company A raises guidance", reply=False):
    return {"id": post_id, "text": text, "url": f"https://x.com/{author}/status/{post_id}",
            "createdAt": "Mon Jan 05 14:58:00 +0000 2026", "isReply": reply,
            "author": {"userName": author}}


class FakeReader:
    """GET /twitter/tweet/advanced_search: the given pages, one after another."""

    def __init__(self, *pages):
        self.pages, self.queries = list(pages), []

    def __call__(self, path, params):
        assert path == "/twitter/tweet/advanced_search"
        self.queries.append(params)
        return self.pages.pop(0) if self.pages else {"tweets": [], "has_next_page": False}


def picker(*picks):
    return SyntheticLLM(lambda system, user, schema: {"picks": list(picks)})


def run(tmp_path, reader, llm, sent, accounts=("NewsDesk",), **kw):
    made = []

    def factory():
        made.append(llm)
        return llm

    summary = xnews.run_once(accounts=list(accounts), source=xnews.XSource(KEY, get=reader),
                             llm_factory=factory, send=sent.append, state_path=tmp_path / "state.json",
                             now=kw.pop("now", NOW), min_importance=kw.pop("min_importance", 4),
                             daily_read_cap=kw.pop("daily_read_cap", 1000),
                             fetch=kw.pop("fetch", lambda url: None), **kw)       # never online
    return summary, made


def test_only_important_posts_are_sent_once(tmp_path):
    page = {"tweets": [row("11"), row("12", text="gm everyone"), row("13", reply=True)],
            "has_next_page": False}
    llm = picker({"post_id": "11", "importance": 5, "summary_he": "חברה A העלתה תחזית <חשוב>"},
                 {"post_id": "12", "importance": 2, "summary_he": "ברכת בוקר"})
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["read"] == 2 and summary["new"] == 2 and summary["sent"] == 1   # the reply is skipped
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
    summary, _ = run(tmp_path, FakeReader({"tweets": [row("21"), row("22")], "has_next_page": False}), llm, sent)
    assert summary["rejected"] == 3 and summary["sent"] == 0 and sent == []


def test_accounts_are_grouped_and_pages_followed(tmp_path):
    last = xnews.QUERY_ACCOUNTS              # one account more than a group fit: a second call
    accounts = [f"acct{n}" for n in range(last + 1)]
    reader = FakeReader({"tweets": [row("31")], "has_next_page": True, "next_cursor": "c2"},
                        {"tweets": [row("32")], "has_next_page": False},
                        {"tweets": [row("33", author=f"acct{last}")], "has_next_page": False})
    summary, _ = run(tmp_path, reader, picker(), [], accounts=accounts)
    assert summary["calls"] == 3 and summary["read"] == 3
    assert reader.queries[0]["query"].startswith("(from:acct0 OR from:acct1") and "cursor" not in reader.queries[0]
    assert reader.queries[1]["cursor"] == "c2" and f"from:acct{last}" in reader.queries[2]["query"]
    assert f"from:acct{last - 1})" in reader.queries[0]["query"] and reader.queries[2]["query"].startswith(f"(from:acct{last})")
    since = int(NOW.timestamp()) - 900 - xnews.OVERLAP_S
    assert reader.queries[0]["query"].endswith(f"since_time:{since} -filter:replies")
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["since"] == int(NOW.timestamp()) and state["seen"] == ["31", "32", "33"]


def test_a_failed_send_is_retried_next_run(tmp_path):
    page = {"tweets": [row("41")], "has_next_page": False}
    llm = picker({"post_id": "41", "importance": 5, "summary_he": "חדשה"})

    def broken(text):
        raise ProviderError("Telegram sendMessage: HTTP 502")

    with pytest.raises(ProviderError):
        xnews.run_once(accounts=["NewsDesk"], source=xnews.XSource(KEY, get=FakeReader(page)),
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
    assert summary["read_status"] == "daily cap" and reader.queries == []
    summary, _ = run(tmp_path, reader, picker(), [], daily_read_cap=50,
                     now=datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc))      # a new day
    assert "read_status" not in summary and summary["status"] == "ok"


def test_claude_is_asked_every_20_minutes_at_most(tmp_path):
    """Posts read in between wait and are judged together; the daily cap is kept."""
    llm = picker({"post_id": "52", "importance": 5, "summary_he": "חדשה"})
    sent = []
    first, made = run(tmp_path, FakeReader({"tweets": [row("51")], "has_next_page": False}), llm, sent,
                      llm_min_interval_s=1200)
    assert first["judged"] == 1 and len(made) == 1
    ten = datetime(2026, 1, 5, 15, 10, tzinfo=timezone.utc)
    waiting, made = run(tmp_path, FakeReader({"tweets": [row("52")], "has_next_page": False}), llm, sent,
                        now=ten, llm_min_interval_s=1200)
    assert waiting["judged"] == 0 and waiting["waiting"] == 1 and made == [] and sent == []
    twenty = datetime(2026, 1, 5, 15, 20, tzinfo=timezone.utc)
    later, made = run(tmp_path, FakeReader({"tweets": [row("53")], "has_next_page": False}), llm, sent,
                      now=twenty, llm_min_interval_s=1200)
    assert later["judged"] == 2 and later["sent"] == 1 and "52" in llm.calls[-1] and "53" in llm.calls[-1]
    assert later["claude_today"] == 2
    capped, made = run(tmp_path, FakeReader({"tweets": [row("54")], "has_next_page": False}), llm, sent,
                       now=datetime(2026, 1, 5, 16, 0, tzinfo=timezone.utc), llm_daily_cap=2)
    assert capped["status"] == "claude daily cap" and made == [] and capped["waiting"] == 1


def test_the_usage_limit_pauses_claude_for_an_hour(tmp_path):
    from tascreen.llm import UsageLimit

    def limited(system, user, schema):
        raise UsageLimit("Claude usage limit reached")

    page = {"tweets": [row("61")], "has_next_page": False}
    summary, _ = run(tmp_path, FakeReader(page), SyntheticLLM(limited), [])
    assert summary["status"] == "claude limit" and summary["waiting"] == 1
    llm = picker({"post_id": "61", "importance": 5, "summary_he": "חדשה"})
    soon, made = run(tmp_path, FakeReader(), llm, [], now=datetime(2026, 1, 5, 15, 30, tzinfo=timezone.utc))
    assert made == [] and soon["waiting"] == 1
    sent = []
    back, _ = run(tmp_path, FakeReader(), llm, sent, now=datetime(2026, 1, 5, 16, 1, tzinfo=timezone.utc))
    assert back["sent"] == 1 and len(sent) == 1


def test_a_changed_answer_names_the_real_keys_and_hides_the_key():
    with pytest.raises(ProviderError, match="Actual keys: \\['data', 'more'\\]"):
        xnews.XSource(KEY, get=lambda p, q: {"data": [], "more": False}).new_posts(["NewsDesk"], 0)
    with pytest.raises(ProviderError) as caught:
        xnews.XSource(KEY, get=lambda p, q: {"status": "error", "msg": f"bad key {KEY}"}).new_posts(["a"], 0)
    assert KEY not in str(caught.value) and "<key>" in str(caught.value)


def test_the_key_comes_from_the_environment_or_the_saved_file(tmp_path, monkeypatch):
    assert xnews.key_from_environment() is None
    monkeypatch.setattr(xnews, "CREDENTIALS", tmp_path / "x.json")
    xnews.save_key(" saved-key ")
    assert xnews.key_from_environment() == "saved-key"
    monkeypatch.setenv("X_API_KEY", "env-key")
    assert xnews.key_from_environment() == "env-key"


def test_account_names_are_checked():
    assert XNewsSettings(accounts=["@NewsDesk", "Other_1", "NewsDesk"]).accounts == ("NewsDesk", "Other_1")
    for bad in (["not an account"], "NewsDesk", ["x" * 16]):
        with pytest.raises(ConfigError):
            XNewsSettings(accounts=bad)
    with pytest.raises(ConfigError):
        XNewsSettings(min_importance=6)


def test_a_long_message_fits_telegram():
    picks = [(xnews.to_post(row(str(n))), {"importance": 4, "summary_he": "א" * 400}) for n in range(20)]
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


def test_an_empty_page_ends_the_paging_even_if_more_are_offered(tmp_path):
    reader = FakeReader({"tweets": [row("71")], "has_next_page": True, "next_cursor": "c2"},
                        {"tweets": [], "has_next_page": True, "next_cursor": "c3"})
    summary, _ = run(tmp_path, reader, picker(), [])
    assert summary["calls"] == 2 and summary["read"] == 1


def photo_row(post_id, kind="photo", url="https://pbs.twimg.com/media/synthetic.jpg"):
    return {**row(post_id), "extendedEntities": {"media": [{"type": kind, "media_url_https": url}]}}


def test_only_a_real_photo_is_taken():
    assert xnews.to_post(photo_row("81")).photo == "https://pbs.twimg.com/media/synthetic.jpg"
    assert xnews.to_post(photo_row("82", kind="video")).photo == ""
    assert xnews.to_post(photo_row("83", url="https://evil.example/x.jpg")).photo == ""
    assert xnews.to_post(row("84")).photo == "" and xnews.to_post({**row("85"), "extendedEntities": None}).photo == ""


def test_two_stories_in_a_round_go_in_one_message(tmp_path):
    # owner, 2026-10-01: one message a round, a photo's place taken by its link
    page = {"tweets": [photo_row("91"), row("92")], "has_next_page": False}
    llm = picker({"post_id": "91", "importance": 5, "summary_he": "חדשה עם גרף"},
                 {"post_id": "92", "importance": 4, "summary_he": "חדשה בלי תמונה"})
    sent, photos = [], []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent, send_photo=lambda u, c: photos.append((u, c)))
    assert summary["sent"] == 2 and summary["photos"] == 0 and photos == []
    # no account name; the headline in bold, each line opened with a right-to-left mark
    assert sent == ['\u200f🔴 <b>חדשה עם גרף</b> <a href="https://x.com/NewsDesk/status/91">↗</a>\n\n'
                    '\u200f🟠 <b>חדשה בלי תמונה</b> <a href="https://x.com/NewsDesk/status/92">↗</a>']


def test_a_lone_story_with_a_photo_goes_as_the_photo(tmp_path):
    sent, photos = [], []
    summary, _ = run(tmp_path, FakeReader({"tweets": [photo_row("93")], "has_next_page": False}),
                     picker({"post_id": "93", "importance": 5, "summary_he": "חדשה עם גרף"}), sent,
                     send_photo=lambda u, c: photos.append((u, c)))
    assert summary["photos"] == 1 and sent == []
    assert photos == [("https://pbs.twimg.com/media/synthetic.jpg",
                       '\u200f🔴 <b>חדשה עם גרף</b> <a href="https://x.com/NewsDesk/status/93">↗</a>')]


def test_a_photo_telegram_cannot_fetch_goes_as_text(tmp_path):
    def refused(url, caption):
        raise ProviderError("Telegram sendPhoto: wrong file identifier")

    sent = []
    summary, _ = run(tmp_path, FakeReader({"tweets": [photo_row("95")], "has_next_page": False}),
                     picker({"post_id": "95", "importance": 5, "summary_he": "חדשה"}), sent, send_photo=refused)
    assert summary["photos"] == 0 and len(sent) == 1 and "status/95" in sent[0]


def test_a_waiting_post_keeps_its_photo(tmp_path):
    llm = picker({"post_id": "97", "importance": 5, "summary_he": "חדשה"})
    run(tmp_path, FakeReader({"tweets": [row("96")], "has_next_page": False}), llm, [], llm_min_interval_s=1200)
    run(tmp_path, FakeReader({"tweets": [photo_row("97")], "has_next_page": False}), llm, [],
        now=datetime(2026, 1, 5, 15, 10, tzinfo=timezone.utc), llm_min_interval_s=1200)       # waits
    photos = []
    run(tmp_path, FakeReader(), llm, [], now=datetime(2026, 1, 5, 15, 20, tzinfo=timezone.utc),
        llm_min_interval_s=1200, send_photo=lambda u, c: photos.append(u))
    assert photos == ["https://pbs.twimg.com/media/synthetic.jpg"]


def test_a_chart_gets_one_line_saying_what_it_shows(tmp_path):
    def answer(system, user, schema):
        if "images" in schema["properties"]:
            return {"images": [{"post_id": "101", "image_he": "גרף של תשואת האג\"ח ל-10 שנים בשנה האחרונה"},
                               {"post_id": "999", "image_he": "המצאה"}]}
        return {"picks": [{"post_id": "101", "importance": 5, "summary_he": "התשואה קפצה"},
                          {"post_id": "102", "importance": 5, "summary_he": "תמונה של מנכ\"ל"}]}

    llm = SyntheticLLM(answer)
    sent = []
    page = {"tweets": [photo_row("101"), photo_row("102")], "has_next_page": False}
    summary, _ = run(tmp_path, FakeReader(page), llm, sent, send_photo=lambda u, c: None,
                     fetch=lambda url: ("image/jpeg", b"synthetic"))
    assert summary["explained"] == 1 and llm.images == [2] and summary["claude_today"] == 2
    first, second = sent[0].split("\n\n")                               # one message for the round
    assert first.endswith("\n\u200f📊 גרף של תשואת האג&quot;ח ל-10 שנים בשנה האחרונה")
    assert "📊" not in second                                           # not a chart: no line


def test_the_news_goes_out_even_if_the_picture_look_fails(tmp_path):
    def answer(system, user, schema):
        if "images" in schema["properties"]:
            raise ProviderError("Claude Code returned an error (error_during_execution): x")
        return {"picks": [{"post_id": "111", "importance": 5, "summary_he": "חדשה"}]}

    photos = []
    summary, _ = run(tmp_path, FakeReader({"tweets": [photo_row("111")], "has_next_page": False}),
                     SyntheticLLM(answer), [], send_photo=lambda u, c: photos.append(c),
                     fetch=lambda url: ("image/png", b"synthetic"))
    assert summary["explain_error"] == "ProviderError" and len(photos) == 1 and "📊" not in photos[0]


def test_only_pictures_from_x_are_fetched():
    assert xnews.fetch_image("https://evil.example/x.jpg") is None


def test_a_short_analysis_goes_under_the_news_unless_it_gives_advice(tmp_path):
    llm = picker({"post_id": "121", "importance": 5, "summary_he": "חברה A העלתה תחזית",
                  "analysis_he": "העלאת תחזית מצביעה על ביקוש חזק; מניות הענף רגישות לזה"},
                 {"post_id": "122", "importance": 5, "summary_he": "חברה B הורידה תחזית",
                  "analysis_he": "כדאי למכור את המניה"})
    sent = []
    run(tmp_path, FakeReader({"tweets": [row("121"), row("122")], "has_next_page": False}), llm, sent)
    first, second = sent[0].split("\n\n")
    assert first.endswith("↗</a>\n\u200f💡 העלאת תחזית מצביעה על ביקוש חזק; מניות הענף רגישות לזה")
    assert "💡" not in second and "למכור" not in second


def test_on_the_weekend_only_the_dramatic_goes_out(tmp_path):
    llm = picker({"post_id": "131", "importance": 3, "summary_he": "עדכון רגיל"},
                 {"post_id": "132", "importance": 4, "summary_he": "חשוב לשבוע הבא"})
    page = {"tweets": [row("131"), row("132")], "has_next_page": False}
    saturday = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)
    sent = []
    run(tmp_path, FakeReader(page), llm, sent, now=saturday, min_importance=3)
    assert "חשוב לשבוע הבא" in sent[0] and "עדכון רגיל" not in sent[0]
    assert llm.calls[-1].startswith("It is the weekend")
    sent = []
    run(tmp_path / "weekday", FakeReader(page), llm, sent, min_importance=3)        # a Monday
    assert "עדכון רגיל" in sent[0] and not llm.calls[-1].startswith("It is the weekend")


def test_after_a_night_only_the_last_hour_is_read(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"since": int(NOW.timestamp()) - 17 * 3600}),
                                         encoding="utf-8")
    reader = FakeReader()
    run(tmp_path, reader, picker(), [])
    since = int(NOW.timestamp()) - xnews.MAX_LOOKBACK_S - xnews.OVERLAP_S
    assert f"since_time:{since} " in reader.queries[0]["query"]


def test_one_story_from_three_accounts_goes_out_once_with_its_sources(tmp_path):
    page = {"tweets": [row("141", author="DeItaone"), row("142", author="zerohedge"),
                       row("143", author="markets")], "has_next_page": False}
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
    run(tmp_path, FakeReader({"tweets": [row("151")], "has_next_page": False}), llm, [])
    llm2 = picker({"post_id": "152", "importance": 5, "summary_he": "שוב הריבית", "analysis_he": "",
                   "same_story_as": "", "repeat_of_sent": True})
    sent = []
    later = datetime(2026, 1, 5, 15, 40, tzinfo=timezone.utc)
    summary, _ = run(tmp_path, FakeReader({"tweets": [row("152")], "has_next_page": False}), llm2, sent,
                     now=later)
    assert summary["repeats"] == 1 and sent == []
    shown = json.loads(llm2.calls[-1])["already_sent"]
    assert shown == [{"author": "NewsDesk", "summary_he": "הפד הוריד ריבית", "topic": "", "minutes_ago": 40}]
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert [r["id"] for r in state["recent"]] == ["151", "152"]          # kept for the explainer


def test_only_the_best_few_go_out_and_the_budget_refills():
    posts = [xnews.to_post(row(str(i), author=f"Desk{i}")) for i in range(5)]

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


def test_a_weekly_look_at_the_balance_warns_when_low(tmp_path):
    answers = {"recharge_credits": 150_000, "total_bonus_credits": 20_000}
    asked = []

    def reader(path, params):
        if path == "/oapi/my/info":
            asked.append(path)
            return dict(answers)
        return {"tweets": [], "has_next_page": False}

    sent = []
    summary, _ = run(tmp_path, reader, picker(), sent, low_balance_usd=2.0)
    assert summary["balance_low"] is True and len(sent) == 1
    assert "נשארו 1.70 דולר" in sent[0] and "11 ימים לפחות" in sent[0]      # 1,000 posts a day: 0.15 USD
    again, _ = run(tmp_path, reader, picker(), sent, low_balance_usd=2.0, now=datetime(2026, 1, 6, 15, 0,
                                                                                       tzinfo=timezone.utc))
    assert "balance_low" not in again and len(asked) == 1                  # a week has not passed
    answers["recharge_credits"] = 900_000
    week, _ = run(tmp_path, reader, picker(), sent, low_balance_usd=2.0, now=datetime(2026, 1, 13, 15, 0,
                                                                                      tzinfo=timezone.utc))
    assert week["balance_low"] is False and len(sent) == 1 and len(asked) == 2
    with pytest.raises(ProviderError, match="recharge_credits"):
        xnews.XSource(KEY, get=lambda path, params: {"credits": 5}).balance_usd()


def test_every_pick_is_logged_for_the_morning_digest(tmp_path):
    page = {"tweets": [row(str(n), author=f"Desk{n}") for n in range(1, 5)], "has_next_page": False}
    llm = picker(*[{"post_id": str(n), "importance": 4, "summary_he": f"ידיעה {n}", "analysis_he": ""}
                   for n in range(1, 5)])
    sent = []
    summary, _ = run(tmp_path, FakeReader(page), llm, sent)
    assert summary["sent"] == 2 and summary["held_back"] == 2                  # the budget: two a round
    log = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["day_log"]
    assert [r["id"] for r in log] == ["1", "2", "3", "4"] and sum(r["sent"] for r in log) == 2
    assert log[0]["summary_he"] == "ידיעה 1" and log[0]["importance"] == 4 and log[0]["url"].endswith("/1")


def test_the_updates_rated_2_are_kept_for_the_digest_but_never_sent(tmp_path):
    page = {"tweets": [row("1"), row("2", author="Desk2")], "has_next_page": False}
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
    run(tmp_path, FakeReader({"tweets": [first], "has_next_page": False}), _deduper(shown), sent,
        accounts=("DeskOne", "DeskTwo"))
    assert len(sent) == 1
    later = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)                       # three hours on
    summary, _ = run(tmp_path, FakeReader({"tweets": [again], "has_next_page": False}), _deduper(shown), sent,
                     accounts=("DeskOne", "DeskTwo"), now=later)
    assert shown[-1] == [{"author": "DeskOne", "summary_he": "סיפור 161", "topic": "", "minutes_ago": 180}]
    assert summary["repeats"] == 1 and summary["sent"] == 0 and len(sent) == 1


def test_a_story_older_than_the_window_is_forgotten(tmp_path):
    stamp = int(NOW.timestamp())
    (tmp_path / "state.json").write_text(json.dumps({"sent_recent": [
        {"at": stamp - xnews.SENT_WINDOW_S - 60, "author": "Old", "summary_he": "ישן"},
        {"at": stamp - xnews.SENT_WINDOW_S + 60, "author": "Kept", "summary_he": "עדיין"}]}), encoding="utf-8")
    shown = []
    run(tmp_path, FakeReader({"tweets": [row("171")], "has_next_page": False}), _deduper(shown), [])
    assert [r["author"] for r in shown[-1]] == ["Kept"]
    assert xnews.SENT_WINDOW_S >= 8 * 3600                     # a whole session, not two hours


def test_the_sent_list_is_capped_in_the_prompt_and_in_the_state(tmp_path):
    stamp = int(NOW.timestamp())
    rows = [{"at": stamp - 3600 + i, "author": f"Desk{i}", "summary_he": f"סיפור {i}"} for i in range(100)]
    (tmp_path / "state.json").write_text(json.dumps({"sent_recent": rows}), encoding="utf-8")
    shown = []
    run(tmp_path, FakeReader({"tweets": [row("181")], "has_next_page": False}), _deduper(shown), [])
    assert len(shown[-1]) == xnews.SENT_SHOWN_MAX and shown[-1][-1]["author"] == "Desk99"   # the newest
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert len(state["sent_recent"]) == xnews.SENT_RECENT_KEPT


def test_two_accounts_with_different_figures_are_one_story(tmp_path):
    # invented: the same remark, reported with different before/after odds
    page = {"tweets": [row("191", author="DeskOne", text="Hike odds fall to 55% from 80%"),
                       row("192", author="DeskTwo", text="Hike odds fall to 41% from 78%")], "has_next_page": False}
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
    run(tmp_path, FakeReader({"tweets": [row("201")], "has_next_page": False}), llm, sent)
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
                      created_at="", is_reply=False)
    pick_ = {"importance": 3, "summary_he": "Zentrica <Labs> מעלה תחזית", "analysis_he": "לראשונה מאז 2019",
             "image_he": "גרף ההכנסות"}
    text = xnews.item(post, pick_, with_image=True)
    assert text == ('\u200f🔵 <b>Zentrica &lt;Labs&gt; מעלה תחזית</b> '
                    '<a href="https://x.com/NewsDesk/status/1?a=1&amp;b=2">↗</a>\n'
                    '\u200f💡 לראשונה מאז 2019\n\u200f📊 גרף ההכנסות')
    assert all(line.startswith(xnews.RLM) for line in text.split("\n"))


def test_style_slips_are_counted_but_the_news_still_goes_out():
    posts = [xnews.to_post(row("161"))]
    llm = picker({"post_id": "161", "importance": 5, "summary_he": "ה-Fed השאיר את הריבית",
                  "analysis_he": "ה-swaps מתמחרים הורדה", "same_story_as": "", "repeat_of_sent": False})
    counts: dict[str, int] = {}
    picks, _ = xnews.triage(posts, llm, 3, counts=counts)
    assert len(picks) == 1 and counts["style_slips"] == 2


def test_within_one_importance_a_company_story_goes_first():
    posts = [xnews.to_post(row(str(i), author=f"Desk{i}")) for i in range(3)]
    macro = (posts[0], {"importance": 4, "summary_he": "מדד ה-CPI עלה", "analysis_he": "", "sources": []})
    company = (posts[1], {"importance": 4, "summary_he": "מניית ZQX זינקה", "analysis_he": "", "sources": []})
    big = (posts[2], {"importance": 5, "summary_he": "הפד הוריד ריבית", "analysis_he": "", "sources": []})
    sent, _, held = xnews.ration([macro, company, big], {"tokens": 2.0, "at": 0}, 0, "2026-01-05",
                                 max_per_round=4, daily_max=30)
    assert [k["summary_he"] for _, k in sent] == ["הפד הוריד ריבית", "מניית ZQX זינקה"] and held == 1
    assert xnews.names_company({"summary_he": "ISM ו-PCE"}) is False


# ------------------------------------------------- a picture for every story
def _post(post_id, photo=""):
    return xnews.Post(id=post_id, author="NewsDesk", text="t", url=f"https://x.com/NewsDesk/status/{post_id}",
                      created_at="", is_reply=False, photo=photo)


def _pick(summary="חדשה", importance=4):
    return {"importance": importance, "summary_he": summary, "analysis_he": "", "sources": []}


def test_a_lone_story_without_a_photo_goes_with_a_drawn_one():
    sent, pngs = [], []
    shown = xnews.deliver([(_post("201"), _pick())], sent.append, lambda u, c: None,
                          picture=lambda post, pick: b"PNG", send_png=lambda png, c: pngs.append((png, c)))
    assert shown == 1 and sent == [] and pngs[0][0] == b"PNG" and "status/201" in pngs[0][1]


def test_two_stories_go_as_one_album_with_the_whole_text_on_the_first_picture():
    albums = []
    picks = [(_post("202", photo="https://pbs.twimg.com/media/synthetic.jpg"), _pick("ראשונה")),
             (_post("203"), _pick("שנייה"))]
    shown = xnews.deliver(picks, lambda t: pytest.fail("no text"), lambda u, c: None,
                          picture=lambda post, pick: b"PNG", send_album=albums.append)
    (album,) = albums
    assert shown == 2 and album[0][0] == "https://pbs.twimg.com/media/synthetic.jpg" and album[1] == (b"PNG", "")
    assert "ראשונה" in album[0][1] and "שנייה" in album[0][1]


def test_an_album_whose_photo_telegram_refuses_goes_with_drawn_pictures():
    albums = []

    def album(shots):
        albums.append(shots)
        if any(isinstance(shot, str) for shot, _ in shots):
            raise ProviderError("Telegram sendMediaGroup: failed to get HTTP URL content")

    picks = [(_post("204", photo="https://pbs.twimg.com/media/synthetic.jpg"), _pick()), (_post("205"), _pick())]
    assert xnews.deliver(picks, lambda t: None, lambda u, c: None, picture=lambda post, pick: b"PNG",
                         send_album=album) == 2
    assert [shot for shot, _ in albums[-1]] == [b"PNG", b"PNG"]


def test_a_card_that_cannot_be_drawn_leaves_the_text():
    sent = []

    def broken(post, pick):
        raise ProviderError("no browser")

    assert xnews.deliver([(_post("206"), _pick())], sent.append, None, picture=broken,
                         send_png=lambda png, c: pytest.fail("no picture")) == 0
    assert len(sent) == 1 and "status/206" in sent[0]


def test_the_card_names_the_stock_the_story_names(tmp_path):
    bars = tmp_path / "bars"
    bars.mkdir()
    (bars / "NASDAQ_SYNT.parquet").write_bytes(b"")
    assert xnews.story_symbol({"summary_he": "דוח CPI חם, ו-SYNT קפצה"}, bars) == "NASDAQ:SYNT"
    assert xnews.story_symbol({"summary_he": "הפד: FOMC בלי שינוי"}, bars) is None


def test_the_card_page_holds_the_story_and_the_candles():
    from synth import from_knots
    from tascreen import news_card

    chart = news_card.stock_chart(from_knots([(0, 50), (40, 60), (80, 55)]), "NASDAQ:SYNT")
    page, width, height = news_card.render_html(headline="חדשה <חשובה>", why="כי", author="NewsDesk",
                                                importance=5, when="10:00 · 01/01", chart=chart)
    assert (width, height) == (1080, 608) and "חדשה &lt;חשובה&gt;" in page and "מבזק" in page
    assert page.count("<rect") == news_card.CHART_SESSIONS and "SYNT" in page


# --- a large company's results: the breakdown picture and the stock's move (invented data) ---

def _earnings_page():
    return {"tweets": [
        photo_row("301", url="https://pbs.twimg.com/media/meme.jpg"),
        {**photo_row("302", url="https://pbs.twimg.com/media/flow.jpg"), "author": {"userName": "FlowCharts"}},
        row("303", author="DeskTwo", text="$ZQX shares +6.2% after hours on the beat"),
    ], "has_next_page": False}


def _earnings_llm(answer, picks=None):
    def respond(system, user, schema):
        if "breakdown_post_id" in schema["properties"]:
            respond.listing = json.loads(user)
            return answer
        return {"picks": picks or []}
    return SyntheticLLM(respond), respond


def test_a_large_company_gets_the_breakdown_picture_and_a_stated_move():
    reader = FakeReader(_earnings_page())
    llm, seen = _earnings_llm({"breakdown_post_id": "302", "breakdown_he": "פירוק ההכנסות לפי מגזרים",
                               "move_pct": 6.2, "move_session": "after_hours", "move_post_id": "303"})
    pick_ = {"importance": 5, "summary_he": "זנטריקה (ZQX) עוקפת את התחזיות", "earnings_of": "ZQX"}
    post = xnews.to_post(row("300"))
    got = xnews.earnings_visuals([(post, pick_)], xnews.XSource(KEY, get=reader), llm,
                                 caps={"ZQX": 5e11}, min_cap=3e11, stamp=1_800_000_000,
                                 preferred=("FlowCharts",), fetch=lambda url: ("image/jpeg", b"x"))
    assert got == {"searched": 1, "read": 3, "calls": 1, "photos": 1, "moves": 1}
    assert reader.queries[0]["query"].startswith("$ZQX filter:images -filter:replies since_time:")
    assert seen.listing["posts"][0]["post_id"] == "302"                  # the trusted account first
    assert pick_["earnings_photo"] == "https://pbs.twimg.com/media/flow.jpg"
    assert pick_["move_he"] == "📈 מניית ZQX עולה ב-6.2% אחרי שעות המסחר"
    text = xnews.item(post, pick_, with_image=True)
    assert "📈 מניית ZQX" in text and "📊 פירוק ההכנסות" in text


def test_a_move_not_written_in_its_post_and_a_small_company_are_left_out():
    llm, _ = _earnings_llm({"breakdown_post_id": "301", "breakdown_he": "", "move_pct": -4.0,
                            "move_session": "after_hours", "move_post_id": "303"})
    pick_ = {"importance": 5, "summary_he": "x", "earnings_of": "ZQX"}
    got = xnews.earnings_visuals([(xnews.to_post(row("300")), pick_)], xnews.XSource(KEY, get=FakeReader(_earnings_page())),
                                 llm, caps={"ZQX": 5e11}, min_cap=3e11, stamp=1_800_000_000,
                                 fetch=lambda url: ("image/jpeg", b"x"))
    assert got["photos"] == 0 and got["moves"] == 0 and "move_he" not in pick_   # 4.0 is not in the text
    reader = FakeReader(_earnings_page())
    small = xnews.earnings_visuals([(xnews.to_post(row("300")), {**pick_, "earnings_of": "ZQX"})],
                                   xnews.XSource(KEY, get=reader), llm, caps={"ZQX": 2e11}, min_cap=3e11,
                                   stamp=1_800_000_000)
    assert small["searched"] == 0 and reader.queries == []


def test_the_run_sends_the_breakdown_picture_instead_of_the_posts_own(tmp_path):
    story = {"post_id": "11", "importance": 5, "summary_he": "זנטריקה (ZQX) עוקפת את התחזיות", "analysis_he": "",
             "same_story_as": "", "repeat_of_sent": False, "earnings_of": "zqx"}
    llm, _ = _earnings_llm({"breakdown_post_id": "302", "breakdown_he": "פירוק ההכנסות לפי מגזרים",
                            "move_pct": None, "move_session": "", "move_post_id": ""}, picks=[story])
    reader = FakeReader({"tweets": [photo_row("11")], "has_next_page": False}, _earnings_page())
    sent, photos = [], []
    summary, _ = run(tmp_path, reader, llm, sent, send_photo=lambda u, c: photos.append((u, c)),
                     market_caps={"ZQX": 5e11}, earnings_min_cap=3e11, fetch=lambda url: ("image/jpeg", b"x"))
    assert summary["earnings_photos"] == 1 and photos[0][0] == "https://pbs.twimg.com/media/flow.jpg"
    assert "פירוק ההכנסות" in photos[0][1]


def test_a_blocked_private_chat_does_not_stop_the_groups_news(tmp_path):
    from tascreen.errors import ProviderError

    def blocked(text):
        raise ProviderError("Telegram sendMessage: HTTP 403 Forbidden: bot was blocked by the user")

    llm = picker({"post_id": "11", "importance": 5, "summary_he": "חברת ZQX העלתה תחזית", "analysis_he": "",
                  "same_story_as": "", "repeat_of_sent": False, "earnings_of": ""},
                 {"post_id": "12", "importance": 3, "summary_he": "חברת ZQX במסיבת עיתונאים", "analysis_he": "",
                  "same_story_as": "", "repeat_of_sent": False, "earnings_of": ""})
    sent = []
    summary, _ = run(tmp_path, FakeReader({"tweets": [row("11", text="ZQX up"), row("12", text="ZQX event")],
                                           "has_next_page": False}), llm, sent,
                     holdings=["ZQX"], send_private=blocked)
    assert summary["sent"] == 1 and len(sent) == 1 and summary["private_error"] == "ProviderError"
    assert (tmp_path / "state.json").exists()                          # the round was saved


# ------------------------------------------------- one failed pass never stops the loop
def test_a_failed_read_is_counted_and_the_same_window_is_read_again(tmp_path):
    def down(path, params):
        raise ProviderError("X reader /twitter/tweet/advanced_search: HTTP 503")

    summary, _ = run(tmp_path, down, picker(), [])
    assert summary["read_error"] == "ProviderError" and summary["status"] == "ok"
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["since"] < int(NOW.timestamp())                           # the window is read again


def test_a_failed_claude_call_keeps_the_posts_for_the_next_try(tmp_path):
    def broken(system, user, schema):
        raise ProviderError("Claude Code returned an error (error_during_execution): x")

    summary, _ = run(tmp_path, FakeReader({"tweets": [row("302")], "has_next_page": False}),
                     SyntheticLLM(broken), [])
    assert summary["judge_error"] == "ProviderError" and summary["status"] == "claude failed"
    assert summary["waiting"] == 1


# --- the investor call's summary and the evening's reserve (invented data) ---

def _call_page():
    return {"tweets": [
        row("401", author="DeskOne", text="*ZQX CEO: DEMAND FOR OUR PLATFORM HAS NEVER BEEN STRONGER"),
        row("402", author="DeskTwo", text="$ZQX sees Q4 revenue of $1.32B to $1.35B, above estimates"),
        row("403", author="DeskTwo", text="$ZQX shares +8.5% after hours"),
    ], "has_next_page": False}


def test_the_call_summary_keeps_only_lines_whose_numbers_the_posts_give():
    answer = {"headline_he": "המנכ\"ל: הביקוש לפלטפורמה חזק מאי פעם",
              "guidance_he": "התחזית לרבעון הרביעי: הכנסות של 1.32 עד 1.35 מיליארד דולר",
              "points_he": ["ההכנסות מלקוחות ממשלתיים צמחו ב-40%", "החברה הוסיפה לקוחות חדשים"],
              "move_pct": 8.5, "move_session": "after_hours", "move_post_id": "403"}
    reader = FakeReader(_call_page())
    got = xnews.call_summary("ZQX", xnews.XSource(KEY, get=reader), SyntheticLLM(lambda s, u, sc: answer),
                             since=1_800_000_000)
    assert reader.queries[0]["query"] == "$ZQX -filter:replies since_time:1800000000"
    assert got["guidance_he"] and got["points_he"] == ["החברה הוסיפה לקוחות חדשים"]   # 40% is in no post
    assert got["move_he"] == "📈 מניית ZQX עולה ב-8.5% אחרי שעות המסחר"
    text = xnews.call_message(got)
    assert text.startswith("🎙️ <b>עיקרי שיחת המשקיעים · ZQX</b>") and "לא ייעוץ השקעות" in text
    empty = xnews.call_summary("ZQX", xnews.XSource(KEY, get=FakeReader(_call_page())),
                               SyntheticLLM(lambda s, u, sc: {**answer, "headline_he": ""}), since=1)
    assert empty is None


def test_a_reports_story_schedules_its_call_summary_two_hours_later(tmp_path):
    story = {"post_id": "11", "importance": 5, "summary_he": "זנטריקה (ZQX) עוקפת את התחזיות", "analysis_he": "",
             "same_story_as": "", "repeat_of_sent": False, "earnings_of": "zqx"}
    call = {"headline_he": "המנכ\"ל: הביקוש חזק מאי פעם", "guidance_he": "", "points_he": [],
            "move_pct": None, "move_session": "", "move_post_id": ""}

    def respond(system, user, schema):
        if "breakdown_post_id" in schema["properties"]:
            return {"breakdown_post_id": "", "breakdown_he": "", "move_pct": None, "move_session": "", "move_post_id": ""}
        if "headline_he" in schema["properties"]:
            return call
        return {"picks": [story]}

    sent = []
    kw = dict(send_photo=lambda u, c: None, market_caps={"ZQX": 5e11}, earnings_min_cap=2e11, call_after_s=7200)
    run(tmp_path, FakeReader({"tweets": [row("11")], "has_next_page": False}, _earnings_page()),
        SyntheticLLM(respond), sent, **kw)
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert [c["ticker"] for c in state["calls"]] == ["ZQX"]
    run(tmp_path, FakeReader(), SyntheticLLM(respond), sent, now=NOW.replace(hour=16), **kw)    # not yet
    assert not any("שיחת המשקיעים" in t for t in sent)
    summary, _ = run(tmp_path, FakeReader({"tweets": [], "has_next_page": False}, _call_page()),
                     SyntheticLLM(respond), sent, now=NOW.replace(hour=17, minute=5), **kw)
    assert summary["call_summaries"] == 1 and "שיחת המשקיעים" in sent[-1]
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["calls"] == []


def test_calls_are_kept_for_the_evening_before_the_close(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"llm": {"day": "2026-01-05", "calls": 50, "last": 0}}),
                                         encoding="utf-8")
    llm = picker({"post_id": "21", "importance": 5, "summary_he": "חדשה"})
    page = {"tweets": [row("21")], "has_next_page": False}
    summary, _ = run(tmp_path, FakeReader(page), llm, [], now=NOW.replace(hour=20, minute=30), llm_daily_cap=60,
                     llm_evening_reserve=15)                                                # 15:30 New York
    assert summary["status"] == "claude kept for the evening" and summary["judged"] == 0
    summary, _ = run(tmp_path, FakeReader(), llm, [], now=NOW.replace(hour=21, minute=30), llm_daily_cap=60,
                     llm_evening_reserve=15)                                                # 16:30 New York
    assert summary["judged"] == 1


# --- the night, one running story, and the bold headline (owner, 2026-11-14; invented data) ---

def _story(post_id, importance, topic="", headline=""):
    return {"post_id": post_id, "importance": importance, "summary_he": f"סיפור {post_id}", "analysis_he": "",
            "same_story_as": "", "repeat_of_sent": False, "earnings_of": "", "headline_he": headline,
            "topic": topic}


def test_at_night_only_the_dramatic_goes_out_one_a_round(tmp_path):
    night = datetime(2026, 1, 6, 0, 30, tzinfo=timezone.utc)                      # 02:30 in Israel
    page = {"tweets": [row("401"), row("402"), row("403")], "has_next_page": False}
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
    posts = [xnews.to_post(row(str(i))) for i in range(5)]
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
    posts = [xnews.to_post(row(str(i))) for i in range(6)]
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
    run(tmp_path, FakeReader({"tweets": [row("411")], "has_next_page": False}),
        picker(_story("411", 5, topic="ZQX CEO!", headline="מנכ\"ל זנטריקה מתפטר.")), sent)
    assert sent[0].startswith("‏🔴 <b>מנכ&quot;ל זנטריקה מתפטר</b>\n‏סיפור 411 <a href=")
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["sent_recent"][-1]["topic"] == ""                         # not a valid key: no topic


def test_the_reader_spaces_its_calls_and_tries_a_429_again(monkeypatch):
    """2026-11-22..23: the second search of a pass, right after the first, failed (the service's
    limit for a small balance), and the whole pass was lost."""
    import io
    import urllib.error
    import urllib.request

    answers = [urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None), b'{"tweets": []}', b'{"tweets": []}']
    opened = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(request, timeout):
        opened.append(request.full_url)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    now, waits = [100.0], []

    def sleep(seconds):
        waits.append(round(seconds, 1))
        now[0] += seconds

    source = xnews.XSource(KEY, sleep=sleep, clock=lambda: now[0])
    assert source._http("/twitter/tweet/advanced_search", {"query": "q"}) == {"tweets": []}
    assert source._http("/twitter/tweet/advanced_search", {"query": "q2"}) == {"tweets": []}
    assert len(opened) == 3 and waits == [6.0, 0.0, 5.5]      # the retry, then the spacing before the next
    # 2026-12-18: the service's short outage (503) is tried again too; a 404 is not
    answers[:] = [urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None),
                  urllib.error.HTTPError("u", 502, "Bad Gateway", {}, None), b'{"tweets": []}']
    assert source._http("/twitter/tweet/advanced_search", {"query": "q3"}) == {"tweets": []}
    answers[:] = [urllib.error.HTTPError("u", 404, "Not Found", {}, None)]
    with pytest.raises(ProviderError, match="HTTP 404"):
        source._http("/twitter/tweet/advanced_search", {"query": "q4"})
    answers[:] = [urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None)] * 3
    with pytest.raises(ProviderError, match="HTTP 503"):                   # three times: the pass fails
        source._http("/twitter/tweet/advanced_search", {"query": "q5"})

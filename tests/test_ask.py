"""A market question asked in Telegram (tascreen/ask.py): the watch's snapshot, the
explainer's answer and its checks, the reply and the daily limit. Synthetic values only."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from tascreen import ask
from tascreen.llm import SyntheticLLM
from tascreen.notify import Telegram

NOW = datetime(2026, 1, 8, 16, 40, tzinfo=timezone.utc)          # Thursday 11:40 in New York
TZ = "America/New_York"
NEWS = {"sent": [{"author": "A", "summary_he": "נתון אינפלציה גבוה", "minutes_ago": 30}],
        "posts": [{"author": "B", "time": "x", "text": "Stocks slide after a hot inflation print"}]}


def index(change):
    return {"close": 100.0, "change": change, "premarket_close": None, "premarket_change": None,
            "premarket_change_abs": None}


def snap(at=NOW - timedelta(minutes=5)):
    movers = [{"symbol": "NASDAQ:ZQX", "name": "Zentrica", "change_pct": -3.04},
              {"symbol": "NYSE:QRT", "name": "Quartz", "change_pct": 7.5}]
    return ask.snapshot(at, "session", {"AMEX:SPY": index(-1.24), "NASDAQ:QQQ": index(-1.81)}, movers)


def llm(text, seen=None):
    def reply(system, user, schema):
        if seen is not None:
            seen.append(json.loads(user))
        return {"explanation_he": text, "cause_found": True}
    return SyntheticLLM(reply)


def test_the_snapshot_keeps_the_moves_and_the_biggest_movers_first(tmp_path):
    data = snap()
    assert data["indexes"] == {"SPY": -1.24, "QQQ": -1.81} and data["moment"] == "session"
    assert [m["symbol"] for m in data["movers"]] == ["QRT", "ZQX"] and data["movers"][1]["move_pct"] == -3.0
    path = tmp_path / "market" / ask.SNAPSHOT_FILE
    ask.save_snapshot(path, data)
    assert json.loads(path.read_text(encoding="utf-8")) == data
    got = ask.read_snapshot(token="key", get=lambda url, headers: path.read_bytes()
                            if url.endswith("data/market/latest.json?ref=main") and "key" in headers["Authorization"]
                            else None)
    assert got == data
    assert ask.read_snapshot(token="") == {} and ask.read_snapshot(token="k", get=lambda u, h: b"oops") == {}


def test_a_question_is_answered_as_a_reply_with_the_moves_seen():
    sent, seen = [], []
    status = ask.handle(" @ta_screener_alert_bot  למה השוק יורד?\n", now=NOW, market_tz=TZ, send=sent.append,
                        make_llm=lambda: llm("מדד נאסד\"ק יורד ב-1.81% אחרי נתון אינפלציה גבוה.", seen),
                        snap=snap(), news=NEWS, asked_today=1)
    assert status == "answered"
    facts = seen[0]
    assert facts["moment"] == "question" and facts["question"] == "למה השוק יורד?"
    assert facts["now_new_york"] == "Thursday 11:40" and facts["indexes_seen_at_new_york"] == "Thursday 11:35"
    assert facts["indexes"] == {"SPY": -1.24, "QQQ": -1.81} and facts["sent_news"] == NEWS["sent"]
    assert sent == ["🧭 מדד נאסד\"ק יורד ב-1.81% אחרי נתון אינפלציה גבוה.\n📈 SPY -1.2% · QQQ -1.8% (11:35 ניו יורק)"]


def test_an_answer_that_breaks_a_rule_is_not_sent():
    for text in ("מדד נאסד\"ק יורד ב-4.7% היום.",                 # a number not in the input
                 "הייתי קונה עכשיו, ממליץ לקנות.", ""):             # advice, or nothing
        sent = []
        status = ask.handle("למה השוק יורד?", now=NOW, market_tz=TZ, send=sent.append,
                            make_llm=lambda: llm(text), snap=snap(), news=NEWS, asked_today=1)
        assert status == "no answer" and sent == ["🧭 " + ask.NO_ANSWER], text


def test_without_a_snapshot_the_question_is_answered_from_the_news_alone():
    seen, sent = [], []
    assert ask.handle("למה השוק יורד?", now=NOW, market_tz=TZ, send=sent.append,
                      make_llm=lambda: llm("השוק יורד אחרי נתון אינפלציה גבוה.", seen),
                      snap={}, news=NEWS, asked_today=None) == "answered"
    assert seen[0]["indexes"] == {} and "indexes_seen_at_new_york" not in seen[0]
    assert sent == ["🧭 השוק יורד אחרי נתון אינפלציה גבוה."]                # no index line


def test_the_daily_limit_and_an_empty_question():
    sent = []
    called = []
    assert ask.handle("למה השוק יורד?", now=NOW, market_tz=TZ, send=sent.append,
                      make_llm=lambda: called.append(1), snap=snap(), news=NEWS,
                      asked_today=11, daily_limit=10) == "daily limit"
    assert not called and "10" in sent[0]
    assert ask.handle(" @ta_screener_alert_bot ", now=NOW, market_tz=TZ, send=sent.append,
                      make_llm=lambda: called.append(1), snap={}, news=NEWS, asked_today=0) == "empty question"
    since = []
    assert ask.runs_today(NOW, lambda wf, at: since.append((wf, at)) or [{}, {}]) == 2
    assert since == [("ask.yml", datetime(2026, 1, 8, tzinfo=timezone.utc))]
    assert ask.runs_today(NOW, lambda wf, at: None) is None


def test_the_watch_pushes_its_snapshot_at_most_every_15_minutes():
    assert ask.due_push(None, NOW)
    assert not ask.due_push(NOW - timedelta(minutes=14), NOW)
    assert ask.due_push(NOW - timedelta(minutes=15), NOW)


def test_a_reply_goes_with_the_first_part_only():
    calls = []
    bot = Telegram("123456:" + "x" * 30, "-555", post=lambda m, p: calls.append((m, p)) or {"ok": True, "result": {}})
    bot.send("שורה\n" * 2000, reply_to=77)
    assert len(calls) >= 2
    assert json.loads(calls[0][1]["reply_parameters"]) == {"message_id": 77, "allow_sending_without_reply": True}
    assert all("reply_parameters" not in p for _, p in calls[1:])
    calls.clear()
    bot.send("שלום")
    assert "reply_parameters" not in calls[0][1]


def test_ci_ask_answers_in_the_chat_it_was_asked_in(tmp_path, monkeypatch, capsys):
    import run
    from tascreen import explain
    from tascreen.config import Settings

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "x" * 30)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("TELEGRAM_GROUP_ID", "-555")
    got = []

    def handle(question, **kw):
        kw["send"]("תשובה")
        got.append((question, kw["asked_today"], kw["daily_limit"]))
        return "answered"

    sent = []
    monkeypatch.setattr(ask, "handle", handle)
    monkeypatch.setattr(ask, "read_snapshot", lambda: {})
    monkeypatch.setattr(explain, "recent_news", lambda now, hours: {"sent": [], "posts": []})
    monkeypatch.setattr(ask, "runs_today", lambda now, runs_since: 3)
    monkeypatch.setattr(Telegram, "send", lambda self, text, **kw: sent.append((self.chat_id, kw.get("reply_to"))))
    settings = Settings(root=tmp_path)
    assert run.ci_ask(settings, "למה השוק יורד?", 10, "-555", "77") == 0
    assert run.ci_ask(settings, "למה השוק יורד?", 10, "-999", "") == 0          # an unknown chat: the group
    assert run.ci_ask(settings, "למה השוק יורד?", 10, "42", "x") == 0
    assert sent == [("-555", 77), ("-555", None), ("42", None)]
    assert got[0] == ("למה השוק יורד?", 3, 10)
    out = capsys.readouterr().out
    assert out.count("ask: answered") == 3 and "השוק" not in out                # never the question

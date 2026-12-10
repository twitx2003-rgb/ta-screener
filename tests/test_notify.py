"""Telegram messages to the owner: the bot client (a fake API) and the run summaries."""
from __future__ import annotations

import pytest

from tascreen.errors import ProviderError
from tascreen.notify import Telegram, alert_message, redact, run_message

TOKEN = "123456789:AAH-fake-token-for-tests-only_xyz"


class FakeApi:
    def __init__(self, updates=(), ok=True):
        self.updates, self.ok, self.sent = list(updates), ok, []

    def __call__(self, method, params):
        if not self.ok:
            return {"ok": False, "description": f"Unauthorized for {TOKEN}"}
        if method == "getMe":
            return {"ok": True, "result": {"username": "ta_alerts_bot"}}
        if method == "getUpdates":
            return {"ok": True, "result": self.updates}
        if method == "sendMessage":
            self.sent.append(params)
            return {"ok": True, "result": {}}
        raise AssertionError(method)


def test_the_owner_chat_is_found_and_messaged():
    api = FakeApi(updates=[{"message": {"chat": {"id": -5, "type": "group"}}},
                           {"message": {"chat": {"id": 4242, "type": "private"}}}])
    bot = Telegram(TOKEN, post=api)
    assert bot.bot_name() == "ta_alerts_bot"
    bot.chat_id = bot.find_private_chat(wait_s=0)
    bot.send("שלום")
    assert bot.chat_id == 4242 and api.sent == [{"chat_id": 4242, "text": "שלום",
                                                  "disable_web_page_preview": "true"}]
    assert Telegram(TOKEN, post=FakeApi()).find_private_chat(wait_s=0, sleep=lambda s: None) is None


def test_errors_never_carry_the_token():
    with pytest.raises(ProviderError) as info:
        Telegram(TOKEN, post=FakeApi(ok=False)).bot_name()
    assert TOKEN not in str(info.value) and "<token>" in str(info.value)
    assert redact(f"https://api.telegram.org/bot{TOKEN}/sendMessage") == \
        "https://api.telegram.org/bot<token>/sendMessage"


def test_run_messages():
    done = {"session": "2026-09-23", "due": True, "complete": True,
            "scan": {"symbols_scanned": 2352, "detections": 2600}}
    text = run_message(done, "success")
    assert text.startswith("✅ העדכון היומי ל-23/09/2026 הושלם.")
    assert "2352 מניות" in text
    partial = {"session": "2026-09-23", "due": True, "complete": False,
               "bars": {"updated": 2000, "deferred": 300, "failed": 52}}
    assert "חסרות 352 מניות" in run_message(partial, "success")
    assert run_message({"session": "2026-09-23", "due": False}, "success") is None
    assert run_message({}, "failure", run_url="https://github.com/x/runs/1").startswith("❌")
    failed = run_message({"session": "2026-09-23", "due": True, "update_error": "ProviderError"},
                         "failure", run_url="https://github.com/x/runs/1")
    assert "ProviderError" in failed and "https://github.com/x/runs/1" in failed


def test_a_photo_by_address():
    calls = []
    bot = Telegram(TOKEN, 7, post=lambda method, params: calls.append((method, params)) or {"ok": True})
    bot.send_photo_url("https://pbs.twimg.com/media/synthetic.jpg", "<b>x</b>", html=True)
    assert calls == [("sendPhoto", {"chat_id": 7, "photo": "https://pbs.twimg.com/media/synthetic.jpg",
                                    "caption": "\u200f<b>x</b>", "parse_mode": "HTML"})]


def test_every_line_is_right_aligned():
    from tascreen.notify import RLM, caption, rtl

    text = "🔴 <b>NewsDesk</b>: חדשה\nשורה בעברית\n\nNVDA +5%"
    assert rtl(text) == f"{RLM}🔴 <b>NewsDesk</b>: חדשה\nשורה בעברית\n\n{RLM}NVDA +5%"
    assert rtl(rtl(text)) == rtl(text)
    assert caption("x" * 1024) == "x" * 1024                      # no room: left as it was
    calls = []
    bot = Telegram(TOKEN, 7, post=lambda method, params: calls.append(params) or {"ok": True})
    bot.send("NVDA עלתה")
    assert calls[0]["text"] == RLM + "NVDA עלתה"


def test_a_message_over_telegrams_limit_goes_as_several():
    """2026-11-20: the setups list's changes were "message is too long" and the nightly run died."""
    from tascreen.notify import split_message

    paragraphs = [f"<b>Zentrica {n}</b>\nline one of {n}\nline two of {n}" for n in range(400)]
    text = "\n\n".join(paragraphs)
    parts = split_message(text, limit=1000)
    assert len(parts) > 1 and all(len(p) <= 1000 for p in parts)
    assert "\n\n".join(parts) == text                       # nothing lost, cut between paragraphs
    assert all(p.count("<b>") == p.count("</b>") for p in parts)
    assert split_message("short") == ["short"]
    long_line = "x" * 2500
    assert [len(p) for p in split_message(long_line, limit=1000)] == [1000, 1000, 500]


def test_alert_message_names_what_broke_and_links_the_run():
    text = alert_message("חדשות הטוויטר", "https://github.com/x/actions/runs/1")
    assert text.startswith("⚠️") and "חדשות הטוויטר" in text and text.endswith("runs/1")
    assert "ריצה" in alert_message("  ")

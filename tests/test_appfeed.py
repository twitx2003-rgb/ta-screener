"""The app's messages (tascreen/appfeed.py), over a GitHub made of dictionaries."""
from __future__ import annotations

import base64
import json
from datetime import date, datetime, timezone

import pytest

from tascreen import appfeed, notify
from tascreen.appfeed import Branch, Feed, headline, item

NOON = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)


class GitHub:
    """Just enough of the git data API: blobs, trees, commits and one ref."""

    def __init__(self):
        self.objects: dict[str, object] = {}
        self.ref: str | None = None
        self.before_move = []                      # called once each, before a ref moves: another run

    def put(self, thing) -> str:
        sha = f"{len(self.objects):040x}"
        self.objects[sha] = thing
        return sha

    def files(self, commit=None) -> dict[str, bytes]:
        commit = commit or self.ref
        return {} if commit is None else {p: self.objects[s] for p, s in self.objects[self.objects[commit]["tree"]].items()}

    def __call__(self, method, url, token, body=None, accept=""):
        path = url.split("ta-screener-state/")[1]
        answer = lambda status, data=None: (status, json.dumps(data or {}).encode())  # noqa: E731
        if path == "git/blobs":
            return answer(201, {"sha": self.put(base64.b64decode(body["content"]))})
        if path == "git/trees":
            base = dict(self.objects[body["base_tree"]]) if "base_tree" in body else {}
            return answer(201, {"sha": self.put({**base, **{e["path"]: e["sha"] for e in body["tree"]}})})
        if path == "git/commits":
            return answer(201, {"sha": self.put({"tree": body["tree"], "parents": body["parents"]})})
        if path.startswith("git/commits/"):
            return answer(200, {"tree": {"sha": self.objects[path.rsplit("/", 1)[1]]["tree"]}})
        if path.startswith("git/trees/"):
            tree = self.objects[path.split("/")[2].split("?")[0]]
            return answer(200, {"tree": [{"path": p, "mode": "100644", "type": "blob", "sha": s} for p, s in tree.items()]})
        if path.startswith("git/ref/"):
            return answer(404) if self.ref is None else answer(200, {"object": {"sha": self.ref}})
        if path.startswith("git/refs"):
            if self.before_move:
                self.before_move.pop(0)()
            commit = self.objects[body["sha"]]
            if method == "POST" and self.ref is not None or method == "PATCH" and not body["force"] and commit["parents"] != [self.ref]:
                return answer(422)
            self.ref = body["sha"]
            return answer(200)
        if path.startswith("contents/"):
            name, at = path[len("contents/"):].split("?ref=")
            found = self.files(at).get(name)
            return (404, b"") if found is None else (200, found)
        raise AssertionError(path)


@pytest.fixture
def github():
    return GitHub()


def feed(github, rung=None, now=lambda: NOON):
    return Feed(Branch("t", request=github, sleep=lambda s: None), "secret", notify=(rung.append if rung is not None else lambda x: None), now=now)


def test_a_message_and_its_picture_land_in_the_day(github):
    rung = []
    f = feed(github, rung)
    f.add("opp", "<b>one</b>", [b"png"], is_html=True)
    f.add("news", "🔴 two & more", ["https://cdn.bsky.app/x"])
    items = json.loads(github.files()["feed/2026-12-29.json"])
    assert [x["kind"] for x in items] == ["opp", "news"] and items[1]["html"] == "🔴 two &amp; more" and items[1]["level"] == 3
    assert github.files()[items[0]["images"][0]] == b"png" and items[1]["images"] == ["https://cdn.bsky.app/x"]
    assert [x["id"] for x in rung] == [x["id"] for x in items]


def test_two_runs_at_once_lose_nothing(github):
    first, second = feed(github), feed(github)
    first.add("live", "a")
    github.before_move.append(lambda: second.add("news", "b"))
    first.add("live", "c")
    assert [x["html"] for x in json.loads(github.files()["feed/2026-12-29.json"])] == ["a", "b", "c"]


def test_the_day_is_israels(github):
    feed(github, now=lambda: datetime(2026, 12, 29, 22, 30, tzinfo=timezone.utc)).add("evening", "x")
    assert "feed/2026-12-30.json" in github.files()


def test_a_failure_never_reaches_the_run(github):
    def down(*a, **k):
        return 500, b""

    rung = []
    assert Feed(Branch("t", request=down, sleep=lambda s: None), "s", notify=rung.append).add("live", "x") is None and not rung

    def broken(x):
        raise OSError

    assert Feed(Branch("t", request=github, sleep=lambda s: None), "s", notify=broken).add("live", "x")["html"] == "x"


def test_old_days_are_pruned_and_the_history_with_them(github):
    f = feed(github, now=lambda: datetime(2026, 9, 1, 12, tzinfo=timezone.utc))
    f.add("live", "old", [b"old"])
    feed(github).add("live", "new")
    f.branch.write({"settings.json": b"{}"})
    assert f.branch.prune(date(2026, 12, 29)) == 2
    assert sorted(github.files()) == ["feed/2026-12-29.json", "settings.json"] and github.objects[github.ref]["parents"] == []
    assert f.branch.prune(date(2026, 12, 29)) == 0


def test_a_live_crossing_rings_with_the_stock_first():
    text = '<b>⚡ פריצה תוך כדי מסחר · 10:06 שעון ניו יורק</b>\n<a href="https://x">NVLT</a> · Novalight · קו 10.00\n<i>לא סופי</i>'
    assert headline(text) == ("⚡ NVLT · Novalight · קו 10.00", "לא סופי")
    assert headline("<b>⚡ x</b>\nלא סופי\n\n1. AB.C · Name")[0] == "⚡ AB.C · Name"
    assert headline("🎯 <b>a &amp; b</b>\nrest") == ("🎯 a & b", "rest") and headline("")[0]


def test_an_item_marks_what_the_app_needs():
    x = item("odd", "\u200fa<b", [], NOON, is_html=False, private=True, push=False)
    assert x["kind"] == "system" and x["html"] == "a&lt;b" and x["private"] and x["silent"] and x["id"].startswith("20261229-")


# ------------------------------------------------------------------ the bot's messages
class Seen:
    def __init__(self):
        self.items = []

    def add(self, kind, text, images=(), *, is_html=False, private=False, push=True):
        self.items.append((kind, text, len(images), private, push))
        return {"id": "x"}


def _bot(cls=notify.Telegram):
    seen, sent = Seen(), []
    ok = {"ok": True, "result": {"message_id": 1}}
    return cls("t", "1", post=lambda m, p: sent.append(m) or ok, upload=lambda m, p, f: sent.append(m) or ok, app=seen), seen, sent


def test_what_telegram_takes_goes_to_the_app_and_a_report_rings_once():
    bot, seen, sent = _bot()
    notify.tag(bot, "opp").send("list", html=True)
    bot.send_album([(b"a", "one"), (b"b", "two")])
    notify.tag(bot, "news").send("n1")
    bot.send("n2")
    assert seen.items == [("opp", "list", 0, False, True), ("opp", "one\n\ntwo", 2, False, False), ("news", "n1", 0, False, True), ("news", "n2", 0, False, True)]
    assert len(sent) == 4


def test_the_private_chat_is_marked_private():
    bot, seen, _ = _bot(notify.PrivateChat)
    notify.tag(bot, "lists").send("x")
    assert seen.items == [("lists", "x", 0, True, True)]


def test_an_answer_to_the_app_goes_to_no_chat(monkeypatch):
    monkeypatch.setenv("TELEGRAM_GROUP_ID", "-5")
    bot, seen, sent = _bot()
    answer = notify.answering(bot, "app")
    answer.send("a")
    answer.send_photo(b"p", "c")
    assert sent == [] and [x[0] for x in seen.items] == ["analysis", "analysis"]
    bot.app = None                                 # the feed is off: still no chat
    notify.answering(bot, "app").send("a")
    assert sent == []
    group = notify.answering(bot, "-5")
    group.app = seen
    group.send("g")
    assert group.chat_id == "-5" and sent == ["sendMessage"] and seen.items[-1][-1] is False


def test_only_a_runner_with_the_switch_has_a_feed(monkeypatch):
    assert appfeed.from_environment() is None
    monkeypatch.setenv("STATE_REPO_TOKEN", "a")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "b")
    assert appfeed.from_environment() is None
    monkeypatch.setenv("APP_FEED", "1")
    assert appfeed.from_environment() is not None

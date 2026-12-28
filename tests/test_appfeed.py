"""The app's messages (tascreen/appfeed.py), over a GitHub made of dictionaries."""
from __future__ import annotations

import base64
import json
from datetime import date, datetime, timezone

import pytest

from tascreen import appfeed, notify
from tascreen.appfeed import Branch, Feed, headline, item
from tascreen.errors import ProviderError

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


def test_nothing_goes_to_telegram_by_itself(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("TELEGRAM_OWNER_GROUP_ID", "-5")
    monkeypatch.setattr(notify.Telegram, "_request", lambda *a: pytest.fail("Telegram was called"))
    _, seen, _ = _bot()
    monkeypatch.setattr(appfeed, "from_environment", lambda: seen)
    notify.tag(notify.from_environment(), "news").send_photo_url("https://cdn.bsky.app/p", "n")
    notify.tag(notify.owner_from_environment(), "lists").send("x")
    assert seen.items == [("news", "n", 1, False, True), ("lists", "x", 0, True, True)]
    # and every workflow that sends has the app's feed
    from pathlib import Path

    for path in (Path(__file__).parents[1] / ".github" / "workflows").glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        if any(f"--{x}" in text for x in ("ci-alert", "ci-notify", "xnews", "ci-live")):
            assert 'APP_FEED: "1"' in text and "STATE_REPO_TOKEN" in text, path.name


def test_an_answer_to_the_app_goes_to_no_chat(monkeypatch):
    monkeypatch.setenv("TELEGRAM_OWNER_GROUP_ID", "-5")
    bot, seen, sent = _bot()
    answer = notify.answering(bot, "app")
    answer.send("a")
    answer.send_photo(b"p", "c")
    assert sent == [] and [x[0] for x in seen.items] == ["analysis", "analysis"]
    bot.app = None                                 # the feed is off: still no chat
    notify.answering(bot, "app").send("a")
    assert sent == []
    bot.app = seen
    monkeypatch.setattr(notify.Telegram, "_http", lambda self, method, params: sent.append(method) or {"ok": True, "result": {}})
    group = notify.answering(bot, "-5")
    group.send("g")
    assert group.chat_id == "-5" and sent == ["sendMessage"] and seen.items[-1][-1] is False


def test_what_only_the_app_gets_is_not_lost_quietly():
    class Broken:
        def add(self, *a, **k):
            return None

    with pytest.raises(ProviderError):
        notify.AppOnly("1:x", Broken()).send("a")               # not recorded as sent: tried again
    chat = notify.Telegram("1:x", "5", post=lambda m, p: {"ok": True, "result": {}}, app=Broken())
    chat.send("a")                                              # the chat has it


def test_only_a_runner_with_the_switch_has_a_feed(monkeypatch):
    assert appfeed.from_environment() is None
    monkeypatch.setenv("STATE_REPO_TOKEN", "a")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "b")
    assert appfeed.from_environment() is None
    monkeypatch.setenv("APP_FEED", "1")
    assert appfeed.from_environment() is not None


def test_the_news_desks_picks_fill_the_days_once(github):
    from tascreen import xnews

    f, at = feed(github), int(NOON.timestamp())
    row = {"id": "1", "author": "a", "url": "https://bsky.app/a?x=1&y=2", "importance": 3, "summary_he": "one", "analysis_he": "", "headline_he": "h"}
    told = {**row, "url": "https://bsky.app/b", "importance": 4}
    f.add("news", xnews.item(xnews.Post("2", "b", "", told["url"], ""), told), is_html=True)
    state = {"day_log": [{**told, "at": at - 5}, {**row, "at": at - 3600, "picture": "https://cdn.bsky.app/p"}, {**row, "at": at - 40 * 3600, "url": "https://bsky.app/c"},
                         {**row, "at": at, "importance": 2, "url": "https://bsky.app/d"}, {**row, "at": at - 99 * 3600, "url": "https://bsky.app/e"}, "x"]}
    stories = xnews.for_app(state, at - 96 * 3600)
    assert len(stories) == 3 and f.fill(stories) == 2 and f.fill(stories) == 0 and f.fill([]) == 0
    today, before = (json.loads(github.files()[f"feed/2026-12-{d}.json"]) for d in ("29", "27"))
    assert [x["level"] for x in today] == [1, 2] and today[0]["silent"] and today[0]["images"] == ["https://cdn.bsky.app/p"] and len(before) == 1        # by their time


def test_logos(github):
    import io

    from PIL import Image

    from tascreen.errors import ProviderError
    from tascreen.market import logos

    def png(back, mark=None, size=(200, 100)):
        picture = Image.new("RGBA", size, back)
        if mark:
            picture.paste(mark, (60, 30, 140, 70))
        out = io.BytesIO()
        picture.save(out, "PNG")
        return out.getvalue()

    look = lambda raw, xy: Image.open(io.BytesIO(logos.tile(raw))).convert("RGB").getpixel(xy)  # noqa: E731
    assert look(png((0, 0, 0, 0), (200, 0, 0, 255)), (1, 1)) == (255, 255, 255)                  # behind a transparent one: white
    assert look(png((0, 0, 0, 0), (255, 255, 255, 255)), (1, 1)) == (15, 15, 15)                 # ...a white mark: dark
    assert look(png((0, 0, 200, 255), (255, 255, 255, 255)), (1, 1)) == (0, 0, 200)              # its own colour to the edges
    assert look(png((0, 0, 0, 0), (200, 0, 0, 255)), (64, 64)) == (200, 0, 0)
    assert logos.tile(png((0, 0, 0, 0))) is None and logos.tile(png((9, 9, 9, 255))) is None
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" fill="#00c800"/></svg>'
    assert look(svg, (64, 64)) == (0, 200, 0)

    asked = []

    def address(ticker):
        asked.append(ticker)
        return "" if ticker == "FUND" else f"https://x/{ticker}"

    def get(url):
        if url.endswith("BAD"):
            raise ProviderError("x")
        return b"not a picture" if url.endswith("ODD") else svg

    branch = Branch("t", request=github, sleep=lambda s: None)
    run = lambda day, most=9: logos.refresh(branch, ["A", "FUND", "BAD", "ODD", "A", "B"], address, most=most, today=date(2026, 12, day), get=get)  # noqa: E731
    assert run(27, 1)["new"] == 1 and asked == ["A"]
    assert run(27) == {"known": 1, "asked": 4, "new": 1, "none": 1, "failed": 2}
    index = json.loads(github.files()["logos.json"])
    assert index["FUND"] == "" and index["A"] == index["B"] and f"logos/{index['A']}.png" in github.files()
    asked.clear()
    run(28)
    assert asked == ["BAD", "ODD"]
    asked.clear()
    run(1)
    assert asked == ["FUND", "BAD", "ODD"]                                                       # the month's first day


def test_a_logo_with_an_odd_address_does_not_stop_the_rest(monkeypatch):
    """2026-12-27: one address with a space stopped the first run, and no logo came after it."""
    import http.client
    import io

    from tascreen.errors import ProviderError
    from tascreen.market import logos

    asked = []
    monkeypatch.setattr(logos.urllib.request, "urlopen", lambda request, timeout: asked.append(request.full_url) or io.BytesIO(b"x"))
    assert logos._get("https://x.example/a b/\u05d0.png?v=1&w=%20") == b"x"
    assert asked == ["https://x.example/a%20b/%D7%90.png?v=1&w=%20"]

    def broken(request, timeout):
        raise http.client.InvalidURL("x")

    monkeypatch.setattr(logos.urllib.request, "urlopen", broken)
    with pytest.raises(ProviderError):
        logos._get("https://x.example/a.png")


def test_the_apps_news_says_when_there_is_no_news_state(tmp_path):
    import run
    from tascreen.config import Settings

    settings, got = Settings(root=tmp_path), []
    feed = type("F", (), {"fill": lambda self, stories: got.extend(stories) or len(stories)})()
    assert run._app_news(settings, feed) == "no state"
    path = settings.data_dir / "xnews" / "state.json"
    path.parent.mkdir(parents=True)
    now = int(datetime.now(timezone.utc).timestamp())
    path.write_text(json.dumps({"day_log": [{"at": now, "id": "1", "author": "a", "url": "https://x.example/1", "importance": 3,
                                             "summary_he": "s", "analysis_he": "", "headline_he": "h"}]}), encoding="utf-8")
    assert run._app_news(settings, feed) == 1 and got[0]["url"] == "https://x.example/1"

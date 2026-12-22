"""The news desk's free source, Bluesky (tascreen/bsky.py), and the read alert that is sent
once per outage. Synthetic posts only; never online."""
from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest

from tascreen import bsky, xnews
from tascreen.config import XNewsSettings
from tascreen.errors import ConfigError, ProviderError
from tascreen.llm import SyntheticLLM

NOW = datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def item(rkey, handle="newsdesk.example.com", text="Company A raises guidance", minutes_ago=5, embed=None,
         reply=False, repost=False):
    record = {"text": text, "createdAt": at(minutes_ago)}
    if reply:
        record["reply"] = {"parent": {}}
    post = {"uri": f"at://did:plc:abc/app.bsky.feed.post/{rkey}", "author": {"handle": handle},
            "record": record, "indexedAt": at(minutes_ago)}
    if embed is not None:
        post["embed"] = embed
    out = {"post": post}
    if repost:
        out["reason"] = {"$type": "app.bsky.feed.defs#reasonRepost"}
    return out


class Feeds:
    """getAuthorFeed: the pages per handle, one after another."""

    def __init__(self, pages: dict, broken=()):
        self.pages, self.broken, self.asked = {h: list(p) for h, p in pages.items()}, set(broken), []

    def __call__(self, url):
        assert url.startswith(bsky.API + "?")
        query = dict(urllib.parse.parse_qsl(url.split("?", 1)[1]))
        assert query["filter"] == "posts_no_replies" and query["limit"] == "100"
        self.asked.append(query)
        if query["actor"] in self.broken:
            raise ProviderError("Bluesky: HTTP 502")
        pages = self.pages.get(query["actor"]) or []
        return pages.pop(0) if pages else {"feed": []}


def test_a_post_with_a_link_card_a_picture_a_repost_and_a_reply():
    card = {"$type": "app.bsky.embed.external#view",
            "external": {"uri": "https://news.example.com/a", "title": "Company A lifts its forecast",
                         "description": "Shares jump"}}
    post = bsky.to_post(item("3la", text="Breaking: guidance up", embed=card))
    assert post.id == "bsky:newsdesk.example.com/3la" and post.author == "newsdesk.example.com"
    assert post.url == "https://news.example.com/a" and not post.photo
    assert post.text == "Breaking: guidance up\nCompany A lifts its forecast\nShares jump"
    images = {"$type": "app.bsky.embed.images#view",
              "images": [{"fullsize": "https://cdn.bsky.app/img/feed_fullsize/plain/x/y@jpeg"}]}
    pictured = bsky.to_post(item("3lb", embed=images))
    assert pictured.photo.startswith("https://cdn.bsky.app/")
    assert pictured.url == "https://bsky.app/profile/newsdesk.example.com/post/3lb"
    quoted = bsky.to_post(item("3lc", embed={"$type": "app.bsky.embed.recordWithMedia#view", "media": images}))
    assert quoted.photo == pictured.photo
    elsewhere = {"images": [{"fullsize": "https://evil.example.com/x.jpg"}]}
    assert bsky.to_post(item("3ld", embed=elsewhere)).photo == ""         # only Bluesky's own pictures
    assert bsky.to_post(item("3le", repost=True)) is None
    assert bsky.to_post(item("3lf", reply=True)) is None
    assert bsky.to_post(item("3lg", text="")) is None


def test_new_posts_since_a_time_oldest_first_and_paged():
    feeds = Feeds({"a.example.com": [{"feed": [item("3n2", "a.example.com", minutes_ago=2),
                                               item("3n1", "a.example.com", minutes_ago=8)], "cursor": "c1"},
                                     {"feed": [item("3n0", "a.example.com", minutes_ago=30)], "cursor": "c2"}],
                   "b.example.com": [{"feed": [item("3m1", "b.example.com", minutes_ago=4)]}]})
    source = bsky.BlueskySource(get=feeds)
    posts = source.new_posts(["a.example.com", "b.example.com"], int((NOW - timedelta(minutes=10)).timestamp()))
    assert [p.id.split("/")[-1] for p in posts] == ["3n1", "3m1", "3n2"]   # oldest first; 3n0 is too old
    assert source.calls == 3 and feeds.asked[1]["cursor"] == "c1"          # the second page stopped at old posts


def test_one_account_down_is_skipped_but_all_down_fails_the_pass():
    feeds = Feeds({"a.example.com": [{"feed": [item("3n1", "a.example.com")]}]}, broken={"b.example.com"})
    source = bsky.BlueskySource(get=feeds)
    since = int((NOW - timedelta(minutes=10)).timestamp())
    assert len(source.new_posts(["a.example.com", "b.example.com"], since)) == 1
    assert source.failed == ["b.example.com"]
    with pytest.raises(ProviderError, match="every account failed"):
        bsky.BlueskySource(get=Feeds({}, broken={"b.example.com"})).new_posts(["b.example.com"], since)
    with pytest.raises(ProviderError):
        bsky.BlueskySource().search_page("$ZQX")                           # no search on Bluesky


def test_the_settings_take_a_source_and_bluesky_handles():
    cfg = XNewsSettings(source="bluesky", bluesky_accounts=["Reuters.com", "@name.bsky.social", "reuters.com"])
    assert cfg.bluesky_accounts == ("reuters.com", "name.bsky.social")
    assert XNewsSettings().source == "bluesky"
    with pytest.raises(ConfigError):
        XNewsSettings(source="mastodon")
    with pytest.raises(ConfigError):
        XNewsSettings(bluesky_accounts=["not a handle"])


def test_a_news_round_reads_bluesky_and_sends_the_pick(tmp_path):
    feeds = Feeds({"newsdesk.example.com": [{"feed": [item("3n1", text="Company A raises guidance")]}]})
    llm = SyntheticLLM(lambda s, u, sc: {"picks": [{"post_id": "bsky:newsdesk.example.com/3n1", "importance": 5,
                                                     "summary_he": "חברה A העלתה תחזית"}]})
    sent = []
    summary = xnews.run_once(accounts=["newsdesk.example.com"], source=bsky.BlueskySource(get=feeds),
                             llm_factory=lambda: llm, send=sent.append, state_path=tmp_path / "state.json",
                             now=NOW, min_importance=4, daily_read_cap=1000, fetch=lambda url: None)
    assert summary["read"] == 1 and summary["sent"] == 1 and "read_error" not in summary
    assert "חברה A העלתה תחזית" in sent[0] and "bsky.app/profile/newsdesk.example.com/post/3n1" in sent[0]


def test_the_read_alert_goes_once_per_outage_across_runs(tmp_path):
    state = tmp_path / "state.json"

    def one(broken, minutes):
        feeds = Feeds({"a.example.com": [{"feed": []}]}, broken={"a.example.com"} if broken else set())
        return xnews.run_once(accounts=["a.example.com"], source=bsky.BlueskySource(get=feeds),
                              llm_factory=lambda: None, send=lambda text: None, state_path=state,
                              now=NOW + timedelta(minutes=minutes), min_importance=4, daily_read_cap=1000,
                              fetch=lambda url: None)

    alerts = [one(True, 10 * i).get("alert") for i in range(6)]          # six failed passes (two "runs")
    assert alerts == [None, None, "due", None, None, None]               # the group hears it once
    assert one(False, 70).get("alert") is None                            # a read works: the count starts over
    assert [one(True, 80 + 10 * i).get("alert") for i in range(3)] == [None, None, "due"]

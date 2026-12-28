"""When the workflows' keys expire (tascreen/keys.py)."""
from datetime import datetime, timedelta, timezone

from tascreen import keys

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)


def test_days_left_of_every_key_that_is_set():
    seen = []

    def get(url, token):
        seen.append(token)
        if url == keys.VERCEL:
            return 200, {}, {"token": {"expiresAt": datetime(2027, 1, 1, 12, tzinfo=timezone.utc).timestamp() * 1000}}
        return {"state": (200, {keys.HEADER: "2026-12-25 12:00:00 UTC"}, {}), "forever": (200, {}, {})}[token]

    env = {"STATE_REPO_TOKEN": " state\n", "GH_DISPATCH_TOKEN": "forever", "VERCEL_TOKEN": "v", "OTHER": "x"}
    assert keys.days_left(env, NOW, get) == {"STATE_REPO_TOKEN": 3, "GH_DISPATCH_TOKEN": "no end", "VERCEL_TOKEN": 10}
    assert seen == ["state", "forever", "v"] and keys.days_left({}, NOW, get) == {}


def test_a_refused_key_and_no_answer():
    def down(url, token):
        raise TimeoutError

    env = {"STATE_REPO_TOKEN": "a"}
    assert keys.days_left(env, NOW, lambda *a: (401, {}, None)) == {"STATE_REPO_TOKEN": "refused"}
    assert keys.days_left(env, NOW, down) == {"STATE_REPO_TOKEN": "unknown"}
    assert keys._day("2026-12-31 10:00:00 +0200").hour == 10


def _github(days):
    """GitHub answering that a key ends in `days` days ("refused": it does not know the key)."""
    def get(url, token):
        if days == "refused":
            return 401, {}, None
        return 200, {keys.HEADER: f"{NOW + timedelta(days=days):%Y-%m-%d %H:%M:%S} UTC"}, {}
    return get


def _nights(*days, env=None):
    record, told = {}, []
    for d in days:
        record, counts = keys.check(env or {"STATE_REPO_TOKEN": "synthetic"}, record, told.append, NOW, _github(d))
        assert set(counts) == {"checked", "told", "unsent", "unknown"}
    return record, told


def test_the_owner_hears_once_at_each_level_and_again_for_a_new_key():
    _, told = _nights(90, 31, 30, 29, 14, 13, 6, 3, 2, 1, 0)
    assert len(told) == 5 and "30 ימים" in told[0] and "14 ימים" in told[1] and "מחר" in told[4]
    assert all("STATE_REPO_TOKEN" in t and "synthetic" not in t for t in told)
    _, told = _nights(5, 365, 14)
    assert len(told) == 2


def test_a_refused_key_is_told_of_on_the_second_night_only():
    assert _nights("refused")[1] == [] and _nights("refused", 200, "refused")[1] == []
    _, told = _nights("refused", "refused", "refused")
    assert len(told) == 1 and "כבר לא עובד" in told[0]


def test_claudes_key_is_counted_a_year_from_when_it_was_first_seen():
    def at(record, token, day, told):
        return keys.check({keys.CLAUDE: token}, record, told.append, datetime(*day, tzinfo=timezone.utc), _github(1))[0]

    told = []
    record = at({}, "first", (2026, 12, 28), told)
    assert told == [] and "first" not in str(record)
    record = at(record, "first", (2027, 9, 11), told)
    assert len(told) == 1 and "13 ימים" in told[0]
    record = at(record, "second", (2027, 9, 12), told)
    record = at(record, "second", (2028, 8, 1), told)
    assert len(told) == 1 and record[keys.CLAUDE]["since"] == "2027-09-12"


def test_a_warning_that_did_not_go_is_tried_the_next_night():
    def refuse(text):
        raise OSError("no app")

    record, counts = keys.check({"STATE_REPO_TOKEN": "s"}, {}, refuse, NOW, _github(5))
    assert counts["unsent"] == 1
    told = []
    keys.check({"STATE_REPO_TOKEN": "s"}, record, told.append, NOW, _github(5))
    assert len(told) == 1

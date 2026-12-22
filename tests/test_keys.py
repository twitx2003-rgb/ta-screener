"""When the workflows' keys expire (tascreen/keys.py)."""
from datetime import datetime, timezone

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

from datetime import datetime

import run
from tascreen import deck_teaser


def test_the_teaser_has_the_headline_three_events_and_a_fresh_link():
    data = {"headline": "S&P <up>", "mood": {"label": "אופטימי"},
            "events": [{"title": f"e{i}"} for i in range(5)] + ["junk"]}
    text = deck_teaser.teaser(data, now=datetime(2026, 12, 13, 12, 5))
    assert "13.12" in text and "<b>S&amp;P &lt;up&gt;</b>" in text and "אופטימי" in text
    assert "• e2" in text and "• e3" not in text
    assert 'href="https://twitx2003-rgb.github.io/telegram-market-bot/deck/?d=2026-12-13"' in text


def test_the_teaser_goes_to_the_group_and_a_failure_prints_only_its_class(monkeypatch, capsys):
    sent = []

    class Bot:
        def send(self, text, html=False):
            sent.append((text, html))

    from tascreen import notify
    monkeypatch.setattr(notify, "from_environment", lambda: Bot())
    monkeypatch.setattr(deck_teaser, "fetch", lambda: {"headline": "secret-free headline"})
    assert run.deck_teaser() == 0 and sent and sent[0][1] is True
    assert capsys.readouterr().out.strip() == "deck-teaser: status=sent"

    def broken():
        raise ValueError("deck.json has no headline")
    monkeypatch.setattr(deck_teaser, "fetch", broken)
    assert run.deck_teaser() == 1
    assert capsys.readouterr().out.strip() == "deck-teaser: status=error ValueError"

"""The week's earnings calendar: when it is due, what it lists, and a failure told once a week.
Synthetic companies and numbers only (the repo is public)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from tascreen import earnings_week as ew

SUNDAY_10_IL = datetime(2026, 1, 4, 8, 0, tzinfo=timezone.utc)      # Sunday 10:00 in Israel
SUNDAY_20_IL = datetime(2026, 1, 4, 18, 0, tzinfo=timezone.utc)     # Sunday 20:00
MONDAY_10_IL = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)


def row(symbol, cap, when="bmo"):
    return {"symbol": symbol, "name": f"{symbol} Holdings Inc.", "cap": cap, "when": when}


def test_due_on_sunday_morning_once_a_week():
    assert ew.coming_monday(SUNDAY_10_IL) == date(2026, 1, 5)
    assert ew.due(SUNDAY_10_IL, {})
    assert not ew.due(SUNDAY_10_IL, {"week": "2026-01-05"})          # already sent
    assert not ew.due(SUNDAY_20_IL, {}) and not ew.due(MONDAY_10_IL, {})


def test_only_big_companies_the_largest_first():
    rows = [row("ZQA", 12e9), row("ZQB", 3e9), row("ZQC", 90e9),
            row("ZQD", 0.0)]
    assert [r["symbol"] for r in ew.biggest(rows)] == ["ZQC", "ZQA"]
    assert len(ew.biggest([row(f"Z{i:02d}", 20e9) for i in range(15)])) == ew.PER_DAY
    classes = [row("ZQE", 30e9), {**row("ZQE.B", 29e9), "name": "ZQE Holdings Inc."}]
    assert [r["symbol"] for r in ew.biggest(classes)] == ["ZQE"]       # one company, one line


def test_message_by_day_with_the_session_side():
    days = [(date(2026, 1, 5), [row("ZQA", 12e9)]), (date(2026, 1, 6), []),
            (date(2026, 1, 7), [row("ZQ<B", 12e9, "amc")])]
    text = ew.message(date(2026, 1, 5), days)
    assert "יום שני 05.01" in text and "לפני הפתיחה" in text and "אחרי הסגירה" in text
    assert "יום שלישי" not in text and "ZQ&lt;B" in text                # empty day skipped; escaped
    assert "לא מתוכננים" in ew.message(date(2026, 1, 5), [(date(2026, 1, 5), [])])


def test_run_sends_records_and_tells_a_failure_once(tmp_path):
    record = tmp_path / "earnings_week.json"
    sent = []
    out = ew.run(now=SUNDAY_10_IL, record_path=record, send=sent.append,
                 fetch=lambda d: [row("ZQA", 12e9)])
    assert out == {"status": "sent", "companies": 5} and len(sent) == 1
    assert json.loads(record.read_text())["week"] == "2026-01-05"
    assert ew.run(now=SUNDAY_10_IL, record_path=record, send=sent.append, fetch=None)["status"] == "not due"

    def broken(_day):
        raise ConnectionError("refused")

    other = tmp_path / "other.json"
    first = ew.run(now=SUNDAY_10_IL, record_path=other, send=sent.append, fetch=broken)
    again = ew.run(now=SUNDAY_10_IL, record_path=other, send=sent.append, fetch=broken)
    assert first == {"status": "error", "error": "ConnectionError"} and again["status"] == "retrying"
    assert len(sent) == 1                                                # nothing more went out
    ok = ew.run(now=SUNDAY_10_IL, record_path=other, send=sent.append,
                fetch=lambda d: [])                                      # a later pass succeeds
    assert ok["status"] == "sent" and len(sent) == 2


def test_the_days_reports_of_the_followed_companies():
    import pandas as pd

    class Calendar:
        def reports(self, day):
            return [{"ticker": "ZQA", "when": "amc"}, {"ticker": "NOTOURS", "when": "bmo"}, {"ticker": "ZQ.B", "when": ""}]

    universe = pd.DataFrame({"symbol": ["NYSE:ZQA", "NYSE:ZQ.B", "NYSE:NOCAP"], "description": ["Zqa Inc", None, "No Cap"],
                             "market_cap": [12e9, 30e9, float("nan")]})
    rows = ew.day_rows(Calendar(), universe)(date(2026, 1, 5))
    assert rows == [{"symbol": "ZQA", "name": "Zqa Inc", "cap": 12e9, "when": "amc"},
                    {"symbol": "ZQ.B", "name": "", "cap": 30e9, "when": ""}]
    assert "ZQ.B" in ew.message(date(2026, 1, 5), [(date(2026, 1, 5), ew.biggest(rows))])


def test_the_command_reads_the_calendar_only_when_due(tmp_path, monkeypatch, capsys):
    import pandas as pd

    import run
    import tascreen.notify
    from tascreen.config import Settings
    from tascreen.market import companies
    from tascreen.store import Store

    sent, asked = [], []

    class Bot:
        def send(self, text, html=False):
            sent.append(text)

    universe = pd.DataFrame({"symbol": ["NYSE:ZQA"], "description": ["Zqa Inc"], "market_cap": [12e9]})
    monkeypatch.setattr(tascreen.notify, "from_environment", Bot)
    monkeypatch.setattr(Store, "latest_universe", lambda self: (date(2026, 1, 2), universe))
    monkeypatch.setattr(companies.Finnhub, "reports", lambda self, day: asked.append(day) or [{"ticker": "ZQA", "when": "bmo"}])
    monkeypatch.setenv("FINNHUB_API_KEY", "K")
    settings = Settings(root=tmp_path)
    assert run.earnings_week(settings, force=True) == 0 and len(asked) == 5
    assert "ZQA" in sent[0] and "status=sent, companies=5" in capsys.readouterr().out
    monkeypatch.delenv("FINNHUB_API_KEY")
    assert run.earnings_week(settings, force=True) == 0 and "ConfigError" in capsys.readouterr().out and len(sent) == 1

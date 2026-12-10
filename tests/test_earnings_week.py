"""The week's earnings calendar: when it is due, what it lists, and a failure told once a week.
Synthetic companies and numbers only (the repo is public)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from tascreen import earnings_week as ew

SUNDAY_10_IL = datetime(2026, 1, 4, 8, 0, tzinfo=timezone.utc)      # Sunday 10:00 in Israel
SUNDAY_20_IL = datetime(2026, 1, 4, 18, 0, tzinfo=timezone.utc)     # Sunday 20:00
MONDAY_10_IL = datetime(2026, 1, 5, 8, 0, tzinfo=timezone.utc)


def row(symbol, cap, time="time-pre-market"):
    return {"symbol": symbol, "name": f"{symbol} Holdings Inc.", "marketCap": cap, "time": time}


def test_due_on_sunday_morning_once_a_week():
    assert ew.coming_monday(SUNDAY_10_IL) == date(2026, 1, 5)
    assert ew.due(SUNDAY_10_IL, {})
    assert not ew.due(SUNDAY_10_IL, {"week": "2026-01-05"})          # already sent
    assert not ew.due(SUNDAY_20_IL, {}) and not ew.due(MONDAY_10_IL, {})


def test_only_big_companies_the_largest_first():
    rows = [row("ZQA", "$12,000,000,000"), row("ZQB", "$3,000,000,000"), row("ZQC", "$90,000,000,000"),
            row("ZQD", ""), {"name": "no symbol", "marketCap": "$50,000,000,000"}]
    assert [r["symbol"] for r in ew.biggest(rows)] == ["ZQC", "ZQA"]
    assert len(ew.biggest([row(f"Z{i:02d}", "$20,000,000,000") for i in range(15)])) == ew.PER_DAY
    classes = [row("ZQE", "$30,000,000,000"), {**row("ZQE.B", "$29,000,000,000"), "name": "ZQE Holdings Inc."}]
    assert [r["symbol"] for r in ew.biggest(classes)] == ["ZQE"]       # one company, one line


def test_message_by_day_with_the_session_side():
    days = [(date(2026, 1, 5), [row("ZQA", "$12,000,000,000")]), (date(2026, 1, 6), []),
            (date(2026, 1, 7), [row("ZQ<B", "$12,000,000,000", "time-after-hours")])]
    text = ew.message(date(2026, 1, 5), days)
    assert "יום שני 05.01" in text and "לפני הפתיחה" in text and "אחרי הסגירה" in text
    assert "יום שלישי" not in text and "ZQ&lt;B" in text                # empty day skipped; escaped
    assert "לא מתוכננים" in ew.message(date(2026, 1, 5), [(date(2026, 1, 5), [])])


def test_run_sends_records_and_tells_a_failure_once(tmp_path):
    record = tmp_path / "earnings_week.json"
    sent = []
    out = ew.run(now=SUNDAY_10_IL, record_path=record, send=sent.append,
                 fetch=lambda d: [row("ZQA", "$12,000,000,000")])
    assert out == {"status": "sent", "companies": 5} and len(sent) == 1
    assert json.loads(record.read_text())["week"] == "2026-01-05"
    assert ew.run(now=SUNDAY_10_IL, record_path=record, send=sent.append)["status"] == "not due"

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

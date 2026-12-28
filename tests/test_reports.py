"""The companies' reports: the days ahead, the results, the company's own release. Made-up
companies and numbers, no network."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from tascreen import reports
from tascreen.errors import ProviderError
from tascreen.llm import SyntheticLLM
from tascreen.market.companies import Finnhub

DAY = date(2027, 1, 20)                                            # a Wednesday
EVENING = datetime(2027, 1, 20, 21, 30, tzinfo=timezone.utc)      # 16:30 New York
RELEASE = "Third quarter revenue rose 12% to $5.4 billion, led by cloud. The company expects revenue of $6.1 billion next quarter."


class Http:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def json(self, url, params=None):
        self.asked.append(params)
        return {"earningsCalendar": [r for r in self.rows if r["date"] == params["from"]]}


def row(ticker, day=DAY, hour="amc", **more):
    return {"symbol": ticker, "date": day.isoformat(), "hour": hour, "epsActual": None, **more}


def test_the_days_ahead_and_who_is_told_before():
    rows = [row("AAA", hour="bmo"), row("BBB"), row("CCC", DAY + timedelta(days=1), "bmo"), row("DDD", DAY + timedelta(days=1), ""),
            row("EEE", DAY + timedelta(days=5)), row("CCC", DAY + timedelta(days=9))]
    days = reports.coming(Finnhub("k", Http(rows)), DAY)
    assert "AAA" not in days                                       # this morning's is behind us
    assert days["CCC"] == ["2027-01-21", "bmo"] and days["EEE"][0] == "2027-01-25"
    soon = reports.soon(days, DAY, {"BBB", "CCC", "EEE", "ZZZ"}, {"DDD"})
    assert [(r["ticker"], r["mine"]) for r in soon] == [("BBB", True), ("CCC", True), ("DDD", False)]
    text = reports.ahead_message(DAY, soon)
    assert "<b>BBB</b> · הערב, אחרי הסגירה" in text and "<b>CCC</b> · יום חמישי 21/01, לפני הפתיחה" in text
    assert "<b>DDD</b> · יום חמישי 21/01 · מהרשימה של הבוט" in text
    friday = date(2027, 1, 22)
    assert reports.soon({"EEE": ["2027-01-25", "bmo"]}, friday, {"EEE"}, set())          # Friday tells of Monday


@pytest.mark.parametrize("hour, minute, due", [(12, 0, True), (16, 30, False), (21, 0, True), (3, 0, False)])
def test_it_runs_in_the_hours_of_the_reports(hour, minute, due):
    assert reports.hours(datetime(2027, 1, 20, hour, minute, tzinfo=timezone.utc)) is due
    assert not reports.hours(datetime(2027, 1, 23, 12, 0, tzinfo=timezone.utc))          # a Saturday


RESULTS = [row("AAA", epsActual=1.31, epsEstimate=1.2, revenueActual=5.4e9, revenueEstimate=5.5e9),
           row("BIG", epsActual=-0.2, epsEstimate=-0.2), row("SMALL", epsActual=1.0), row("WAIT", epsEstimate=1.0)]
UNIVERSE = pd.DataFrame({"symbol": ["NASDAQ:AAA", "NYSE:BIG", "NYSE:SMALL", "NYSE:WAIT"], "description": ["Aaa & Co", "Big Corp", "Small", "Wait"],
                         "market_cap": [6e9, 3e11, 6e9, 3e11]})


def one(tmp_path, sent, *, now=EVENING, release=lambda t, d: (RELEASE, "https://www.sec.gov/x"), lines=("ההכנסות עלו 12% בזכות הענן.",), send=None, made=None):
    def llm():
        if made is not None:
            made.append(1)
        return SyntheticLLM(lambda system, user, schema: {"lines_he": list(lines)})

    return reports.run(now=now, record_path=reports.path(tmp_path), finnhub=Finnhub("k", Http(RESULTS)), universe=UNIVERSE, mine={"AAA"},
                       release=release, send=send or sent.append, llm_factory=llm)


def test_results_are_told_once_with_what_the_company_said(tmp_path):
    sent = []
    out = one(tmp_path, sent, lines=("ההכנסות עלו 12% בזכות הענן.", "החברה צופה הכנסות של 6.1 מיליארד דולר.", "הרווח קפץ 77%."))
    assert out == {"reported": 2, "told": 2, "waiting": 0, "summaries": 2, "release_errors": 0}
    first, second = sent
    assert "<b>AAA פרסמה דוח רבעוני</b>" in first and "Aaa &amp; Co" in first
    assert "1.31 $, 🟢 מעל התחזית (1.20 $)" in first and "5.40 מיליארד $, 🔴 מתחת לתחזית (5.50 מיליארד $)" in first
    assert "6.1 מיליארד" in first and "77%" not in first                    # a number the release does not hold
    assert "כמו התחזית" in second and "הכנסות" not in second.split("\n\n")[0]
    assert one(tmp_path, sent)["told"] == 0 and len(sent) == 2
    assert reports.calls_today(tmp_path, EVENING) == 2 and reports.calls_today(tmp_path, EVENING + timedelta(days=1)) == 0


def test_the_release_is_waited_for_and_never_blocks_the_numbers(tmp_path):
    sent = []
    late = {"release": lambda t, d: None}
    assert one(tmp_path, sent, **late)["waiting"] == 2 and sent == []
    assert one(tmp_path, sent, now=EVENING + timedelta(minutes=31), **late)["told"] == 2
    assert "1.31" in sent[0] and "הודעת החברה" not in sent[0]

    def refused(ticker, day):
        raise ProviderError("403")

    other = tmp_path / "b"
    assert one(other, sent, release=refused) == {"reported": 2, "told": 2, "waiting": 0, "summaries": 0, "release_errors": 2}


def test_a_message_that_did_not_go_is_tried_again_and_the_calls_are_capped(tmp_path, monkeypatch):
    def broken(text):
        raise ProviderError("no app")

    with pytest.raises(ProviderError):
        one(tmp_path, [], send=broken)
    assert reports.calls_today(tmp_path, EVENING) == 1
    monkeypatch.setattr(reports, "CLAUDE_DAILY", 1)
    sent, made = [], []
    assert one(tmp_path, sent, made=made)["told"] == 2 and made == [] and "הודעת החברה" in sent[0]


def test_the_release_is_found_among_the_filings():
    answers = {
        reports.Sec.TICKERS: {"0": {"cik_str": 77, "ticker": "BRK-B"}},
        reports.Sec.FILINGS.format(cik=77): {"filings": {"recent": {
            "form": ["4", "8-K", "8-K", "8-K"], "filingDate": ["2027-01-20", "2027-01-20", "2027-01-20", "2026-10-20"],
            "items": ["", "5.02", "2.02,9.01", "2.02"], "accessionNumber": ["0-0-1", "0-0-2", "0-0-3", "0-0-4"]}}},
        reports.Sec.FOLDER.format(cik=77, number="003") + "index.json": {"directory": {"item": [
            {"name": "0-0-3-index.html"}, {"name": "brk-8k.htm"}, {"name": "brk-ex991.htm"}, {"name": "logo.jpg"}]}}}

    class Fake:
        def json(self, url, params=None):
            return answers[url]

    page = "<html><style>p{}</style><p>Revenue&nbsp;rose</p><script>x()</script><table><tr><td>1</td><td>2</td></tr></table>"
    sec = reports.Sec(Fake(), page=lambda url: page if url.endswith("/003/brk-ex991.htm") else "")
    text, link = sec.release("BRK.B", DAY)
    assert text == "Revenue rose\n1 2" and link.startswith("https://www.sec.gov/Archives/")
    assert sec.release("NONE", DAY) is None and sec.release("BRK.B", DAY + timedelta(days=1)) is None

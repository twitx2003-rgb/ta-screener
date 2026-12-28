"""The X news loop starts the live watch and the nightly run when GitHub's schedule did not."""
from __future__ import annotations

from datetime import datetime, timezone

from tascreen import github


def test_active_runs_counts_every_waiting_or_running_state():
    asked = []

    def get(url, headers):
        asked.append(url.split("status=")[1].split("&")[0])
        return {"total_count": 1 if "in_progress" in url else 0}

    assert github.active_runs("live.yml", token="t", get=get) == 1
    assert asked == ["queued", "waiting", "pending", "in_progress"]
    assert github.active_runs("live.yml", token="t", get=lambda u, h: None) is None
    assert github.active_runs("live.yml", token="") is None


def test_the_live_watch_is_started_only_when_due_and_missing(monkeypatch, capsys):
    import run

    started = []
    monkeypatch.setattr(github, "dispatch", lambda wf, inputs: started.append(wf) or 204)
    settings = run.load_settings()
    monday_0800_ny = datetime(2026, 1, 5, 13, 0, tzinfo=timezone.utc)
    saturday = datetime(2026, 1, 10, 13, 0, tzinfo=timezone.utc)
    monday_night = datetime(2026, 1, 6, 2, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(github, "active_runs", lambda wf: 0)
    short_day = datetime(2026, 12, 24, 18, 5, tzinfo=timezone.utc)           # 13:05 New York: closed at 13:00
    for when in (saturday, monday_night, short_day):
        run.ensure_live(settings, now=when)
    assert started == []
    monkeypatch.setattr(github, "active_runs", lambda wf: 1)
    run.ensure_live(settings, now=monday_0800_ny)
    assert started == []
    monkeypatch.setattr(github, "active_runs", lambda wf: 0)
    run.ensure_live(settings, now=datetime(2026, 12, 24, 17, 30, tzinfo=timezone.utc))
    assert started == ["live.yml"]
    started.clear()
    assert run.ensure_live(settings, now=monday_0800_ny) == 0 and started == ["live.yml"]
    assert capsys.readouterr().out.strip().splitlines()[-1] == "ensure-live: started (204)"


def test_runs_since_asks_for_runs_created_after_the_close():
    asked = []

    def get(url, headers):
        asked.append(url)
        return {"workflow_runs": [{"status": "completed", "conclusion": "failure", "id": 1,
                                   "updated_at": "2026-01-05T22:00:00Z"}]}

    since = datetime(2026, 1, 5, 21, 15, tzinfo=timezone.utc)
    assert github.runs_since("run.yml", since, token="t", get=get) == [
        {"status": "completed", "conclusion": "failure", "updated_at": "2026-01-05T22:00:00Z"}]
    assert "created=%3E%3D2026-01-05T21%3A15%3A00Z" in asked[0]
    assert github.runs_since("run.yml", since, token="t", get=lambda u, h: None) is None
    assert github.runs_since("run.yml", since, token="") is None


def test_the_nightly_run_is_started_only_when_due_and_no_run_succeeded(monkeypatch, capsys):
    import run

    started, given = [], []
    monkeypatch.setattr(github, "dispatch", lambda wf, inputs: given.append(inputs) or started.append(wf) or 204)
    settings = run.load_settings()
    object.__setattr__(settings.prices, "source", "tradingview")
    monday_1700_ny = datetime(2026, 1, 5, 22, 0, tzinfo=timezone.utc)      # the scheduled time's turn
    monday_night = datetime(2026, 1, 6, 6, 0, tzinfo=timezone.utc)         # 01:00 New York
    tuesday_0730_ny = datetime(2026, 1, 6, 12, 30, tzinfo=timezone.utc)    # the live watch's turn
    saturday_noon = datetime(2026, 1, 10, 17, 0, tzinfo=timezone.utc)
    done = {"status": "completed", "conclusion": "success"}
    failed = {"status": "completed", "conclusion": "failure"}

    monkeypatch.setattr(github, "runs_since", lambda wf, since: [])
    for when in (monday_1700_ny, tuesday_0730_ny, saturday_noon):
        run.ensure_nightly(settings, now=when)
    assert started == []
    capsys.readouterr()
    for runs, said in (([{"status": "in_progress", "conclusion": None}], "running"),
                       ([failed, done], "done"), ([failed] * 3, "gave up (3 runs failed)")):
        monkeypatch.setattr(github, "runs_since", lambda wf, since, runs=runs: runs)
        run.ensure_nightly(settings, now=monday_night)
        assert started == [] and capsys.readouterr().out.strip() == f"ensure-nightly: {said}"
    seen = []
    monkeypatch.setattr(github, "runs_since", lambda wf, since: seen.append(since) or [failed])
    assert run.ensure_nightly(settings, now=monday_night) == 0 and started == ["run.yml"]
    assert given == [{"save": "true"}]                    # else the run keeps only the token and logs
    assert seen[0] == datetime(2026, 1, 5, 21, 15, tzinfo=timezone.utc)   # 16:15 New York in winter
    assert capsys.readouterr().out.strip() == "ensure-nightly: started (204, 1 failed before)"
    friday_night = datetime(2026, 1, 10, 4, 0, tzinfo=timezone.utc)        # 23:00 New York, Friday
    monkeypatch.setattr(github, "runs_since", lambda wf, since: [])
    run.ensure_nightly(settings, now=friday_night)
    assert started == ["run.yml", "run.yml"]


def test_with_our_own_sources_the_nightly_run_starts_right_after_the_close(monkeypatch, capsys):
    """Owner, 2026-12-22: the evening report around midnight in Israel, not after two."""
    import run

    started = []
    monkeypatch.setattr(github, "dispatch", lambda wf, inputs: started.append(wf) or 204)
    monkeypatch.setattr(github, "runs_since", lambda wf, since: [])
    settings = run.load_settings()
    assert settings.prices.source == "market"
    run.ensure_nightly(settings, now=datetime(2026, 1, 5, 21, 25, tzinfo=timezone.utc))      # 16:25 New York
    assert started == []
    run.ensure_nightly(settings, now=datetime(2026, 1, 5, 21, 31, tzinfo=timezone.utc))      # 23:31 in Israel
    assert started == ["run.yml"]


def test_a_failed_nightly_run_is_tried_again_only_after_a_gap(monkeypatch, capsys):
    import run

    started = []
    monkeypatch.setattr(github, "dispatch", lambda wf, inputs: started.append(wf) or 204)
    settings = run.load_settings()
    monday_night = datetime(2026, 1, 6, 6, 0, tzinfo=timezone.utc)         # 01:00 New York
    for ended, expected in (("2026-01-06T05:40:00Z", []), ("2026-01-06T04:55:00Z", ["run.yml"])):
        failed = {"status": "completed", "conclusion": "failure", "updated_at": ended}
        monkeypatch.setattr(github, "runs_since", lambda wf, since, failed=failed: [failed])
        run.ensure_nightly(settings, now=monday_night)
        assert started == expected
    assert capsys.readouterr().out.splitlines()[0] == "ensure-nightly: waiting (1 failed, the last 20 min ago)"


def test_the_schedules_are_turned_on_again(monkeypatch, capsys):
    import re
    from pathlib import Path

    import run

    asked = []
    put = lambda url, headers: asked.append(url) or 204                                  # noqa: E731
    assert github.enable("run.yml", token="t", put=put) == 204 and asked[0].endswith("/workflows/run.yml/enable")
    assert github.enable("run.yml", token="", put=put) == 0 and len(asked) == 1          # no key: nothing asked
    folder = Path(run.__file__).parent / ".github" / "workflows"
    scheduled = {p.name for p in folder.glob("*.yml") if re.search(r"^  schedule:", p.read_text(encoding="utf-8"), re.M)}
    assert scheduled == set(github.SCHEDULED)
    monkeypatch.setattr(github, "enable", lambda name: 204 if name != "live.yml" else 403)
    assert run.keep_schedules() == 1 and capsys.readouterr().out == "keep-schedules: 3 of 4 on\n"


def test_a_run_stuck_in_the_queue_for_days_does_not_count_as_running():
    """2026-11-23: a live run queued on 2026-11-11 never started; counted as running, it kept
    the X news loop from starting the live watch."""
    now = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)

    def get(url, headers):
        if "status=queued" in url:
            return {"total_count": 1, "workflow_runs": [{"created_at": "2026-11-11T20:43:36Z"}]}
        if "status=in_progress" in url:
            return {"total_count": 1, "workflow_runs": [{"created_at": "2026-11-23T13:31:00Z"}]}
        return {"total_count": 0, "workflow_runs": []}

    assert github.active_runs("live.yml", token="t", get=get, now=now) == 1

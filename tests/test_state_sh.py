"""Saving the private state (.github/state.sh save): one commit without a history, a copy a week,
and never a state that lost its files."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / ".github" / "state.sh"
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")              # `bash` alone may be another system's on Windows
BASH = (str(GIT_BASH) if GIT_BASH.exists() else None) if sys.platform == "win32" else shutil.which("bash")
WEEK = "backup/{0}-w{1:02}".format(*datetime.now(timezone.utc).isocalendar())

pytestmark = pytest.mark.skipif(BASH is None, reason="bash is not installed")


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def origin(tmp_path) -> Path:
    """The private repository: ten data files, the ledger, and copies of eight old weeks."""
    bare, first = tmp_path / "origin.git", tmp_path / "first"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("clone", "-q", str(bare), str(first), cwd=tmp_path)
    (first / "data" / "outcomes").mkdir(parents=True)
    for i in range(10):
        (first / "data" / f"f{i}.json").write_text(str(i), encoding="utf-8")
    (first / "data" / "outcomes" / "ledger.parquet").write_bytes(b"x" * 900)
    git("checkout", "-q", "-B", "main", cwd=first)
    git("add", "-A", cwd=first)
    git("commit", "-qm", "seed", cwd=first)
    git("push", "-q", "origin", "main", *(f"main:refs/heads/backup/2020-w{w:02}" for w in range(1, 9)), cwd=first)
    return bare


def save(origin: Path, folder: Path, change) -> tuple[int, str]:
    """A run: restore the state, change it, save it."""
    folder.mkdir()
    git("clone", "-q", str(origin), "state", cwd=folder)
    for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
        git("config", key, value, cwd=folder / "state")
    change(folder / "state")
    env = {**os.environ, "STATE_REPO": "o/r", "STATE_REPO_TOKEN": "t", "RUNNER_TEMP": str(folder)}
    done = subprocess.run([BASH, str(SCRIPT), "save"], cwd=folder, env=env, capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout + done.stderr


def branches(origin: Path) -> dict[str, str]:
    lines = git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads", cwd=origin).splitlines()
    return dict(line.split() for line in lines)


def test_a_save_replaces_the_state_and_keeps_a_copy_a_week(origin, tmp_path):
    code, said = save(origin, tmp_path / "a", lambda s: (s / "data" / "new.json").write_text("1", encoding="utf-8"))
    assert code == 0 and "state: saved" in said and "the week's copy" in said, said
    have = branches(origin)
    assert have[WEEK] == have["main"] and git("rev-list", "--count", "main", cwd=origin) == "1"
    assert "data/new.json" in git("ls-tree", "-r", "--name-only", "main", cwd=origin)
    kept = sorted(b for b in have if b.startswith("backup/"))
    assert len(kept) == 8 and "backup/2020-w01" not in kept and "backup/2020-w02" in kept    # the oldest left

    code, said = save(origin, tmp_path / "b", lambda s: (s / "data" / "more.json").write_text("2", encoding="utf-8"))
    after = branches(origin)
    assert code == 0 and "copy" not in said and after[WEEK] == have[WEEK] and after["main"] != have["main"]


def lose_files(state: Path) -> None:
    for i in range(5):
        (state / "data" / f"f{i}.json").unlink()


def lose_the_ledger(state: Path) -> None:
    (state / "data" / "outcomes" / "ledger.parquet").write_bytes(b"x" * 100)


@pytest.mark.parametrize("change", [lose_files, lose_the_ledger])
def test_a_state_that_lost_its_data_is_not_saved(origin, tmp_path, change):
    before = branches(origin)
    code, said = save(origin, tmp_path / "a", change)
    after = branches(origin)
    assert code == 1 and "NOT saved" in said, said
    assert after["main"] == before["main"] and "refused" in after and WEEK not in after

#!/usr/bin/env bash
# The private state repository on a GitHub runner (used by .github/workflows/run.yml).
#
#   bash .github/state.sh restore       clone it into ./state, unpack the bars from its
#                                       "bars" release, write config.local.yaml
#   bash .github/state.sh save          one fresh commit with no history, force-pushed (not
#                                       when it lost a third of the files: branch "refused"),
#                                       a copy a week on backup/<year>-w<week>, and the bars
#                                       back into the release
#   bash .github/state.sh save-token    only the TradingView token (a test run)
#   bash .github/state.sh save-alerts   the token, data/alerts and the log (live.yml)
#   SKIP_BARS=1 ... restore             without the bars (live.yml does not need them)
#   bash .github/state.sh bars          the bars only, after a restore without them
#                                       (backfill.yml: only when it has work to do)
#
# Needs STATE_REPO (owner/name) and STATE_REPO_TOKEN (a key with Contents: read and
# write on that repository only). Bars live in a release asset, not in git: they are
# rewritten every day, and git would keep every version.
set -euo pipefail
: "${STATE_REPO:?}" "${STATE_REPO_TOKEN:?}"
url="https://x-access-token:${STATE_REPO_TOKEN}@github.com/${STATE_REPO}.git"
export GH_TOKEN="$STATE_REPO_TOKEN"

restore_bars() {
    if gh release download bars --repo "$STATE_REPO" --pattern bars.tar.zst \
            --dir "$RUNNER_TEMP" --clobber > /dev/null 2>&1; then
        tar --zstd -xf "$RUNNER_TEMP/bars.tar.zst" -C state/data
        echo "bars: restored ($(find state/data/bars -name '*.parquet' | wc -l) files)"
    else
        echo "bars: none saved yet (the first run fetches them all)"
    fi
}

case "${1:-}" in
restore)
    git clone -q "$url" state
    git -C state config user.name "ta-screener bot"
    git -C state config user.email "actions@users.noreply.github.com"
    mkdir -p state/data state/logs
    cat > state/.gitignore <<'EOF'
# bars live in the "bars" release; a lock or temp file restored by git looks fresh
data/bars/*.parquet
*.lock
.lock
*.tmp
logs/screener.log.*
EOF
    if [ -n "${SKIP_BARS:-}" ]; then
        echo "bars: not needed by this run"          # live.yml: it never saves the bars
    else
        restore_bars
    fi
    python .github/mask_tokens.py state/tv_tokens.json
    cat > config.local.yaml <<EOF
# Written by .github/state.sh on the runner (gitignored).
paths:
  data: "$PWD/state/data"
  logs: "$PWD/state/logs"
EOF
    ;;
bars)
    restore_bars
    ;;
save)
    cd state
    # the newest 30 by name (the name holds the time): a fresh clone gives every file the same
    # time, and `ls -t` dropped the newest logs instead (2026-11-24)
    { ls -1 logs/tick-*.log 2> /dev/null || true; } | sort -r | tail -n +31 | xargs -r rm --
    old=$(git rev-parse HEAD)
    git checkout -q --orphan fresh
    git add -A
    git commit -qm "State as of $(date -u +%Y-%m-%dT%H:%MZ)"
    # this commit replaces the old state for good (main has no history), so a run that lost files
    # must not become the state (owner, 2026-12-22): a third of them gone, or of the ledger
    count() { git ls-tree -r --name-only "$1" -- data | wc -l; }
    ledger() { git cat-file -s "$1:data/outcomes/ledger.parquet" 2> /dev/null || echo 0; }
    if [ $(( $(count fresh) * 3 )) -lt $(( $(count "$old") * 2 )) ] \
            || [ $(( $(ledger fresh) * 3 )) -lt $(( $(ledger "$old") * 2 )) ]; then
        git push -q --force origin fresh:refused
        echo "state: NOT saved: $(count fresh) files (were $(count "$old")); it is on the branch 'refused'"
        exit 1
    fi
    git push -q --force origin fresh:main
    echo "state: saved"
    # one copy a week, the newest 8 kept
    week="backup/$(date -u +%G-w%V)"
    if ! git ls-remote --exit-code --heads origin "refs/heads/$week" > /dev/null; then
        git push -q origin "fresh:refs/heads/$week"
        git ls-remote --heads origin 'refs/heads/backup/*' | cut -f 2 | sort -r | tail -n +9 \
            | xargs -r -n 1 git push -q origin --delete
        echo "state: the week's copy is kept"
    fi
    if [ -d data/bars ]; then
        # with the newest universe: the X news runner reads its market caps (the earnings
        # pictures, owner 2026-10-28); restoring it here only rewrites the same file
        universe=$(cd data && ls -1 universe/*.parquet 2> /dev/null | sort | tail -n 1 || true)
        tar --zstd -cf "$RUNNER_TEMP/bars.tar.zst" -C data bars ${universe:+"$universe"}
        gh release view bars --repo "$STATE_REPO" > /dev/null 2>&1 \
            || gh release create bars --repo "$STATE_REPO" --title bars \
                   --notes "Daily bars for the runners (private)." > /dev/null
        gh release upload bars "$RUNNER_TEMP/bars.tar.zst" --repo "$STATE_REPO" --clobber
        echo "bars: saved ($(find data/bars -name '*.parquet' | wc -l) files)"
    fi
    ;;
save-token)
    # a test run: keep the token (it was replaced) and the run's logs, not its data
    cd state
    # the newest 30 by name (the name holds the time): a fresh clone gives every file the same
    # time, and `ls -t` dropped the newest logs instead (2026-11-24)
    { ls -1 logs/tick-*.log 2> /dev/null || true; } | sort -r | tail -n +31 | xargs -r rm --
    git add -- tv_tokens.json logs .gitignore
    git commit -qm "test run $(date -u +%Y-%m-%dT%H:%MZ): token and logs" || true
    git push -q origin HEAD:main
    echo "state: token and logs saved"
    ;;
save-alerts)
    # live.yml: the token, the record of alerts sent (so none is sent twice) and its log
    cd state
    # by name, as above: `ls -t` on a fresh clone dropped the newest ones
    { ls -1 logs/live-*.log 2> /dev/null || true; } | sort -r | tail -n +15 | xargs -r rm --
    git add -- tv_tokens.json logs .gitignore
    if [ -d data/alerts ]; then git add -- data/alerts; fi
    if [ -f data/watchlist.json ]; then git add -- data/watchlist.json; fi   # the owner's list (private repo)
    if [ -f data/setups_list.json ]; then git add -- data/setups_list.json; fi   # the setups list's open review
    if [ -f data/bot_list.json ]; then git add -- data/bot_list.json; fi   # the bot's list without TradingView (tascreen/market/lists.py)
    if [ -f data/setups/ledger.json ]; then git add -- data/setups/ledger.json; fi   # ...and its ledger
    git commit -qm "live watch $(date -u +%Y-%m-%dT%H:%MZ): token, alerts and log" || true
    git push -q origin HEAD:main
    echo "state: token, alerts and log saved"
    ;;
*)
    echo "usage: $0 restore|bars|save|save-token|save-alerts" >&2
    exit 2
    ;;
esac

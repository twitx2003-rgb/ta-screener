"""The stock lists, kept by the bot instead of TradingView.

Two files in the private state repository, never in this public one:

- the owner's own lists: `lists.json` on the branch `lists`, edited from Telegram
  (`run.py --ci-list`, .github/workflows/lists.yml). A branch of its own, like the news
  desk's: an edit never collides with a run that is saving its data to `main`. Until the
  first edit, `data/lists.json` holds the last copy the nightly run read from TradingView;
- the bot's setups list: `data/bot_list.json`, written by the runs only.

The group must never learn the owner's lists (owner, 2026-09-30): symbols never reach a log.
"""
from __future__ import annotations

import base64
import difflib
import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from ..errors import ProviderError
from ..store import _write_json
from ..tv.data import ToolFailed

log = logging.getLogger(__name__)

STATE_REPO = "twitx2003-rgb/ta-screener-state"
API = f"https://api.github.com/repos/{STATE_REPO}"
BRANCH = "lists"
FILE = "lists.json"


def snapshot_path(root: Path) -> Path:
    return Path(root) / FILE


def bot_path(root: Path) -> Path:
    return Path(root) / "bot_list.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_snapshot(root: Path, payload: dict[str, Any], *, exclude: set[str]) -> int:
    """Keep the owner's lists as TradingView returned them (all but the bot's own): the start
    of our own copy. Costs no call: the nightly run reads them anyway. Returns how many."""
    kept = [{"id": str(wl.get("id")), "name": str(wl.get("name") or ""),
             "symbols": [s for s in wl.get("symbols") or [] if isinstance(s, str) and ":" in s and "###" not in s]}
            for wl in payload.get("watchlists") or [] if isinstance(wl, dict) and str(wl.get("id")) not in exclude]
    if kept:
        _write_json(snapshot_path(root), {"lists": kept})
    return len(kept)


def save_bots(root: Path, payload: dict[str, Any], list_id: str) -> int:
    """The bot's own list as it is on TradingView now, the stocks the owner added by hand too."""
    for wl in payload.get("watchlists") or []:
        if isinstance(wl, dict) and str(wl.get("id")) == list_id:
            symbols = [s for s in wl.get("symbols") or [] if isinstance(s, str) and ":" in s and "###" not in s]
            _write_json(bot_path(root), {"id": list_id, "name": str(wl.get("name") or ""), "symbols": symbols})
            return len(symbols)
    return 0


def import_rest(root: Path, payload: dict[str, Any], bots_id: str, managed: set[str], remote: "Remote | None") -> int:
    """TradingView's lists, read after the change of source (its calls of that day were spent):
    our copy gets them all; if the owner already edited here, only the lists it lacks, so his
    edits stay. The bot's list gets the stocks he had added by hand."""
    count = save_snapshot(root, payload, exclude={bots_id})
    if remote is not None:
        data, version = remote.read()
        if data is not None:
            have = {str(one.get("id")) for one in data.get("lists") or []}
            new = [one for one in _read_json(snapshot_path(root)).get("lists") or [] if one["id"] not in have]
            if new:
                remote.write({**data, "lists": [*(data.get("lists") or []), *new]}, version)
    for wl in payload.get("watchlists") or []:
        if isinstance(wl, dict) and str(wl.get("id")) == bots_id:
            hand = [s for s in wl.get("symbols") or []
                    if isinstance(s, str) and ":" in s and "###" not in s and s not in managed]
            if hand and _read_json(bot_path(root)).get("id"):
                Lists(root).edit(bots_id, hand, add=True)
    return count


# ---------------------------------------------------------------- the branch, over the API
def _request(method: str, url: str, token: str, body: dict | None = None) -> tuple[int, Any]:
    request = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}", "User-Agent": "ta-screener",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, json.loads(answer.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ProviderError(f"the lists' repository did not answer ({type(exc).__name__})") from None


class Moved(ProviderError):
    """Another edit was saved in between: read again."""


class Remote:
    """`lists.json` on its branch. `request` replaces the network in tests."""

    def __init__(self, token: str, request: Callable[..., tuple[int, Any]] = _request):
        self.token, self.request = token, request

    def read(self, branch: str = BRANCH, path: str = FILE) -> tuple[dict[str, Any] | None, str]:
        """(the file, its version), or (None, "") when it is not there."""
        status, answer = self.request("GET", f"{API}/contents/{path}?ref={branch}", self.token)
        if status == 404:
            return None, ""
        if status != 200 or not isinstance(answer, dict):
            raise ProviderError(f"the lists were not read (GitHub {status})")
        try:
            data = json.loads(base64.b64decode(answer["content"]))
        except (KeyError, ValueError):
            raise ProviderError("the lists' file is not readable") from None
        return data, str(answer.get("sha") or "")

    def write(self, data: dict[str, Any], sha: str, path: str = FILE, message: str = "lists edited in Telegram") -> None:
        if not sha:
            self._new_branch()
        body = {"message": message, "branch": BRANCH,
                "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=1).encode()).decode()}
        if sha:
            body["sha"] = sha                       # refused (409) if someone else wrote since
        status, _ = self.request("PUT", f"{API}/contents/{path}", self.token, body)
        if status in (409, 422):
            raise Moved(f"the lists were not saved (GitHub {status})")
        if status not in (200, 201):
            raise ProviderError(f"the lists were not saved (GitHub {status})")

    def _new_branch(self) -> None:
        status, answer = self.request("GET", f"{API}/git/ref/heads/main", self.token)
        if status != 200:
            raise ProviderError(f"the state repository's branch was not read (GitHub {status})")
        status, _ = self.request("POST", f"{API}/git/refs", self.token,
                                 {"ref": f"refs/heads/{BRANCH}", "sha": answer["object"]["sha"]})
        if status not in (201, 422):                # 422: the branch is already there
            raise ProviderError(f"the lists' branch was not made (GitHub {status})")


def remote_from_environment() -> Remote | None:
    token = (os.environ.get("STATE_REPO_TOKEN") or "").strip()
    return Remote(token) if token else None


# ----------------------------------------------------------------- what the client reads
def without_sections(lists: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lists' stocks alone: the app keeps a section's heading among them, as "###NAME"."""
    return [{**one, "symbols": [s for s in one.get("symbols") or [] if not s.startswith("###")]} for one in lists]


class Lists:
    def __init__(self, root: Path, remote: Remote | None = None):
        self.root, self.remote = Path(root), remote
        self._own: tuple[str, str] | None = None

    def name_own(self, list_id: str, name: str) -> None:
        self._own = (str(list_id), name)

    def owners(self) -> list[dict[str, Any]]:
        """The owner's lists: the branch's, else the last copy from TradingView."""
        if self.remote is not None:
            try:
                data, _ = self.remote.read()
                if data is not None:
                    return without_sections(data.get("lists") or [])
            except ProviderError as exc:
                log.warning("%s; using the last saved copy", exc)
        return without_sections(_read_json(snapshot_path(self.root)).get("lists") or [])

    def _bot(self) -> dict[str, Any]:
        return _read_json(bot_path(self.root))

    def all(self) -> list[dict[str, Any]]:
        bot = self._bot()
        return self.owners() + ([bot] if bot.get("id") else [])

    def get(self, list_id: str) -> dict[str, Any]:
        for one in self.all():
            if str(one.get("id")) == list_id:
                return one
        if self._own and self._own[0] == list_id:
            return {"id": list_id, "name": self._own[1], "symbols": []}      # its first sync
        raise ToolFailed("no such list is saved")

    def edit(self, list_id: str, symbols: list[str], add: bool) -> None:
        """Add to or remove from the bot's own list (the client refuses any other id)."""
        current = self.get(list_id)
        have = list(current.get("symbols") or [])
        new = have + [s for s in symbols if s not in have] if add else [s for s in have if s not in set(symbols)]
        _write_json(bot_path(self.root), {**current, "id": list_id, "symbols": new})


# ------------------------------------------------------------------ the owner's messages
_SHOW = re.compile(r"^/?(?:רשימה|הרשימה|הרשימות|רשימות|list|lists)\s*[?!.]*$", re.IGNORECASE)
_ADD = re.compile(r"^(?:/?(?:הוסף|תוסיף|להוסיף|add)\s+|\+\s*)(.+)$", re.IGNORECASE | re.DOTALL)
_REMOVE = re.compile(r"^(?:/?(?:הסר|תסיר|להסיר|מחק|תמחק|remove|delete)\s+|-\s*)(.+)$", re.IGNORECASE | re.DOTALL)
_CLEAR = re.compile(r"^/?(?:מחק|תמחק|הסר|תסיר|נקה|תנקה|רוקן)\s+(?:את\s+)?(?:הכל|הכול|כל\s+(?:ה?מניות|ה?רשימות?))"
                    r"(?:\s+(?:חוץ|מלבד)\s+מ?\s*[-:]?\s*(.+)|\s*[!.]*)$", re.DOTALL)
_TICKER = re.compile(r"^\$?((?:[A-Z]{2,8}:)?[A-Z][A-Z0-9]{0,5}(?:[.\-][A-Z])?)$")
MAX_AT_ONCE = 30


def command(text: str) -> tuple[str, list[str]]:
    """("show" | "add" | "remove" | "clear" | "help", the tickers; of "clear": the lists that stay)."""
    text = text.strip()
    if _SHOW.match(text):
        return "show", []
    if found := _CLEAR.match(text):          # "... חוץ מ: A, B": the names of the lists that stay
        return "clear", [n.strip() for n in re.split(r"[,;\n]+", found.group(1) or "") if n.strip()]
    for what, pattern in (("add", _ADD), ("remove", _REMOVE)):
        found = pattern.match(text)
        if found:
            words = [w for w in re.split(r"[\s,;]+", found.group(1).upper()) if w]
            tickers = [m.group(1).replace("-", ".") for w in words if (m := _TICKER.match(w))]
            if tickers and len(tickers) == len(words) and len(tickers) <= MAX_AT_ONCE:
                return what, list(dict.fromkeys(tickers))
            return "help", []
    return "help", []


def app_add(lists: list[dict[str, Any]], list_id: str, tickers: list[str], main_id: str,
            resolve: Callable[[str], str | None]) -> tuple[str, list[dict[str, Any]] | None, list[str]]:
    """Tickers the app could not name by itself, into the list they were typed in: (what to say
    about those that do not exist, the changed lists or None, the new symbols)."""
    found = {t: resolve(t) for t in tickers[:MAX_AT_ONCE] if _TICKER.match(t)}
    changed = [{**one, "symbols": list(one.get("symbols") or [])} for one in lists]
    into = next((one for one in changed if str(one.get("id")) == list_id), None)
    if into is None:
        into = {"id": list_id or str(main_id), "name": "הרשימה שלי", "symbols": []}
        changed.append(into)
    new = [s for s in found.values() if s and s not in into["symbols"]]
    into["symbols"] += new
    unknown = [t for t, s in found.items() if s is None]
    return (f"לא מצאתי מניה אמריקאית כזו: {', '.join(unknown)}" if unknown else ""), changed if new else None, new


def _plain(name: str) -> str:
    return "".join(c for c in name.casefold() if c.isalnum())


HELP = ("אפשר לכתוב לי כאן:\n• רשימה - להציג את הרשימות\n• הוסף NVDA - להוסיף מניה (אפשר כמה יחד)\n"
        "• הסר NVDA - להוציא מניה\n• מחק הכל - לרוקן את הרשימות")


def answer(text: str, lists: list[dict[str, Any]], main_id: str, *, resolve: Callable[[str], str | None],
           bot_symbols: list[str] = ()) -> tuple[str, list[dict[str, Any]] | None]:
    """(the reply, the changed lists or None). Edits go to the owner's main list (`main_id`,
    config.yaml's watchlist.id), made on the first edit if it is not there; a removal takes the
    stock out of every list, so "הסר" always means it is gone."""
    what, tickers = command(text)
    if what == "help":
        return HELP, None
    if what == "show":
        lists = without_sections(lists)
        parts = [f"📋 {one.get('name') or 'הרשימה שלי'} ({len(one.get('symbols') or [])}):\n"
                 + (", ".join(sorted(s.split(":")[-1] for s in one.get("symbols") or [])) or "ריקה") for one in lists]
        if bot_symbols:
            parts.append(f"🤖 הסטאפים של הבוט ({len(bot_symbols)}):\n"
                         + ", ".join(sorted(s.split(":")[-1] for s in bot_symbols)))
        return "\n\n".join(parts) or "אין עדיין רשימות. כתבו: הוסף NVDA", None
    changed = [{**one, "symbols": list(one.get("symbols") or [])} for one in lists]
    if what == "clear":                      # one empty list is left; the branch's history keeps the old ones
        if tickers:
            names, stay = {_plain(str(one.get("name") or "")): one for one in changed}, []
            for name in tickers:
                close = difflib.get_close_matches(_plain(name), names, n=1, cutoff=0.8)
                if not close:                # never delete on a name that was not understood
                    return f"לא מחקתי כלום: אין רשימה בשם {name}. השמות: " + ", ".join(str(one.get("name") or "") for one in changed), None
                stay.append(id(names[close[0]]))
            gone = [one for one in changed if id(one) not in stay]
            if not gone:
                return "אין רשימות אחרות למחוק.", None
            return (f"✅ נמחקו {len(gone)} רשימות. נשארו: " + ", ".join(str(one.get("name") or "") for one in changed if id(one) in stay),
                    [one for one in changed if id(one) in stay])
        count = len({s for one in without_sections(changed) for s in one["symbols"]})
        if not count:
            return "הרשימה כבר ריקה.", None
        main = next((one for one in changed if str(one.get("id")) == str(main_id)), {})
        return (f"✅ הרשימה התרוקנה ({count} יצאו). להוספה: הוסף NVDA",
                [{"id": str(main_id), "name": main.get("name") or "הרשימה שלי", "symbols": []}])
    if what == "remove":
        out = {t.split(":")[-1] for t in tickers}
        gone = {s.split(":")[-1] for one in changed for s in one["symbols"]} & out
        for one in changed:
            one["symbols"] = [s for s in one["symbols"] if s.split(":")[-1] not in out]
        text = f"✅ יצאו: {', '.join(sorted(gone))}" if gone else "המניות האלה לא היו ברשימות."
        return text, changed if gone else None
    main = next((one for one in changed if str(one.get("id")) == str(main_id)), None)
    if main is None:
        main = {"id": str(main_id), "name": "הרשימה שלי", "symbols": []}
        changed.insert(0, main)
    added, had, unknown = [], [], []
    for ticker in tickers:
        symbol = ticker if ":" in ticker else resolve(ticker)
        name = ticker.split(":")[-1]
        if symbol is None:
            unknown.append(name)
        elif symbol in main["symbols"]:
            had.append(name)
        else:
            main["symbols"].append(symbol)
            added.append(name)
    parts = [f"✅ נכנסו: {', '.join(added)}"] if added else []
    parts += [f"כבר היו: {', '.join(had)}"] if had else []
    parts += [f"לא מצאתי מניה אמריקאית כזו: {', '.join(unknown)}"] if unknown else []
    return "\n".join(parts), changed if added else None

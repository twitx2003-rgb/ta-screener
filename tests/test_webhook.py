"""The Telegram webhook function (web/vercel/telegram.js), run under Node with fake
GitHub and Telegram endpoints, and the Python side that points the bot at it."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tascreen.notify import Telegram, webhook_secret

FUNCTION = Path(__file__).resolve().parents[1] / "tascreen" / "web" / "vercel" / "telegram.js"
TOKEN = "123456:" + "x" * 30

HARNESS = r"""
const fn = require(process.argv[2]);
const token = process.argv[3], owner = "42";
const env = {TELEGRAM_BOT_TOKEN: token, TELEGRAM_CHAT_ID: owner, TELEGRAM_GROUP_ID: "-555",
             TELEGRAM_OWNER_GROUP_ID: "-77", GH_DISPATCH_TOKEN: "dispatch-key"};
let calls = [], dispatchStatus = 204;
global.fetch = async (url, opts) => {
  calls.push({url, body: JSON.parse(opts.body), auth: (opts.headers || {}).Authorization || null});
  return {status: url.includes("api.github.com") ? dispatchStatus : 200};
};
const update = (text, chat = 42, from = 42) => ({message: {message_id: 5, chat: {id: chat}, from: {id: from}, text}});
const good = {"x-telegram-bot-api-secret-token": fn.webhookSecret(token)};
const solo = {...env, TELEGRAM_GROUP_ID: ""};   // a bot without a group: the private chat
async function run(name, req, e = env) { calls = []; return {name, outcome: await fn.handle(req, e), calls}; }
(async () => {
  const out = [];
  out.push(await run("no secret", {method: "POST", headers: {}, body: update("NVDA")}));
  out.push(await run("wrong secret", {method: "POST",
    headers: {"x-telegram-bot-api-secret-token": "0".repeat(64)}, body: update("NVDA")}));
  out.push(await run("stranger", {method: "POST", headers: good, body: update("NVDA", 7, 7)}, solo));
  out.push(await run("private with a group", {method: "POST", headers: good, body: update("NVDA")}));
  out.push(await run("group", {method: "POST", headers: good, body: update("NVDA", -100, 42)}, solo));
  out.push(await run("member asks", {method: "POST", headers: good, body: update(" $amd ", -555, 7)}));
  out.push(await run("members talk", {method: "POST", headers: good, body: update("OK", -555, 7)}));
  out.push(await run("a ticker alone", {method: "POST", headers: good, body: update("NVDA", -555, 7)}));
  out.push(await run("with its exchange", {method: "POST", headers: good, body: update("NASDAQ:AMD", -555, 7)}));
  out.push(await run("a word in capitals", {method: "POST", headers: good, body: update("LOL", -555, 7)}));
  out.push(await run("a word", {method: "POST", headers: good, body: update("nice", -555, 7)}));
  out.push(await run("a phone's capital", {method: "POST", headers: good, body: update("Nvda", -555, 7)}));
  out.push(await run("small letters", {method: "POST", headers: good, body: update("brk.b", -555, 7)}));
  out.push(await run("NICE in capitals", {method: "POST", headers: good, body: update("NICE", -555, 7)}));
  out.push(await run("a long word", {method: "POST", headers: good, body: update("thanks", -555, 7)}));
  out.push(await run("Yes", {method: "POST", headers: good, body: update("Yes", -555, 7)}));
  out.push(await run("shekel key", {method: "POST", headers: good, body: update("\u20AAamd", -555, 7)}));
  out.push(await run("spaced", {method: "POST", headers: good, body: update("$ msft", -555, 7)}));
  out.push(await run("mention", {method: "POST", headers: good,
                                 body: update("@ta_screener_alert_bot tsla", -555, 7)}));
  out.push(await run("unclear", {method: "POST", headers: good, body: update("$ what is this", -555, 7)}));
  out.push(await run("price talk", {method: "POST", headers: good, body: update("$100 is a lot", -555, 7)}));
  out.push(await run("group help", {method: "POST", headers: good,
                                    body: update("\u200E/start@ta_screener_alert_bot\u200E", -555, 7)}));
  out.push(await run("a bot in the group", {method: "POST", headers: good,
    body: {message: {chat: {id: -555}, from: {id: 9, is_bot: true}, text: "$NVDA"}}}));
  out.push(await run("market question", {method: "POST", headers: good,
                                         body: update("‏למה השוק יורד?", -555, 7)}));
  out.push(await run("stock question", {method: "POST", headers: good, body: update("why is NVDA down ?!", -555, 7)}));
  out.push(await run("asked by name", {method: "POST", headers: good,
                                       body: update("@ta_screener_alert_bot מה קורה היום?", -555, 7)}));
  out.push(await run("members ask each other", {method: "POST", headers: good, body: update("מה נשמע?", -555, 7)}));
  out.push(await run("market talk", {method: "POST", headers: good, body: update("השוק יורד היום", -555, 7)}));
  out.push(await run("owner asks", {method: "POST", headers: good, body: update("מה קורה עם הנפט?")}, solo));
  // the owner's own group (2026-12-22): his lists
  for (const [name, text] of [["show", "רשימה"], ["add", "הוסף NVDA"], ["plus", "+nvda"], ["remove", "הסר AMD"],
                              ["own ticker", "NVDA"], ["own question", "מה קורה?"], ["own talk", "בוקר טוב לכולם"]])
    out.push(await run("mine " + name, {method: "POST", headers: good, body: update(text, -77, 42)}));
  // the app's code: to the owner, where only the owner reads
  for (const [name, chat, from] of [["own group", -77, 42], ["private chat", 42, 42], ["big group", -555, 42], ["stranger in the own group", -77, 7]])
    out.push(await run("app code, " + name, {method: "POST", headers: good, body: update("אפליקציה", chat, from)}));
  out.push(await run("list words in the big group", {method: "POST", headers: good, body: update("הוסף NVDA", -555, 7)}));
  out.push(await run("number", {method: "POST", headers: good, body: update("מספר", -88, 42)}));
  out.push(await run("number, a stranger", {method: "POST", headers: good, body: update("מספר", -88, 7)}));
  out.push(await run("number, the big group", {method: "POST", headers: good, body: update("מספר", -555, 42)}));
  out.push(await run("own group not set", {method: "POST", headers: good, body: update("רשימה", -77, 42)},
                     {...env, TELEGRAM_OWNER_GROUP_ID: ""}));
  out.push(await run("get", {method: "GET", headers: good, body: update("NVDA")}));
  out.push(await run("not a symbol", {method: "POST", headers: good, body: update("rm -rf /")}, solo));
  out.push(await run("symbol", {method: "POST", headers: good, body: update(" $nvda ")}, solo));
  calls = [];
  const padded = {TELEGRAM_BOT_TOKEN: token + "\n", TELEGRAM_CHAT_ID: " 42\n", GH_DISPATCH_TOKEN: "dispatch-key\n"};
  out.push({name: "padded keys", outcome: await fn.handle(
    {method: "POST", headers: good, body: update("NVDA")}, padded), calls});
  out.push({name: "status", full: fn.status(env), empty: fn.status({})});
  dispatchStatus = 401;
  out.push(await run("refused", {method: "POST", headers: good, body: update("NASDAQ:NVDA")}, solo));
  global.fetch = async () => { throw new Error("network down"); };
  process.env.TELEGRAM_BOT_TOKEN = token; process.env.TELEGRAM_CHAT_ID = owner;
  let status = null;
  await fn({method: "POST", headers: good, body: update("NVDA")},
           {status(s) { status = s; return {json() {}}; }});
  out.push({name: "thrown", status});
  console.log("RESULT " + JSON.stringify({secret: fn.webhookSecret(token), out}));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_the_webhook_answers_only_the_owner_and_only_symbols(tmp_path):
    harness = tmp_path / "harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    done = subprocess.run([shutil.which("node"), str(harness), str(FUNCTION), TOKEN],
                          capture_output=True, timeout=60)
    line = [l for l in done.stdout.decode("utf-8").splitlines() if l.startswith("RESULT ")]
    assert line, done.stderr.decode("utf-8", errors="replace")[-500:]
    result = json.loads(line[-1][len("RESULT "):])
    assert result["secret"] == webhook_secret(TOKEN)            # Python and Node agree
    by = {o["name"]: o for o in result["out"]}
    for name, outcome in (("no secret", "bad secret"), ("wrong secret", "bad secret"),
                          ("stranger", "not the owner"), ("group", "not the owner"),
                          ("get", "not set up"), ("members talk", "group conversation"),
                          ("price talk", "group conversation"), ("a word in capitals", "group conversation"),
                          ("a word", "group conversation"), ("a long word", "group conversation"),
                          ("Yes", "group conversation"), ("private with a group", "private chat: off"),
                          ("a bot in the group", "group: a bot")):
        assert by[name]["outcome"] == outcome and not by[name]["calls"], name
    help_calls = by["not a symbol"]["calls"]
    assert by["not a symbol"]["outcome"] == "help" and len(help_calls) == 1
    assert "api.telegram.org" in help_calls[0]["url"] and "NVDA" in help_calls[0]["body"]["text"]
    dispatch, seen = by["symbol"]["calls"]
    assert dispatch["url"].endswith("/actions/workflows/analyst.yml/dispatches")
    assert dispatch["body"] == {"ref": "main", "inputs": {"symbol": "NVDA", "chat": "42", "quiet": ""}}
    assert dispatch["auth"] == "Bearer dispatch-key" and "dispatch-key" not in seen["url"]
    # no "analysing..." message: a reaction on the request (owner: no extra text)
    assert seen["url"].endswith("/setMessageReaction") and "text" not in seen["body"]
    assert seen["body"]["chat_id"] == "42" and seen["body"]["message_id"] == 5
    assert seen["body"]["reaction"][0]["type"] == "emoji"
    assert by["padded keys"]["outcome"] == "started"            # a pasted newline is harmless
    assert by["padded keys"]["calls"][0]["auth"] == "Bearer dispatch-key"
    assert by["status"]["full"] == {"ok": True, "bot": True, "owner": True, "group": True, "mine": True,
                                    "dispatch": True}
    assert by["status"]["empty"] == {"ok": True, "bot": False, "owner": False, "group": False, "mine": False,
                                     "dispatch": False}
    # the app's code (2026-12-27): only to the owner, only where nobody else reads
    for where, chat in (("own group", "-77"), ("private chat", "42")):
        answer = by["app code, " + where]
        assert answer["outcome"] == "app code" and [c["body"]["chat_id"] for c in answer["calls"]] == [chat]
        assert re.search(r"<code>[0-9A-Z]{5}-[0-9A-Z]{5}</code>", answer["calls"][0]["body"]["text"])
    for where in ("big group", "stranger in the own group"):
        assert "<code>" not in json.dumps(by["app code, " + where])
    # the owner's group: any member; the answer goes to the group
    asked, seen = by["member asks"]["calls"]
    assert by["member asks"]["outcome"] == "started"
    assert asked["body"]["inputs"] == {"symbol": "AMD", "chat": "-555", "quiet": ""}
    assert seen["body"]["chat_id"] == "-555" and seen["url"].endswith("/setMessageReaction")
    # a ticker alone, like in the private chat; an unknown one gets no answer (quiet)
    for name, symbol in (("a ticker alone", "NVDA"), ("with its exchange", "NASDAQ:AMD"),
                         ("a phone's capital", "NVDA"), ("small letters", "BRK.B"), ("NICE in capitals", "NICE")):
        assert by[name]["outcome"] == "started", name
        assert by[name]["calls"][0]["body"]["inputs"] == {"symbol": symbol, "chat": "-555", "quiet": "true"}
    for name, symbol in (("shekel key", "AMD"), ("spaced", "MSFT"), ("mention", "TSLA")):
        assert by[name]["outcome"] == "started" and by[name]["calls"][0]["body"]["inputs"]["symbol"] == symbol, name
    assert by["unclear"]["outcome"] == "group help" and by["unclear"]["calls"][0]["body"]["chat_id"] == "-555"
    assert by["group help"]["outcome"] == "group help" and len(by["group help"]["calls"]) == 1
    assert by["group help"]["calls"][0]["body"]["chat_id"] == "-555" and "NVDA" in by["group help"]["calls"][0]["body"]["text"]
    assert by["refused"]["outcome"] == "dispatch failed (GitHub 401)"          # the log keeps the status
    refused = by["refused"]["calls"][1]["body"]["text"]
    assert "סליחה" in refused and "GitHub" not in refused and "401" not in refused
    assert by["thrown"]["status"] == 200                         # Telegram never retries
    # the owner's own group: list words start lists.yml, the rest works as in the big group
    for name, text in (("show", "רשימה"), ("add", "הוסף NVDA"), ("plus", "+nvda"), ("remove", "הסר AMD")):
        asked, seen = by["mine " + name]["calls"]
        assert by["mine " + name]["outcome"] == "list" and asked["url"].endswith("/lists.yml/dispatches"), name
        assert asked["body"]["inputs"] == {"text": text} and seen["body"]["chat_id"] == "-77", name
    assert by["mine own ticker"]["calls"][0]["body"]["inputs"] == {"symbol": "NVDA", "chat": "-77", "quiet": ""}
    assert by["mine own question"]["outcome"] == "asked" and by["mine own talk"]["outcome"] == "own group help"
    assert by["list words in the big group"]["outcome"] == "group conversation"
    # "מספר" in a new group: its number, to the owner only
    assert by["number"]["outcome"] == "group number" and len(by["number"]["calls"]) == 1
    assert by["number"]["calls"][0]["body"]["chat_id"] == "-88" and "-88" in by["number"]["calls"][0]["body"]["text"]
    assert not by["number, a stranger"]["calls"] and not by["number, the big group"]["calls"]
    assert by["own group not set"]["outcome"] == "private chat: off" and not by["own group not set"]["calls"]
    # a market question (owner, 2026-12-10): ask.yml answers it as a reply
    for name, chat, question in (("market question", "-555", "למה השוק יורד?"),
                                 ("stock question", "-555", "why is NVDA down ?!"),
                                 ("asked by name", "-555", "@ta_screener_alert_bot מה קורה היום?"),
                                 ("owner asks", "42", "מה קורה עם הנפט?")):
        asked, seen = by[name]["calls"]
        assert by[name]["outcome"] == "asked", name
        assert asked["url"].endswith("/actions/workflows/ask.yml/dispatches"), name
        assert asked["body"] == {"ref": "main", "inputs": {"question": question, "chat": chat, "message": "5"}}, name
        assert seen["url"].endswith("/setMessageReaction") and seen["body"]["chat_id"] == chat, name
    for name in ("members ask each other", "market talk"):
        assert by[name]["outcome"] == "group conversation" and not by[name]["calls"], name


def test_the_bot_is_pointed_at_the_webhook_with_the_derived_secret():
    sent = []
    bot = Telegram(TOKEN, 42, post=lambda m, p: sent.append((m, p)) or {"ok": True, "result": {}})
    bot.set_webhook("https://site.example/api/telegram/")
    method, params = sent[0]
    assert method == "setWebhook" and params["url"] == "https://site.example/api/telegram/"
    assert params["secret_token"] == webhook_secret(TOKEN) and len(params["secret_token"]) == 64
    assert json.loads(params["allowed_updates"]) == ["message"]
    assert webhook_secret(TOKEN) != webhook_secret(TOKEN[:-1] + "y")


def test_the_bot_sends_to_the_group_and_answers_where_it_was_asked(tmp_path, monkeypatch):
    import run
    import tascreen.analyst.request as request
    from tascreen import notify
    from tascreen.config import Settings

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.delenv("TELEGRAM_GROUP_ID", raising=False)
    assert notify.from_environment().chat_id == "42"
    monkeypatch.setenv("TELEGRAM_GROUP_ID", " -555\n")
    assert notify.from_environment().chat_id == "-555"               # everything goes to the group
    answered = []
    monkeypatch.setattr(request, "handle_request", lambda text, **kw: answered.append(kw["bot"].chat_id) or "sent")
    settings = Settings(root=tmp_path)
    for reply in ("", "42", "-555", "-999"):
        assert run.ci_analyze(settings, "NVDA", str(tmp_path / "kept"), 10, reply) == 0
    assert answered == ["-555", "42", "-555", "-555"]                  # an unknown chat: the group

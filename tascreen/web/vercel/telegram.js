// The Telegram bot's webhook, a Vercel function (chart analyst, stage T5, 2026-09-24).
// tascreen/web/export.py copies this file to api/telegram.js, the only thing deployed.
//
// The owner writes a symbol to the bot; Telegram posts the update here; this starts the
// analyst workflow on GitHub (which answers in the same chat within a minute) and marks
// the request with a 👀 reaction instead of a message (owner, 2026-09-29: no extra text).
// Guards: Telegram's secret header (an HMAC of the bot token: no extra secret to keep), the
// owner's own group with the bot (TELEGRAM_OWNER_GROUP_ID) and nothing else (owner, 2026-12-27:
// the big group's part was deleted), and a symbol pattern only. The analyses have a daily limit.
// It always answers 200, so Telegram never retries an update. The keys come from the deployment's
// run-time environment (vercel deploy -e ...), which webhook.yml and run.yml fill from the secrets.
"use strict";
const crypto = require("crypto");
const appAuth = require("./_app/auth.js");

const SYMBOL = /^\$?(?:[A-Za-z]{2,8}:)?[A-Za-z][A-Za-z0-9.\-]{0,9}$/;
const WORKFLOWS = "https://api.github.com/repos/twitx2003-rgb/ta-screener/actions/workflows/";
// The owner's own group (TELEGRAM_OWNER_GROUP_ID; owner, 2026-12-22: his stock lists leave
// TradingView): "רשימה", "הוסף NVDA", "הסר NVDA" start lists.yml (tascreen/market/lists.py).
const LIST = /^(?:\/?(?:רשימה|הרשימה|הרשימות|רשימות|lists?)\s*[?!.]*$|\/?(?:הוסף|תוסיף|להוסיף|הסר|תסיר|להסיר|מחק|תמחק|add|remove|delete)\s+\S|[+-]\s*\$?[A-Za-z])/i;
// The owner writes "מספר" in a new group with the bot: the number TELEGRAM_OWNER_GROUP_ID needs.
const NUMBER = /^\/?(?:מספר|id)$/i;
// The owner's app (2026-12-27): the code that opens it. Only to the owner, only in his own group or
// his private chat; not the English word, which is a ticker.
const APP = /^\/?(?:ה?אפליקציה|כניסה|קוד)[\s!.]*$/;
const SITE = "https://ta-screener.vercel.app/";
const OWN_HELP = "כאן מנהלים את הרשימות שלך: רשימה, הוסף NVDA, הסר NVDA. " +
  "אפשר גם לשלוח סימול לניתוח, או שאלה על השוק עם סימן שאלה.";
// A market question: a message that ends with a question mark (an Arabic one too: some keyboards).
// It starts ask.yml (tascreen/ask.py), which answers as a reply.
const QUESTION = /[?؟][\s"'.!]*$/;
const QUESTION_MAX = 300;
const SEEN = "👀";

function webhookSecret(botToken) {
  return crypto.createHmac("sha256", botToken).update("ta-screener telegram webhook").digest("hex");
}

function same(a, b) {
  const x = Buffer.from(String(a || "")), y = Buffer.from(String(b || ""));
  return x.length > 0 && x.length === y.length && crypto.timingSafeEqual(x, y);
}

async function say(token, chat, text, more = {}) {
  await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({chat_id: chat, text, ...more}),
  });
}

// the request's "seen" mark; a chat that allows no reactions just gets none
async function react(token, chat, messageId) {
  if (!messageId) return;
  await fetch(`https://api.telegram.org/bot${token}/setMessageReaction`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({chat_id: chat, message_id: messageId, reaction: [{type: "emoji", emoji: SEEN}]}),
  });
}

// The keys as pasted into GitHub's secrets: a trailing newline would change the HMAC.
function keys(env) {
  const clean = (name) => String(env[name] || "").trim();
  return {token: clean("TELEGRAM_BOT_TOKEN"), owner: clean("TELEGRAM_CHAT_ID"),
          mine: clean("TELEGRAM_OWNER_GROUP_ID"), dispatch: clean("GH_DISPATCH_TOKEN")};
}

// GET: which keys this deployment has (yes/no only, never a value), to check a deployment.
function status(env) {
  const k = keys(env);
  return {ok: true, bot: k.token.length > 0, owner: k.owner.length > 0,
          mine: k.mine.length > 0, dispatch: k.dispatch.length > 0};
}

async function handle(req, env) {
  const {token, owner, mine, dispatch} = keys(env);
  if (req.method !== "POST" || !token || !owner) return "not set up";
  if (!same((req.headers || {})["x-telegram-bot-api-secret-token"], webhookSecret(token))) return "bad secret";
  const message = (req.body && req.body.message) || {};
  const chat = String((message.chat || {}).id), from = (message.from || {});
  // direction marks a Hebrew keyboard (or a copied line) puts around a command or symbol
  const text = String(message.text || "").replace(/[\u200E\u200F\u202A-\u202E\u2066-\u2069]/g, "").trim();
  // "$NVDA", "$ NVDA", or the Hebrew keyboard's currency key: the shekel sign
  const asked = text.replace(/^[$₪]\s*/, "");
  if (String(from.id) === owner && APP.test(text) && (chat === owner || (mine && chat === mine))) {
    const code = appAuth.code(token, Date.now());
    await say(token, chat, `📱 הקוד לאפליקציה (לחיצה מעתיקה):\n<code>${code}</code>\n\nפותחים את ${SITE} ומדביקים. ` +
      "הקוד טוב ל-10 דקות לפחות. לא להעביר אותו לאף אחד.", {parse_mode: "HTML"});
    return "app code";
  }
  if (chat.startsWith("-") && chat !== mine && String(from.id) === owner && NUMBER.test(text)) {
    await say(token, chat, "המספר של הקבוצה הזאת:\n" + chat);
    return "group number";
  }
  if (!mine || chat !== mine) return "not the owner's group";
  if (from.is_bot) return "own group: a bot";
  if (LIST.test(text)) {
    return start(token, dispatch, chat, message.message_id, "lists.yml", {text: text.slice(0, QUESTION_MAX)});
  }
  if (isQuestion(text)) {
    return start(token, dispatch, chat, message.message_id, "ask.yml",
                 {question: text.slice(0, QUESTION_MAX), chat, message: String(message.message_id || "")});
  }
  if (!SYMBOL.test(asked)) {
    await say(token, chat, OWN_HELP);
    return "own group help";
  }
  return start(token, dispatch, chat, message.message_id, "analyst.yml",
               {symbol: asked.toUpperCase(), chat, quiet: ""});
}

function isQuestion(text) {
  return text.length >= 4 && text.length <= 2 * QUESTION_MAX && QUESTION.test(text);
}

// starts a workflow on GitHub and marks the request with 👀; "started" or "asked" for the log
async function start(token, dispatch, chat, messageId, workflow, inputs) {
  const started = await fetch(WORKFLOWS + workflow + "/dispatches", {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${dispatch}`,
      "Accept": "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "ta-screener-bot",
    },
    body: JSON.stringify({ref: "main", inputs}),
  });
  if (started.status === 204) {
    await react(token, chat, messageId);
    return {"ask.yml": "asked", "lists.yml": "list"}[workflow] || "started";
  }
  // a plain sorry in the chat; the status goes to the function's log (the returned outcome)
  const what = {"ask.yml": "לענות על השאלה", "lists.yml": "לעדכן את הרשימה"}[workflow] || "להפעיל את הניתוח";
  await say(token, chat, `סליחה, לא הצלחתי ${what} כרגע. נסו שוב מאוחר יותר.`);
  return `dispatch failed (GitHub ${started.status})`;
}

module.exports = async function telegram(req, res) {
  if (req.method === "GET") {
    res.status(200).json(status(process.env));
    return;
  }
  let outcome = "error";
  try {
    outcome = await handle(req, process.env);
  } catch (err) {
    outcome = `error: ${err && err.name}`;
  }
  console.log(`telegram webhook: ${outcome}`);
  res.status(200).json({ok: true});        // always 200: Telegram must not retry an update
};
module.exports.handle = handle;
module.exports.status = status;
module.exports.webhookSecret = webhookSecret;

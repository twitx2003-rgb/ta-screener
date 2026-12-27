// The Telegram bot's webhook, a Vercel function (chart analyst, stage T5, 2026-09-24).
// tascreen/web/export.py copies this file to api/telegram.js, the only thing deployed.
//
// The owner writes a symbol to the bot; Telegram posts the update here; this starts the
// analyst workflow on GitHub (which answers in the same chat within a minute) and marks
// the request with a 👀 reaction instead of a message (owner, 2026-09-29: no extra text).
// Guards: Telegram's secret header (an HMAC of the bot token: no extra secret to keep),
// the owner's private chat, or the owner's group (TELEGRAM_GROUP_ID; owner, 2026-09-29: any
// member may ask there, like in the private chat: a ticker in capitals, "NVDA", or "$nvda";
// the members' own conversation never starts an analysis, and an unknown capital word gets
// no answer), and a symbol pattern only. The analyses have a daily limit. It always answers
// 200, so Telegram never retries an update. The keys come from the deployment's run-time
// environment (vercel deploy -e ...), which webhook.yml and run.yml fill from the secrets.
"use strict";
const crypto = require("crypto");
const appAuth = require("./_app/auth.js");

const SYMBOL = /^\$?(?:[A-Za-z]{2,8}:)?[A-Za-z][A-Za-z0-9.\-]{0,9}$/;
const WORKFLOWS = "https://api.github.com/repos/twitx2003-rgb/ta-screener/actions/workflows/";
const HELP = "שלחו סימול של מניה, למשל NVDA, ותקבלו ניתוח טכני: גרף והסבר קצר. " +
  "אפשר גם לשאול על השוק, למשל: למה השוק יורד? לא ייעוץ השקעות.";
const GROUP_HELP = "כדי לקבל ניתוח טכני של מניה, כתבו רק את הסימול, למשל NVDA. " +
  "אפשר גם לשאול על השוק עם סימן שאלה, למשל: למה השוק יורד? " +
  "התשובה מגיעה לקבוצה תוך דקה-שתיים. לא ייעוץ השקעות.";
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
// A market question (owner, 2026-12-10: "I asked in the group why the market is falling and
// got no answer"): a message that ends with a question mark (an Arabic one too: some
// keyboards) and, in the group, names the market or a move ("למה השוק יורד?", "why is the
// Nasdaq down?"), or asks the bot by name. It starts ask.yml (tascreen/ask.py), which
// answers as a reply. The owner's private chat: any question.
const QUESTION = /[?؟][\s"'.!]*$/;
const QUESTION_MAX = 300;
const MARKET = new RegExp("שוק|בורס|מדד|נאסד|נסדק|אס אנד פי|דאו ג|וול סטריט|מניות|מניה|ראסל|ריבית|הפד|" +
  "יורד|יורדת|יורדים|יורדות|עולה|עולים|עולות|נופל|נופלת|צונח|קורס|מזנק|זינוק|ירידה|ירידות|עליות|עלייה|" +
  "\\b(?:market|stocks?|nasdaq|s&p|spy|qqq|dow|fed|down|up|falling|rising|dump|rally)\\b", "i");
const COMMAND = /^\/(start|help)(@\w+)?$/i;
// a ticker written alone in the group, in any case (a phone makes "nvda" "Nvda"): at most
// five letters, and a class letter or an exchange ("NVDA", "brk.b", "NASDAQ:NVDA")
const BARE = /^(?:[A-Za-z]{2,8}:)?[A-Za-z]{1,5}(?:[.\-][A-Za-z])?$/;
// what people write alone in a chat: in capitals, only these are not tickers...
const CAPS_WORDS = new Set(["OK", "LOL", "WOW", "YES", "NO", "HI", "OMG", "WTF", "BTW", "THX", "TNX", "GM", "GN",
                            "FYI", "ASAP", "IMO", "LMAO", "USA", "CEO"]);
// ...and in small letters these words too (some are tickers, like "now" or "all": in
// capitals, NOW and ALL ask for them)
const WORDS = new Set([...[...CAPS_WORDS].map((w) => w.toLowerCase()),
  "okay", "hey", "yeah", "yep", "nope", "bye", "sure", "what", "why", "how", "who", "when", "where", "wait",
  "nice", "cool", "good", "great", "fine", "done", "true", "same", "love", "haha", "sorry", "maybe", "bro",
  "dude", "man", "now", "all", "it", "on", "go", "up", "down", "top", "big", "buy", "sell", "hold", "long",
  "short", "the", "and", "yes", "wow", "thank", "thx", "pls", "plz", "please", "ok"]);

function chatWord(text) {
  return text === text.toUpperCase() ? CAPS_WORDS.has(text) : WORDS.has(text.toLowerCase());
}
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
          group: clean("TELEGRAM_GROUP_ID"), mine: clean("TELEGRAM_OWNER_GROUP_ID"),
          dispatch: clean("GH_DISPATCH_TOKEN")};
}

// GET: which keys this deployment has (yes/no only, never a value), to check a deployment.
function status(env) {
  const k = keys(env);
  return {ok: true, bot: k.token.length > 0, owner: k.owner.length > 0, group: k.group.length > 0,
          mine: k.mine.length > 0, dispatch: k.dispatch.length > 0};
}

async function handle(req, env) {
  const {token, owner, group, mine, dispatch} = keys(env);
  if (req.method !== "POST" || !token || !owner) return "not set up";
  if (!same((req.headers || {})["x-telegram-bot-api-secret-token"], webhookSecret(token))) return "bad secret";
  const message = (req.body && req.body.message) || {};
  const chat = String((message.chat || {}).id), from = (message.from || {});
  // direction marks a Hebrew keyboard (or a copied line) puts around a command or symbol
  const text = String(message.text || "").replace(/[\u200E\u200F\u202A-\u202E\u2066-\u2069]/g, "").trim();
  // "$NVDA", "$ NVDA", or the Hebrew keyboard's currency key: the shekel sign
  let asked = text.replace(/^[$₪]\s*/, "");
  let quiet = "";                       // "true": an unknown symbol gets no answer
  if (String(from.id) === owner && APP.test(text) && (chat === owner || (mine && chat === mine))) {
    const code = appAuth.code(token, Date.now());
    await say(token, chat, `📱 הקוד לאפליקציה (לחיצה מעתיקה):\n<code>${code}</code>\n\nפותחים את ${SITE} ומדביקים. ` +
      "הקוד טוב ל-10 דקות לפחות. לא להעביר אותו לאף אחד.", {parse_mode: "HTML"});
    return "app code";
  }
  if (mine && chat === mine) {
    // the owner's own group (only he and the bot): his lists, and what the big group may ask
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
  } else if (group && chat === group) {
    if (from.is_bot) return "group: a bot";
    // in the group a request is a ticker in capitals, "$NVDA" or "@bot NVDA"; anything
    // else is the members' talk
    const mention = text.match(/^@\w+bot\s+(\S+)$/i);
    if (mention) asked = mention[1];
    const request = Boolean(mention) || /^[$₪]\s*[A-Za-z]/.test(text) || /^@\w+bot\b/i.test(text);
    if (isQuestion(text) && (MARKET.test(text) || /^@\w+bot\b/i.test(text))) {
      return start(token, dispatch, chat, message.message_id, "ask.yml",
                   {question: text.slice(0, QUESTION_MAX), chat, message: String(message.message_id || "")});
    }
    if (COMMAND.test(text) || (request && !SYMBOL.test(asked))) {
      await say(token, chat, GROUP_HELP);
      return "group help";
    }
    if (!request) {
      if (!BARE.test(text) || chatWord(text)) return "group conversation";
      quiet = "true";
    }
  } else if (chat.startsWith("-") && String(from.id) === owner && NUMBER.test(text)) {
    await say(token, chat, "המספר של הקבוצה הזאת:\n" + chat);
    return "group number";
  } else if (group) {
    // owner, 2026-12-12: "no more messages in the private chat" - with a group set up the
    // bot answers only there; the private chat gets nothing, not even the help text
    return "private chat: off";
  } else if (chat !== owner || String(from.id) !== owner) {
    return "not the owner";
  } else if (!SYMBOL.test(asked)) {
    if (isQuestion(text)) {
      return start(token, dispatch, chat, message.message_id, "ask.yml",
                   {question: text.slice(0, QUESTION_MAX), chat, message: String(message.message_id || "")});
    }
    await say(token, owner, HELP);
    return "help";
  }
  return start(token, dispatch, chat, message.message_id, "analyst.yml",
               {symbol: asked.toUpperCase(), chat, quiet});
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
  // members get a plain sorry; the status goes to the function's log (the returned outcome)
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

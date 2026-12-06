const API_BASE = "";   // same origin. Set to your backend URL only if you host the frontend separately.

// Edit these to match your documents.
const SUGGESTIONS = [
  "What are the two kinds of loops?",
  "What does assembly language use?",
  "What are decision structures?",
];
const MAX_CHARS = 500;

const $ = (id) => document.getElementById(id);
const chatEl = $("chat");
const messagesEl = $("messages");
const emptyEl = $("empty");
const form = $("ask-form");
const input = $("question");
const sendBtn = $("ask-btn");
const statusEl = $("kb-status");
const statusPill = $("status-pill");
const counterEl = $("counter");

let busy = false;

initThemeToggle($("theme-toggle"));

// ---------- suggestions ----------
SUGGESTIONS.forEach((text) => {
  const card = document.createElement("button");
  card.type = "button";
  card.className = "suggestion";
  card.textContent = text;
  card.addEventListener("click", () => send(text));
  $("suggestions").append(card);
});

$("prompts-btn").addEventListener("click", () => {
  if (!SUGGESTIONS.length) return;
  input.value = SUGGESTIONS[Math.floor(Math.random() * SUGGESTIONS.length)];
  onInput();
  input.focus();
});

// ---------- rendering helpers ----------
function renderMarkdown(text) {
  const box = document.createElement("div");
  box.className = "prose";
  if (window.marked && window.DOMPurify) {
    box.innerHTML = DOMPurify.sanitize(marked.parse(text));   // sanitised: model output can't inject HTML
    box.querySelectorAll("table").forEach((table) => {        // wide tables scroll on their own
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      wrap.tabIndex = 0;
      wrap.setAttribute("role", "region");
      wrap.setAttribute("aria-label", "Table");
      table.replaceWith(wrap);
      wrap.append(table);
    });
  } else {
    box.textContent = text;
    box.style.whiteSpace = "pre-wrap";
  }
  return box;
}

function setConversationMode(on) {
  chatEl.classList.toggle("has-messages", on);
  emptyEl.hidden = on;
}

function scrollToRow(row, block) {
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  row.scrollIntoView({ behavior: calm ? "auto" : "smooth", block });
}

function addMessage(role) {
  setConversationMode(true);
  const row = document.createElement("div");
  row.className = `msg ${role}`;
  if (role === "assistant") {
    const avatar = document.createElement("div");
    avatar.className = "avatar";
    avatar.innerHTML = LOGO_SVG;   // static markup
    row.append(avatar);
  }
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  row.append(bubble);
  messagesEl.append(row);
  scrollToRow(row, "end");
  return { row, bubble };
}

function typingIndicator() {
  const wrap = document.createElement("div");
  wrap.className = "typing-row";
  wrap.setAttribute("role", "status");
  const dots = document.createElement("div");
  dots.className = "typing";
  dots.setAttribute("aria-hidden", "true");
  dots.innerHTML = "<span></span><span></span><span></span>";   // static markup, no user data
  const label = document.createElement("span");
  label.textContent = "Searching your documents…";
  wrap.append(dots, label);
  return wrap;
}

function actionButton(iconName, text, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "action-btn";
  const label = document.createElement("span");
  label.textContent = text;
  btn.append(icon(iconName), label);
  btn.addEventListener("click", onClick);
  return btn;
}

// "notes.pdf, pp. 12–13" → file name and page label; a source without pages stays whole.
function splitSource(source) {
  const match = /^(.*), (pp?\. \d+(?:–\d+)?)$/.exec(source);
  return match ? { name: match[1], pages: match[2] } : { name: source, pages: "" };
}

function sourceList(sources) {
  const list = document.createElement("ol");
  list.className = "sources";
  for (const source of sources) {
    const { name, pages } = splitSource(source);
    const item = document.createElement("li");
    const file = document.createElement("span");
    file.className = "source-name";
    file.textContent = name;            // textContent: file names can never inject HTML
    item.append(file);
    if (pages) {
      const flag = document.createElement("span");
      flag.className = "page-flag";
      flag.textContent = pages;
      item.append(" ", flag);
    }
    list.append(item);
  }
  return list;
}

function showAnswer(bubble, { answer, sources }) {
  bubble.replaceChildren(renderMarkdown(answer));

  const hasSources = !!(sources && sources.length);
  const meta = document.createElement("div");
  meta.className = "bubble-meta";
  if (hasSources) {
    const label = document.createElement("span");
    label.className = "meta-label";
    label.textContent = "Sources";
    meta.append(label);
  }

  const actions = document.createElement("div");
  actions.className = "meta-actions";
  const copy = actionButton("copy", "Copy", async () => {
    try {
      await navigator.clipboard.writeText(answer);
      copy.replaceChildren(icon("check"), Object.assign(document.createElement("span"), { textContent: "Copied" }));
      setTimeout(() => copy.replaceChildren(icon("copy"), Object.assign(document.createElement("span"), { textContent: "Copy" })), 1800);
    } catch {
      toast("Could not copy", "error");
    }
  });
  actions.append(copy);
  meta.append(actions);
  bubble.append(meta);
  if (hasSources) bubble.append(sourceList(sources));
}

function showError(bubble, row, question) {
  const box = document.createElement("div");
  box.className = "error-box";
  const text = document.createElement("span");
  text.textContent = "Could not reach the server";
  const retry = actionButton("refresh", "Try again", () => {
    const userRow = row.previousElementSibling;   // remove the failed exchange, then resend
    row.remove();
    if (userRow) userRow.remove();
    send(question);
  });
  retry.classList.add("outlined");
  box.append(icon("alert"), text, retry);
  bubble.replaceChildren(box);
}

// ---------- composer ----------
function setSending(on) {
  busy = on;
  setBusy(sendBtn, on);
  if (!on) onInput();
}

function onInput() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 200)}px`;
  const n = input.value.length;
  counterEl.textContent = n ? `${n}/${MAX_CHARS}` : "";
  counterEl.classList.toggle("near", n > MAX_CHARS * 0.9);
  sendBtn.classList.toggle("idle", input.value.trim().length < 3);
}

async function send(question) {
  question = question.trim();
  if (busy || question.length < 3) return;
  setSending(true);

  addMessage("user").bubble.textContent = question;
  input.value = "";
  onInput();

  const { row, bubble } = addMessage("assistant");
  bubble.append(typingIndicator());
  const wakeTimer = setTimeout(() => {
    const note = document.createElement("small");
    note.className = "wake-note";
    note.textContent = "Still working. A free server may be waking up (up to a minute).";
    bubble.append(note);
  }, 8000);

  try {
    const res = await fetch(`${API_BASE}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
      signal: AbortSignal.timeout ? AbortSignal.timeout(90000) : undefined,
    });
    if (!res.ok) throw new Error(`Server returned ${res.status}`);
    showAnswer(bubble, await res.json());
  } catch (err) {
    console.error(err);
    showError(bubble, row, question);
  } finally {
    clearTimeout(wakeTimer);
    setSending(false);
    scrollToRow(row, "start");   // the top of the answer, so it can be read from the beginning
    input.focus({ preventScroll: true });
  }
}

// ---------- events ----------
form.addEventListener("submit", (e) => {
  e.preventDefault();
  send(input.value);
});
input.addEventListener("input", onInput);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    form.requestSubmit();
  }
});
$("new-chat").addEventListener("click", () => {
  messagesEl.querySelectorAll(".msg").forEach((el) => el.remove());
  setConversationMode(false);
  input.focus();
});
$("focus-input").addEventListener("click", () => input.focus());
onInput();

// ---------- admin-only links ----------
// The session cookie is HttpOnly, so ask the server. Uses fetch, not api(): a 401 here is normal for
// visitors and must not redirect them to the login page.
async function showAdminLinks() {
  const link = $("eval-link");
  if (!link) return;   // an old cached index.html without the link
  try {
    const res = await fetch(`${API_BASE}/api/admin/session`, { cache: "no-store", credentials: "same-origin" });
    link.hidden = !res.ok;
  } catch {
    link.hidden = true;
  }
}
showAdminLinks();
// Coming back with the Back button restores the page from memory without re-running scripts,
// so check again (e.g. after signing in or out on another page).
window.addEventListener("pageshow", (e) => { if (e.persisted) showAdminLinks(); });

// ---------- server status (also warms up a sleeping free host) ----------
(async function checkServer() {
  const addBtn = statusPill.querySelector(".btn");
  addBtn.hidden = true;
  const set = (state, text) => {
    statusPill.className = `status-pill ${state}`;
    statusEl.textContent = text;
  };
  set("loading", "Connecting…");
  try {
    const data = await (await fetch(`${API_BASE}/health`)).json();
    if (data.chunks) {
      set("ok", "");
      const strong = document.createElement("strong");
      strong.textContent = formatCount(data.chunks);
      statusEl.append("Ready · ", strong, data.chunks === 1 ? " passage" : " passages");
    } else {
      set("warn", "No documents indexed yet");
      addBtn.hidden = false;
    }
  } catch {
    set("err", "Server unavailable. It may be waking up.");
  }
})();

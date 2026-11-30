const MAX_FILES = 20;
const MAX_BYTES = 5 * 1024 * 1024;
const ALLOWED = [".pdf", ".txt"];

const $ = (id) => document.getElementById(id);
const rowsEl = $("doc-rows");
const searchEl = $("search");
const fileInput = $("file");
const dropzone = $("dropzone");
const queuePanel = $("queue-panel");
const queueEl = $("queue");
const overallEl = $("overall");
const dialog = $("confirm-dialog");

let docs = [];
// { file, state, text, docType, reason }
// state: detecting → ready (admin can change the type) → queued → uploading → done | failed | skipped
let queue = [];
let uploading = false;
let detecting = false;
let docTypes = [{ id: "general", label: "General" }];   // replaced by the server's list on load
const typeLabel = (id) => (docTypes.find((t) => t.id === id) || { label: id || "General" }).label;
let pendingDelete = null;

initThemeToggle($("theme-toggle"));

async function loadDocs() {
  try {
    docs = await api("/documents");
    render();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ---------- document list ----------
function cell(text, className = "") {
  const td = document.createElement("td");
  td.textContent = text;            // textContent: file names can never inject HTML
  if (className) td.className = className;
  return td;
}

function fileCell(filename) {
  const td = document.createElement("td");
  td.className = "name";
  const wrap = document.createElement("div");
  wrap.className = "file-cell";
  const ext = (filename.split(".").pop() || "").toLowerCase();
  const badge = document.createElement("span");
  badge.className = `file-badge ${ext}`;
  badge.textContent = ext.toUpperCase().slice(0, 4) || "FILE";
  const name = document.createElement("span");
  name.textContent = filename;            // textContent: file names can never inject HTML
  wrap.append(badge, name);
  td.append(wrap);
  return td;
}

function docRow(d) {
  const tr = document.createElement("tr");
  tr.append(
    fileCell(d.filename),
    cell(typeLabel(d.doc_type), "col-hide"),
    cell(formatCount(d.chunk_count), "num col-hide"),
    cell(formatBytes(d.size_bytes), "num col-hide"),
    cell(new Date(d.uploaded_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }), "num col-hide")
  );
  const td = document.createElement("td");
  td.className = "actions";
  const del = document.createElement("button");
  del.type = "button";
  del.className = "btn btn-sm";
  del.setAttribute("aria-label", `Delete ${d.filename}`);
  const label = document.createElement("span");
  label.textContent = "Delete";
  del.append(icon("trash", 15), label);
  del.addEventListener("click", () => askDelete(d));
  td.append(del);
  tr.append(td);
  return tr;
}

function render() {
  $("stat-docs").textContent = formatCount(docs.length);
  $("stat-chunks").textContent = formatCount(docs.reduce((n, d) => n + d.chunk_count, 0));
  $("stat-size").textContent = formatBytes(docs.reduce((n, d) => n + d.size_bytes, 0));

  const term = searchEl.value.trim().toLowerCase();
  const shown = docs.filter((d) => d.filename.toLowerCase().includes(term));
  rowsEl.replaceChildren(...shown.map(docRow));
  $("empty-docs").hidden = docs.length > 0;
  $("no-match").hidden = !(docs.length > 0 && shown.length === 0);
}

// ---------- upload queue ----------
const PENDING = new Set(["detecting", "ready", "queued", "uploading"]);
const isPending = (q) => PENDING.has(q.state);
const PILL_TEXT = {
  detecting: "Detecting type…", ready: "Ready", queued: "Waiting", uploading: "Processing…",
  done: "Indexed", failed: "Failed", skipped: "Skipped",
};
const NAME_TAIL = 12;   // characters kept after the ellipsis in a long file name

function validate(file) {
  const name = file.name.toLowerCase();
  if (!ALLOWED.some((ext) => name.endsWith(ext))) return "Only PDF and TXT files are supported";
  if (file.size === 0) return "File is empty";
  if (file.size > MAX_BYTES) return `Too large (${formatBytes(file.size)}, max 5 MB)`;
  return null;
}

function addFiles(fileList) {
  const files = [...fileList];            // copy now: the input is reset right after this call
  if (!files.length) return;

  const known = new Set(docs.map((d) => d.filename.toLowerCase()));
  queue.filter(isPending).forEach((q) => known.add(q.file.name.toLowerCase()));

  let overflow = 0;
  for (const file of files) {
    if (queue.filter(isPending).length >= MAX_FILES) { overflow++; continue; }
    const problem = validate(file);
    if (problem) {
      queue.push({ file, state: "failed", text: problem });
    } else if (known.has(file.name.toLowerCase())) {
      queue.push({ file, state: "skipped", text: "Already uploaded. Delete it first to replace it." });
    } else {
      known.add(file.name.toLowerCase());
      queue.push({ file, state: "detecting", text: "", docType: "general", reason: "" });
    }
  }
  if (overflow) toast(`Only ${MAX_FILES} files at a time. ${overflow} not added.`, "error");
  renderQueue();
  detectTypes();
}

// Ask the server to guess each new file's type; the admin checks it before uploading.
async function detectTypes() {
  if (detecting) return;
  detecting = true;
  let item;
  while ((item = queue.find((q) => q.state === "detecting"))) {
    try {
      const body = new FormData();
      body.append("file", item.file);
      const result = await api("/documents/detect", { method: "POST", body });
      item.docType = result.doc_type;
      item.reason = `Detected: ${result.reason}`;
    } catch (err) {
      item.docType = "general";
      item.reason = `Could not detect the type (${err.message}). Defaulted to General.`;
    }
    item.state = "ready";
    renderQueue();
  }
  detecting = false;
  renderQueue();
}

function typeSelect(item) {
  const select = document.createElement("select");
  select.className = "input type-select";
  select.setAttribute("aria-label", `Document type for ${item.file.name}`);
  select.title = item.reason;
  for (const t of docTypes) {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.label;
    select.append(opt);
  }
  select.value = item.docType;
  select.addEventListener("change", () => { item.docType = select.value; });
  return select;
}

function renderQueue() {
  queuePanel.hidden = queue.length === 0;
  const finished = queue.filter((q) => !isPending(q)).length;
  overallEl.max = Math.max(queue.length, 1);
  overallEl.value = finished;
  $("queue-meta").textContent = `${finished} of ${queue.length} done`;

  const ready = queue.filter((q) => q.state === "ready").length;
  const startBtn = $("upload-start");
  startBtn.hidden = ready === 0;
  startBtn.disabled = detecting;
  startBtn.querySelector("span").textContent = `Upload ${plural(ready, "file")}`;

  for (const [item, row] of queueRows) {
    if (!queue.includes(item)) { row.li.remove(); queueRows.delete(item); }
  }
  for (const item of queue) {          // the queue only grows at the end, so appending keeps the order
    if (!queueRows.has(item)) queueRows.set(item, buildQueueRow(item));
    updateQueueRow(item, queueRows.get(item));
  }
}

// Rows are built once and updated in place: rebuilding them would close an open type menu and drop focus.
const queueRows = new Map();   // queue item → its elements

function textSpan(className, text) {
  const el = document.createElement("span");
  el.className = className;
  el.textContent = text;       // textContent: file names can never inject HTML
  return el;
}

function buildQueueRow(item) {
  const li = document.createElement("li");
  const chars = [...item.file.name];   // whole characters, so an emoji is never cut in half
  const cut = Math.max(0, chars.length - NAME_TAIL);
  const start = textSpan("fname-start", chars.slice(0, cut).join(""));
  const end = textSpan("fname-end", chars.slice(cut).join(""));
  start.setAttribute("aria-hidden", "true");
  end.setAttribute("aria-hidden", "true");
  const name = textSpan("fname", "");
  name.title = item.file.name;
  name.append(start, end, textSpan("sr-only", item.file.name));
  const pill = textSpan("pill", "");
  const note = textSpan("note", "");
  li.append(icon("file", 16), name, pill, note);
  queueEl.append(li);
  return { li, pill, note, select: null };
}

function updateQueueRow(item, row) {
  const text = PILL_TEXT[item.state];
  row.pill.className = `pill ${item.state}`;
  if (row.pill.textContent !== text) row.pill.textContent = text;

  const note = (item.state === "ready" ? item.reason : item.text) || "";
  row.note.className = `note ${item.state}`;
  row.note.hidden = !note;
  if (row.note.textContent !== note) row.note.textContent = note;

  const wanted = item.state === "ready";
  const stale = row.select && row.select.options.length !== docTypes.length;   // types arrived after the row
  if (row.select && (!wanted || stale)) { row.select.remove(); row.select = null; }
  if (wanted && !row.select) {
    row.select = typeSelect(item);
    row.pill.before(row.select);
  }
}

async function processQueue() {
  if (uploading) return;
  uploading = true;
  let ok = 0, failed = 0, item;

  while ((item = queue.find((q) => q.state === "queued"))) {   // one file at a time
    item.state = "uploading";
    renderQueue();
    try {
      const body = new FormData();
      body.append("file", item.file);
      body.append("doc_type", item.docType);
      const result = await api("/documents", { method: "POST", body });
      item.state = "done";
      item.text = `${typeLabel(result.doc_type)}, ${plural(result.chunk_count, "passage")}`;
      ok++;
    } catch (err) {
      item.state = "failed";
      item.text = err.message;
      failed++;
    }
    renderQueue();
  }

  uploading = false;
  await loadDocs();
  if (ok || failed) {
    toast(`${ok} uploaded${failed ? `, ${failed} failed` : ""}`, failed ? "error" : "success");
  }
}

$("upload-start").addEventListener("click", () => {
  queue.filter((q) => q.state === "ready").forEach((q) => { q.state = "queued"; });
  renderQueue();
  processQueue();
});

$("clear-finished").addEventListener("click", () => {
  queue = queue.filter(isPending);
  renderQueue();
});

// ---------- file picking and drag-and-drop ----------
fileInput.addEventListener("change", () => {
  addFiles(fileInput.files);
  fileInput.value = "";            // lets you pick the same file again later
});
["dragenter", "dragover"].forEach((type) =>
  dropzone.addEventListener(type, (e) => { e.preventDefault(); dropzone.classList.add("over"); })
);
["dragleave", "drop"].forEach((type) =>
  dropzone.addEventListener(type, (e) => { e.preventDefault(); dropzone.classList.remove("over"); })
);
dropzone.addEventListener("drop", (e) => addFiles(e.dataTransfer.files));
// Stop the browser from opening a file that is dropped outside the zone.
["dragover", "drop"].forEach((type) => window.addEventListener(type, (e) => e.preventDefault()));

// ---------- delete with confirmation ----------
function askDelete(doc) {
  pendingDelete = doc;
  $("confirm-text").textContent =
    `“${doc.filename}” and its ${plural(doc.chunk_count, "indexed passage")} will be removed. This cannot be undone.`;
  dialog.showModal();
}

$("confirm-cancel").addEventListener("click", () => dialog.close());

$("confirm-ok").addEventListener("click", async () => {
  const doc = pendingDelete;
  if (!doc) return;
  const btn = $("confirm-ok");
  setBusy(btn, true);
  try {
    await api(`/documents/${doc.id}`, { method: "DELETE" });
    pendingDelete = null;
    dialog.close();
    toast(`Deleted ${doc.filename}`, "success");
    await loadDocs();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    setBusy(btn, false);
  }
});

searchEl.addEventListener("input", render);

async function loadDocTypes() {
  try {
    docTypes = await api("/doc-types");
  } catch {
    /* keep the built-in default; uploads still work as General */
  }
}

loadDocTypes().then(loadDocs);

initLogout($("logout-btn"));
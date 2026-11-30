# doc-chat: context for code changes

A RAG chat app: admins upload PDFs/TXTs, users ask questions, Claude answers from retrieved chunks.
FastAPI backend in `src/`, plain HTML/JS frontend in `frontend/`, Firestore + Chroma storage.
Read this first; open only the files a change touches.

## Working rules (from the user)
- Propose first, with numbered options; build only what is approved.
- One feature at a time, then stop and summarise, unless the user says to run straight through.
- After any chunking or retrieval change, the user deletes and re-uploads documents and runs the
  Evaluation page. Change one thing at a time so score changes can be attributed.
- Don't commit or push unless asked.

## Modules (`src/`)
| File | Role | Key items |
|---|---|---|
| `api.py` | FastAPI app, startup, `/ask`, `/health`, serves `frontend/` | startup: `documents.rebuild_index()`, reranker warm-up (falls back to `hybrid`), `store.mark_interrupted_runs()` |
| `admin.py` | `/api/admin/*` routes, admin-only via `auth.require_admin` | login → Telegram OTP, documents (`GET`, `POST`, `POST /documents/detect`, `DELETE`), `GET /doc-types`, eval datasets/runs |
| `documents.py` | upload pipeline | `extract_pages`, `detect_type`, `add_document(filename, data, doc_type)`, `remove_document`, `rebuild_index`, `chunk_metadata`, `_upsert` |
| `chunking.py` | **pure** chunking (no Chroma/Firestore/Claude) | `chunk_document`, `chunk_pages`, `chunk_faq`, `detect_doc_type`, `heading_of`, `chunk_header`, `CHUNK_PROFILES`, embedder tokenizer (`count_tokens`) |
| `query.py` | retrieval + Claude call | `embedder`, `collection`, `KeywordIndex` (BM25 over header+text), `retrieve(question, mode)`, `build_prompt`, `answer_with_context`; `MODEL` |
| `retrieval.py` | **pure** retrieval blocks | `tokenize`, `BM25`, `reciprocal_rank_fusion`, `source_label`, `Reranker` (fastembed cross-encoder), `N_RESULTS=3` |
| `store.py` | Firestore access | collections `documents`, `chunks`, `eval_datasets`, `eval_runs`; JSON-text fields because Firestore can't nest lists |
| `evaluation.py` | grading + run orchestration | `check_retrieval` (hit@3, recall@10, MRR), `grade_answer`, `judge` (Claude), `run_set`; offline except `evaluate`/`run_set`/`judge` |
| `auth.py` / `otp.py` | Argon2 password + JWT cookie, rate limit / Telegram one-time code | |
| `cli.py` | `hash-password`, `link-telegram`, `upload-folder [data]`, `eval [options]` | |

Frontend: `index.html`+`app.js` (chat; source chips render `sources` strings as is),
`admin.html`+`admin.js` (library + upload queue), `eval.html`+`eval.js`, `common.js` (`api()`, `toast`, icons), `style.css` (tokens at top).

## Data flow
**Upload:** admin drops file → `POST /documents/detect` pre-selects a type (dropdown per file) →
"Upload N files" → `add_document` → `extract_pages` (PDF pages numbered from 1; TXT = one page `None`)
→ `chunk_document(pages, doc_type, embedder_token_spans)` → Firestore (`store.save_document`, the source
of truth) → Chroma (`_index`). If Chroma fails, the Firestore copy is deleted.

**Chunk dict:** `{text, page_start, page_end, section}`. Chroma id `"{doc_id}-{i}"`; metadata
`doc_id, source, chunk, header` plus `page_start/page_end/section` when not None (Chroma rejects None).

**Embedding:** vector = `embedder(header + "\n" + text)`, but `documents=` stores the text only.
The header stays out of the text on purpose: the eval matches keywords against passage text, so a
file name there would cause false hits.

**Startup:** `rebuild_index()` wipes Chroma and re-embeds every Firestore chunk (older chunks
without page/section get a file-name-only header).

**Question:** `retrieve()`: vector top 20 (+ BM25 top 20, fused by RRF in hybrid modes) → optional
cross-encoder rerank of the top 10 → best 3 → `build_prompt` labels each `[Source: file.pdf, p. 12]`
→ Claude. `sources` = unique `source_label`s, best first.

## Chunking facts
- Embedder: Chroma default all-MiniLM-L6-v2. It reads **256 tokens** (254 + [CLS]/[SEP]) and silently drops the rest.
- `CHUNK_TOKENS=200`, `OVERLAP_TOKENS=30`, `HEADER_BUDGET=24`; an assert keeps size + header ≤ 254. Every profile must fit too.
- Token counts use the embedder's own `tokenizer.json`, with truncation and padding switched **off** (the file ships with both set to 128).
- Packing: whole sentences, then a sentence's lines, then fixed token cuts. Overlap = the trailing whole sentences that fit in 30 tokens.
- Headings are guessed from line shape (pypdf has no font info). Markdown `#` counts only in TXT; in PDFs it's usually a code comment.
- Types: `general` (sentence packing) and `faq` (one Q&A per chunk, no overlap). Detection: ≥3 question lines and ≥25% of lines. Add a type in `CHUNK_PROFILES` (+ branch in `chunk_document`) and the admin dropdown picks it up.
- The original file isn't kept, so changing a document's type means deleting it and uploading it again.

## Run
- Tests (offline, fast): `.\.venv\Scripts\python.exe -m pytest tests/`. `test_chunking.py` uses a whitespace tokenizer; one test uses the real tokenizer if it's cached.
- Server: `uvicorn api:app --app-dir src` from the repo root (Chroma lives in `./chroma_db`).
- Eval from terminal: `python src/cli.py eval -h`. Question sets: `tests/questions.json`, `tests/et0736_questions.json`.
- Sample doc (git-ignored): `data/Python_Course Notes.pdf` (378 pages, about 630 chunks).
- `.env` keys: `ANTHROPIC_API_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH`, `JWT_SECRET`, `TELEGRAM_BOT_TOKEN`, `ADMIN_TELEGRAM_HANDLE`, `TELEGRAM_ADMIN_CHAT_ID`; optional `RETRIEVAL_MODE`, `RERANK_CANDIDATES`, `RERANK_MODEL`, `FIREBASE_KEY_PATH` / `FIREBASE_CREDENTIALS_JSON`, `COOKIE_SECURE`.

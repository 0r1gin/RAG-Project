import io
import os
import uuid

from pypdf import PdfReader

import store
from chunking import (CHUNK_PROFILES, DEFAULT_DOC_TYPE, chunk_document, chunk_header, detect_doc_type,
                      embedder_token_spans, embedding_text)
from query import collection, embedder, keyword_index

ALLOWED_EXTENSIONS = {".pdf", ".txt"}
MAX_BYTES = 5 * 1024 * 1024   # 5 MB


def extract_pages(filename: str, data: bytes) -> list[tuple]:
    """[(page number, text)] for a PDF (numbered from 1); [(None, text)] for a text file."""
    if filename.lower().endswith(".pdf"):
        reader = PdfReader(io.BytesIO(data))
        return [(i, page.extract_text() or "") for i, page in enumerate(reader.pages, start=1)]
    return [(None, data.decode("utf-8", errors="ignore"))]


def chunk_metadata(doc_id: str, source: str, i: int, chunk: dict) -> dict:
    """Chroma metadata for one chunk. Optional keys are left out when unknown: Chroma rejects None."""
    meta = {"doc_id": doc_id, "source": source, "chunk": i,
            "header": chunk_header(source, chunk.get("section"), embedder_token_spans)}
    for key in ("page_start", "page_end", "section"):
        if chunk.get(key) is not None:
            meta[key] = chunk[key]
    return meta


def _upsert(ids: list[str], texts: list[str], metas: list[dict]):
    """Store each chunk's text as is, but embed it with its header line above it, so a small
    chunk keeps its context. The header stays out of the text: the evaluation looks for
    keywords in passage text, and a file name there would count as a false match."""
    vectors = embedder([embedding_text(m["header"], t) for t, m in zip(texts, metas)])
    collection.upsert(ids=ids, documents=texts, metadatas=metas, embeddings=vectors)


def _index(doc_id: str, filename: str, chunks: list[dict]):
    _upsert(
        ids=[f"{doc_id}-{i}" for i in range(len(chunks))],
        texts=[c["text"] for c in chunks],
        metas=[chunk_metadata(doc_id, filename, i, c) for i, c in enumerate(chunks)],
    )
    keyword_index.invalidate()


def _read(filename: str, data: bytes) -> tuple[str, list[tuple]]:
    """Validated base name and extracted pages. Raises ValueError with a message for the admin."""
    filename = os.path.basename(filename)
    if os.path.splitext(filename)[1].lower() not in ALLOWED_EXTENSIONS:
        raise ValueError("Only .pdf and .txt files are allowed")
    try:
        return filename, extract_pages(filename, data)
    except Exception:
        raise ValueError("Could not read that file. Is it a valid PDF or text file?")


def doc_types() -> list[dict]:
    return [{"id": k, "label": v["label"]} for k, v in CHUNK_PROFILES.items()]


def detect_type(filename: str, data: bytes) -> dict:
    """The admin page asks this before uploading, to pre-select each file's type. Stores nothing."""
    _, pages = _read(filename, data)
    doc_type, reason = detect_doc_type(pages)
    return {"doc_type": doc_type, "reason": reason}


def add_document(filename: str, data: bytes, doc_type: str = DEFAULT_DOC_TYPE) -> dict:
    if doc_type not in CHUNK_PROFILES:
        raise ValueError(f"Unknown document type {doc_type!r}")
    filename, pages = _read(filename, data)
    chunks = chunk_document(pages, doc_type, embedder_token_spans)
    if not chunks:
        raise ValueError("No text could be extracted (scanned PDFs need OCR first)")

    doc_id = uuid.uuid4().hex
    store.save_document(doc_id, filename, len(data), chunks, doc_type)
    try:
        _index(doc_id, filename, chunks)
    except Exception:
        store.delete_document(doc_id)   # don't leave Firestore and Chroma out of sync
        raise
    return {"id": doc_id, "filename": filename, "chunk_count": len(chunks), "doc_type": doc_type}


def remove_document(doc_id: str) -> bool:
    found = store.delete_document(doc_id)
    collection.delete(where={"doc_id": doc_id})
    keyword_index.invalidate()
    return found


def rebuild_index() -> int:
    """Make Chroma match Firestore exactly. Runs at every server start."""
    existing = collection.get()["ids"]
    if existing:
        collection.delete(ids=existing)

    ids, texts, metas = [], [], []
    for chunk_id, c in store.all_chunks():   # older chunks may lack page/section: they get the file name only
        ids.append(chunk_id)
        texts.append(c["text"])
        metas.append(chunk_metadata(c["doc_id"], c["source"], c["chunk"], c))

    for i in range(0, len(ids), 500):
        _upsert(ids[i:i + 500], texts[i:i + 500], metas[i:i + 500])
    keyword_index.invalidate()
    return len(ids)

"""Splitting document text into chunks for indexing.

Sizes are counted in the embedder's own tokens, because that is what limits how much
of a chunk shapes its vector. The chunking functions take the tokenizer as a parameter
(a function returning each token's character span), so they can be unit-tested without
downloading a model. documents.py passes embedder_token_spans.
"""
import os
import re
import threading
from typing import Callable, Optional

# all-MiniLM-L6-v2 reads 256 tokens including [CLS] and [SEP]; anything after that is
# silently dropped and never shapes the chunk's vector.
EMBEDDER_MAX_TOKENS = 254
HEADER_BUDGET = 24     # kept free for the "file — section" line embedded above each chunk
CHUNK_TOKENS = 200     # embedder tokens per chunk
OVERLAP_TOKENS = 30    # tokens shared by neighbouring chunks, so no sentence is lost at a cut
assert CHUNK_TOKENS + HEADER_BUDGET <= EMBEDDER_MAX_TOKENS, "chunks would be truncated by the embedder"

TokenSpans = Callable[[str], list[tuple[int, int]]]   # text -> [(start, end) per token]


# A sentence ends at . ! or ? followed by whitespace and a capital, digit or opening quote/bracket.
# Requiring the capital keeps "e.g. this" and "x.append()" in one piece.
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])")
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def _squash(text: str) -> str:
    return " ".join(text.split())


def split_sentences(text: str) -> list[str]:
    """Sentences, with line breaks kept inside each one (they are a fallback split point)."""
    out = []
    for paragraph in _PARAGRAPH_BREAK.split(text):
        out.extend(s.strip() for s in _SENTENCE_END.split(paragraph) if s.strip())
    return out


def _split_by_tokens(text: str, token_spans: TokenSpans, size: int) -> list[str]:
    """Last resort for a single line longer than a chunk: cut it every `size` tokens."""
    spans = token_spans(text)
    return [text[spans[i][0]:spans[min(i + size, len(spans)) - 1][1]] for i in range(0, len(spans), size)]


def _units(text: str, token_spans: TokenSpans, size: int) -> list[tuple[str, int]]:
    """Pieces no longer than `size` tokens, as (text, token count): whole sentences where
    possible, else the sentence's lines (code, tables), else fixed token cuts."""
    units = []
    for sentence in split_sentences(text):
        flat = _squash(sentence)
        n = len(token_spans(flat))
        if n <= size:
            units.append((flat, n))
            continue
        for line in sentence.splitlines():
            line = _squash(line)
            if not line:
                continue
            m = len(token_spans(line))
            if m <= size:
                units.append((line, m))
            else:
                units.extend((p, len(token_spans(p))) for p in _split_by_tokens(line, token_spans, size))
    return units


# ---------------- section titles ----------------
# pypdf gives no font sizes, so headings are guessed from the shape of a line. A wrong guess
# only changes the header embedded with a chunk; the chunk's text is never altered.
_MARKDOWN = re.compile(r"^#{1,6}\s+(\S.*)$")
_MULTI_NUMBER = re.compile(r"^[1-9]\d?(\.\d+)+\.?\s+[A-Z]")              # "2.1 Routing", "1.2.5 Python"
_KEYWORD_NUMBER = re.compile(r"^(chapter|section|part|unit|topic|module|lesson)\s+[\dIVX]+\b", re.I)
_SINGLE_NUMBER = re.compile(r"^[1-9]\d?\.?\s+(\S.*)$")                    # "3 Decision Structures"
_NOT_A_HEADING = re.compile(r"[=(){}\[\]<>;\"`]|\.\.|^>>>")              # code, dot leaders, prompts


def heading_of(line: str, allow_markdown: bool = False) -> Optional[str]:
    """The section title if this line looks like a heading, else None."""
    line = _squash(line)
    if allow_markdown:
        m = _MARKDOWN.match(line)
        if m:
            return m.group(1).strip()
    words = line.split()
    if not 1 <= len(words) <= 10 or len(line) > 80 or line[-1] in ".,;:?!#" or _NOT_A_HEADING.search(line):
        return None
    if _MULTI_NUMBER.match(line) or _KEYWORD_NUMBER.match(line):
        return line
    m = _SINGLE_NUMBER.match(line)
    if m:   # numbered list items ("1. Open the file") are mostly lower case; headings are title case
        alpha = [w for w in m.group(1).split() if w[0].isalpha()]
        return line if alpha and 2 * sum(w[0].isupper() for w in alpha) >= len(alpha) else None
    letters = re.sub(r"[^A-Za-z]", "", line)
    if len(letters) >= 5 and letters.isupper():   # "INTRODUCTION TO NETWORKS"
        return line
    return None


def _sections(pages: list[tuple[Optional[int], str]]) -> list[tuple[Optional[int], Optional[str], str]]:
    """Cut each page where a heading starts: [(page, section title in force, text)].
    A title stays in force across pages until the next heading. Markdown '#' headings
    count only in text files, because in PDFs they are usually code comments."""
    out, section = [], None
    for page, text in pages:
        lines: list[str] = []
        for line in text.splitlines():
            title = heading_of(line, allow_markdown=page is None)
            if title:
                if lines:
                    out.append((page, section, "\n".join(lines)))
                lines, section = [], title
            lines.append(line)   # the heading line stays in the chunk text too
        if lines:
            out.append((page, section, "\n".join(lines)))
    return out


def chunk_header(source: str, section: Optional[str], token_spans: TokenSpans,
                 budget: int = HEADER_BUDGET) -> str:
    """'networking.pdf — 3.2 Routing Tables', cut to fit `budget` tokens. Embedded above
    the chunk so a small chunk keeps its context; never stored in the chunk's text."""
    header = f"{source} — {section}" if section else source
    spans = token_spans(header)
    return header if len(spans) <= budget else header[:spans[budget - 1][1]]


def embedding_text(header: str, text: str) -> str:
    return f"{header}\n{text}"


# ---------------- packing ----------------
Unit = tuple[str, int, Optional[int], Optional[str]]   # (text, token count, page or None, section or None)


def _pack(units: list[Unit], size: int, overlap: int) -> list[list[Unit]]:
    """Pack units into chunks of up to `size` tokens.

    Each chunk after the first starts with the previous chunk's last units, as many as fit
    in `overlap` tokens. A chunk is only started when there is a new unit to put in it, so
    the last chunk is never just a tail the previous one already covered.
    """
    chunks: list[list[Unit]] = []
    current: list[Unit] = []
    used = 0
    for unit in units:
        n = unit[1]
        if current and used + n > size:
            chunks.append(current)
            carried, carried_tokens = [], 0
            for prev in reversed(current):
                if carried_tokens + prev[1] > overlap:
                    break
                carried.insert(0, prev)
                carried_tokens += prev[1]
            while carried and carried_tokens + n > size:   # never let the overlap push a chunk over size
                carried_tokens -= carried.pop(0)[1]
            current, used = carried, carried_tokens
        current.append(unit)
        used += n
    if current:
        chunks.append(current)
    return chunks


def chunk_pages(pages: list[tuple[Optional[int], str]], token_spans: TokenSpans,
                size: int = CHUNK_TOKENS, overlap: int = OVERLAP_TOKENS) -> list[dict]:
    """Pack whole sentences into chunks of up to `size` tokens, remembering pages and sections.

    pages is [(page number or None, text)]. Returns dicts with text, page_start, page_end
    (both None when the source has no pages) and section (the title covering most of the
    chunk, or None). Sentences are split per page and per section, so a sentence that runs
    over a page break counts as two. Whitespace inside each chunk is collapsed.
    """
    units = [(text, n, page, section)
             for page, section, part in _sections(pages)
             for text, n in _units(part, token_spans, size)]
    out = []
    for c in _pack(units, size, overlap):
        page_nums = [u[2] for u in c if u[2] is not None]
        weight: dict[Optional[str], int] = {}
        for u in c:
            weight[u[3]] = weight.get(u[3], 0) + u[1]
        out.append({
            "text": " ".join(u[0] for u in c),
            "page_start": min(page_nums) if page_nums else None,
            "page_end": max(page_nums) if page_nums else None,
            "section": max(weight, key=weight.get),
        })
    return out


def chunk_text(text: str, token_spans: TokenSpans,
               size: int = CHUNK_TOKENS, overlap: int = OVERLAP_TOKENS) -> list[str]:
    """chunk_pages for plain text with no pages; returns only the chunk texts."""
    return [c["text"] for c in chunk_pages([(None, text)], token_spans, size, overlap)]


# ---------------- the embedder's tokenizer ----------------
_tokenizer = None
_lock = threading.Lock()


def _load_tokenizer():
    """The tokenizer of Chroma's default embedder (all-MiniLM-L6-v2), with no length limit.

    Chroma's own copy truncates at 256 tokens and tokenizer.json pads/truncates at 128,
    so both are switched off here; otherwise every long text would count as the limit.
    """
    global _tokenizer
    with _lock:
        if _tokenizer is None:
            from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2
            from tokenizers import Tokenizer
            ef = ONNXMiniLM_L6_V2()
            ef._download_model_if_not_exists()   # no-op once the model is cached
            tok = Tokenizer.from_file(os.path.join(ef.DOWNLOAD_PATH, ef.EXTRACTED_FOLDER_NAME, "tokenizer.json"))
            tok.no_truncation()
            tok.no_padding()
            _tokenizer = tok
    return _tokenizer


def embedder_token_spans(text: str) -> list[tuple[int, int]]:
    return _load_tokenizer().encode(text, add_special_tokens=False).offsets


def count_tokens(text: str) -> int:
    return len(embedder_token_spans(text))


# ---------------- document types ----------------
# Every profile stays within the embedder limit above, so types differ in how text is grouped,
# not in going past 200 tokens. Add a type here and the admin page offers it automatically.
CHUNK_PROFILES = {
    "general": {"label": "General", "size": CHUNK_TOKENS, "overlap": OVERLAP_TOKENS},
    "faq": {"label": "FAQ / Q&A", "size": CHUNK_TOKENS, "overlap": 0},   # one question and its answer per chunk
}
DEFAULT_DOC_TYPE = "general"
_QUESTION = re.compile(r"^(q|question)\s*\d*\s*[:.)]\s+\S", re.I)


def is_question(line: str) -> bool:
    line = line.strip()
    return bool(line) and len(line.split()) <= 40 and (line.endswith("?") or bool(_QUESTION.match(line)))


def detect_doc_type(pages: list[tuple[Optional[int], str]]) -> tuple[str, str]:
    """Guess the document type from its text. Returns (type, a short reason for the admin)."""
    lines = [line for _, text in pages for line in text.splitlines() if line.strip()]
    questions = sum(is_question(line) for line in lines)
    if lines and questions >= 3 and questions / len(lines) >= 0.25:
        return "faq", f"{questions} of {len(lines)} lines are questions"
    if not lines:
        return DEFAULT_DOC_TYPE, "no text found"
    return DEFAULT_DOC_TYPE, f"mostly prose ({questions} of {len(lines)} lines are questions)"


def _faq_blocks(pages: list[tuple[Optional[int], str]]) -> list[list[tuple[Optional[int], str]]]:
    """Group lines into blocks that each start at a question: [[(page, line), ...], ...].
    Consecutive question lines stay together (a question asked two ways, or a wrapped one)."""
    blocks, current = [], []
    for page, text in pages:
        for line in text.splitlines():
            if not line.strip():
                continue
            if is_question(line) and current and not all(is_question(l) for _, l in current):
                blocks.append(current)
                current = []
            current.append((page, line))
    if current:
        blocks.append(current)
    return blocks


def chunk_faq(pages: list[tuple[Optional[int], str]], token_spans: TokenSpans,
              size: int = CHUNK_TOKENS) -> list[dict]:
    """One chunk per question and answer. A pair longer than `size` falls back to sentence packing."""
    out = []
    for block in _faq_blocks(pages):
        by_page: list[tuple[Optional[int], str]] = []
        for page, line in block:
            if by_page and by_page[-1][0] == page:
                by_page[-1] = (page, by_page[-1][1] + "\n" + line)
            else:
                by_page.append((page, line))
        out.extend(chunk_pages(by_page, token_spans, size=size, overlap=0))
    return out


def chunk_document(pages: list[tuple[Optional[int], str]], doc_type: str, token_spans: TokenSpans) -> list[dict]:
    profile = CHUNK_PROFILES[doc_type]
    if doc_type == "faq":
        return chunk_faq(pages, token_spans, size=profile["size"])
    return chunk_pages(pages, token_spans, size=profile["size"], overlap=profile["overlap"])

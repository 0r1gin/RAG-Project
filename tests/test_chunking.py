"""Unit tests for chunking. No network, Chroma or Claude needed.

The chunker takes a tokenizer as a parameter; these tests pass a whitespace one,
so one "token" is one word and the expected numbers are easy to read.
"""
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from chunking import chunk_text, split_sentences  # noqa: E402


def word_spans(text: str) -> list[tuple[int, int]]:
    return [m.span() for m in re.finditer(r"\S+", text)]


def words(n: int) -> str:
    return " ".join(f"w{i}" for i in range(n))


def sentences(n: int, words_each: int = 6) -> list[str]:
    filler = " ".join(["word"] * (words_each - 2))   # "Sentence", "{i}", then filler: words_each tokens
    return [f"Sentence {i} {filler}." for i in range(n)]


def sents_of(chunk_str: str) -> list[str]:
    return re.split(r"(?<=\.) ", chunk_str)


def chunk(text, size=400, overlap=50):
    return chunk_text(text, word_spans, size=size, overlap=overlap)


# ---------------- basics ----------------
def test_empty_text_gives_no_chunks():
    assert chunk("") == []
    assert chunk("   \n ") == []


def test_short_text_is_one_chunk():
    assert chunk("One sentence. Two sentences.") == ["One sentence. Two sentences."]


def test_whitespace_is_collapsed():
    assert chunk("a\n\nb   c\td") == ["a b c d"]


# ---------------- sentence packing ----------------
def test_chunks_respect_the_token_limit():
    for c in chunk(" ".join(sentences(500)), size=50, overlap=10):
        assert len(c.split()) <= 50


def test_chunks_start_and_end_on_sentence_boundaries():
    all_sents = set(sentences(300))
    for c in chunk(" ".join(sentences(300)), size=50, overlap=10):
        assert set(sents_of(c)) <= all_sents


def test_every_sentence_appears():
    joined = " ".join(chunk(" ".join(sentences(300)), size=50, overlap=10))
    assert all(s in joined for s in sentences(300))


def test_next_chunk_starts_with_the_last_sentence_of_the_previous_one():
    chunks = chunk(" ".join(sentences(100)), size=50, overlap=10)   # 6-token sentences: 1 fits the overlap
    assert len(chunks) > 1
    for a, b in zip(chunks, chunks[1:]):
        assert sents_of(b)[0] == sents_of(a)[-1]


@pytest.mark.parametrize("n", range(1, 120, 3))
def test_no_chunk_is_fully_inside_the_previous_one(n):
    # Change 2: a 380-word file used to give a second chunk that only repeated the first one's tail.
    chunks = chunk(" ".join(sentences(n)), size=50, overlap=10)
    for a, b in zip(chunks, chunks[1:]):
        assert not set(sents_of(b)) <= set(sents_of(a))


def test_abbreviations_and_code_do_not_end_a_sentence():
    text = "Use a list, e.g. this one. Call x.append(1) to add. Done!"
    assert split_sentences(text) == ["Use a list, e.g. this one.", "Call x.append(1) to add.", "Done!"]


def test_sentences_continue_across_pdf_line_wraps():
    assert chunk("The CPU runs\ninstructions. Memory\nstores data.") == ["The CPU runs instructions. Memory stores data."]
    assert split_sentences("The CPU runs\ninstructions. Memory\nstores data.") == [
        "The CPU runs\ninstructions.", "Memory\nstores data."]


# ---------------- fallbacks for text without sentences ----------------
def test_long_sentence_is_split_at_its_line_breaks():
    code = "\n".join(f"line{i} = value{i}" for i in range(30))   # 90 tokens, no full stop
    chunks = chunk(code, size=20, overlap=0)
    assert all(len(c.split()) <= 20 for c in chunks)
    assert all(c.startswith("line") and c.split()[-1].startswith("value") for c in chunks)


def test_single_overlong_line_is_cut_by_tokens():
    chunks = chunk(words(450), size=100, overlap=10)
    assert all(len(c.split()) <= 100 for c in chunks)
    assert " ".join(chunks).split() == words(450).split()


def test_cuts_inside_words_are_exact_slices():
    # Sub-word tokens: each token is 2 characters, so cuts can fall inside words.
    two_chars = lambda t: [(i, min(i + 2, len(t))) for i in range(0, len(t), 2)]
    assert chunk_text("abcdefghijklmnop", two_chars, size=3, overlap=1) == ["abcdef", "ghijkl", "mnop"]


# ---------------- the real embedder tokenizer (only if already downloaded) ----------------
_CACHED = Path(os.path.expanduser("~/.cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx/tokenizer.json"))


@pytest.mark.skipif(not _CACHED.exists(), reason="Chroma's embedder model is not downloaded")
def test_real_tokenizer_counts_past_the_embedder_limit():
    from chunking import count_tokens
    assert count_tokens("networking " * 1000) >= 1000   # not capped at 128 or 256
    assert count_tokens("hello world") == 2              # no [CLS]/[SEP] added


# ---------------- page numbers ----------------
def test_chunks_remember_their_pages():
    from chunking import chunk_pages
    pages = [(1, " ".join(sentences(8))), (2, " ".join(sentences(8))), (3, "Last page.")]
    chunks = chunk_pages(pages, word_spans, size=30, overlap=6)
    assert chunks[0]["page_start"] == 1
    assert any(c["page_start"] == 1 and c["page_end"] == 2 for c in chunks)   # one chunk spans the break
    assert chunks[-1]["page_end"] == 3
    assert all(c["page_start"] <= c["page_end"] for c in chunks)


def test_text_without_pages_has_no_page_numbers():
    from chunking import chunk_pages
    assert chunk_pages([(None, "Just text.")], word_spans) == [
        {"text": "Just text.", "page_start": None, "page_end": None, "section": None}]


# ---------------- section titles and headers ----------------
from chunking import chunk_header, chunk_pages, heading_of  # noqa: E402


@pytest.mark.parametrize("line", [
    "2.1 Routing Tables", "1.2.5 Python Overloaded Function", "Chapter 3: Loop Structures",
    "Section IV", "3 Decision Structures", "INTRODUCTION TO NETWORKS",
])
def test_heading_shapes_are_detected(line):
    assert heading_of(line) == line


@pytest.mark.parametrize("line", [
    "1. Open the file and read it",            # list item: mostly lower case
    "0.0 is Positive and Even",                # program output
    "The CPU runs instructions.",              # sentence
    "MAX_SIZE = 10",                           # code
    ">>> print(x)",
    "Table 2.2 Some math functions.........",  # table-of-contents dot leaders
    "x " * 12,                                 # too long
    "# handle option 0",                       # comment, Markdown not allowed (PDF)
])
def test_non_headings_are_ignored(line):
    assert heading_of(line) is None


def test_markdown_headings_only_when_allowed():
    assert heading_of("## Getting Started", allow_markdown=True) == "Getting Started"
    assert heading_of("## Getting Started") is None


def test_chunks_carry_the_section_covering_most_of_them():
    pages = [(1, "1.1 Loops\n" + " ".join(sentences(10))), (2, "1.2 Functions\n" + " ".join(sentences(10)))]
    chunks = chunk_pages(pages, word_spans, size=30, overlap=0)
    assert chunks[0]["section"] == "1.1 Loops"
    assert chunks[-1]["section"] == "1.2 Functions"
    assert "1.1 Loops" in chunks[0]["text"]   # the heading line stays in the text


def test_section_carries_over_to_the_next_page():
    chunks = chunk_pages([(1, "2.1 Routing Tables\nIntro."), (2, " ".join(sentences(10)))], word_spans, size=30)
    assert {c["section"] for c in chunks} == {"2.1 Routing Tables"}


def test_header_is_file_and_section_cut_to_budget():
    assert chunk_header("net.pdf", "2.1 Routing", word_spans) == "net.pdf — 2.1 Routing"
    assert chunk_header("net.pdf", None, word_spans) == "net.pdf"
    long = chunk_header("net.pdf", " ".join(f"s{i}" for i in range(50)), word_spans, budget=5)
    assert long == "net.pdf — s0 s1 s2"


# ---------------- document types ----------------
from chunking import CHUNK_PROFILES, chunk_document, chunk_faq, detect_doc_type  # noqa: E402

FAQ = """Frequently asked questions
How do I reset my password?
Open Settings and choose Reset. A link is emailed to you.
Can I change my username?
No. Usernames are permanent.
Q: Is there a mobile app?
Yes, for iOS and Android.
What does it cost?
Is there a free tier?
The basic plan is free. Pro costs $5 a month."""


def test_faq_is_detected():
    doc_type, reason = detect_doc_type([(1, FAQ)])
    assert doc_type == "faq"
    assert reason == "5 of 10 lines are questions"


def test_prose_is_general():
    assert detect_doc_type([(1, " ".join(sentences(50)) + "\nWhy does this matter?")])[0] == "general"
    assert detect_doc_type([(1, "")]) == ("general", "no text found")


def test_faq_gives_one_chunk_per_question_and_answer():
    chunks = [c["text"] for c in chunk_faq([(1, FAQ)], word_spans)]
    assert chunks == [
        "Frequently asked questions",
        "How do I reset my password? Open Settings and choose Reset. A link is emailed to you.",
        "Can I change my username? No. Usernames are permanent.",
        "Q: Is there a mobile app? Yes, for iOS and Android.",
        "What does it cost? Is there a free tier? The basic plan is free. Pro costs $5 a month.",
    ]


def test_long_faq_answer_falls_back_to_packing():
    text = "Why is the sky blue?\n" + " ".join(sentences(30))
    chunks = chunk_faq([(1, text)], word_spans, size=40)
    assert len(chunks) > 1 and all(len(c["text"].split()) <= 40 for c in chunks)


def test_faq_pair_across_a_page_break_keeps_both_pages():
    chunks = chunk_faq([(1, "Where is it?"), (2, "On page two.")], word_spans)
    assert chunks == [{"text": "Where is it? On page two.", "page_start": 1, "page_end": 2, "section": None}]


def test_every_profile_fits_the_embedder():
    from chunking import EMBEDDER_MAX_TOKENS, HEADER_BUDGET
    for profile in CHUNK_PROFILES.values():
        assert profile["size"] + HEADER_BUDGET <= EMBEDDER_MAX_TOKENS


def test_chunk_document_uses_the_profile():
    assert len(chunk_document([(1, FAQ)], "faq", word_spans)) == 5
    assert len(chunk_document([(1, FAQ)], "general", word_spans)) == 1
    with pytest.raises(KeyError):
        chunk_document([(1, FAQ)], "contract", word_spans)

"""Ask AI about a project (a collection of papers) rather than one paper. Pure Python, no Qt, no HTTP.

A whole project rarely fits in one request, so each question is answered from two things:

* the **catalogue** of the project (``build_catalogue``): for every paper its citation key, authors, year, title,
  venue, abstract, author keywords, and the user's rating, tags and notes. It is the cached first part of the
  conversation, as the paper text is for one paper;
* **passages** of the papers' main PDFs found for the question (``select_passages``): the PDFs are cut into pieces
  of pages (``chunk_pages``) stored in an FTS5 index (``Database.set_passages``); a short request to the model
  first turns the question into search terms (``SEARCH_TERMS_PROMPT``, ``parse_search_terms``), which are searched
  with bm25 ranking, at most a few passages per paper. The passages go with that question only.

"Ask each paper" (``MAP_INSTRUCTIONS``) sends the same question to every paper separately, with its full text,
and then asks for an overview of the answers (``synthesis_message``); ``answers_markdown`` and ``answers_csv`` lay
the answers out. Answers cite papers by citation key, ``\\cite{Key}``; ``link_citations`` makes the keys of the
library clickable in the transcript.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .models import MAX_RATING, Paper, Passage

CATALOGUE_ABSTRACT = 1500  # characters of an abstract in the catalogue (fewer when the project is large)
CATALOGUE_NOTES = 800  # characters of the user's notes on a paper
CHUNK_CHARS = 1500  # a passage: about a third of a page
PASSAGES_PER_QUESTION = 24
PASSAGES_PER_PAPER = 3
PASSAGE_BUDGET = 48_000  # characters of passages sent with one question (about 12k tokens)
MAP_WORDS = 150  # length asked of each paper's answer in "Ask each paper"
NOT_ADDRESSED = "Not addressed."

COLLECTION_PROMPT = """You are a research assistant helping a scientist with one project of their reference library: \
a set of papers described in a catalogue (citation key, authors, year, title, venue, abstract, author keywords, and \
the scientist's own rating, tags and notes). With a question you may also receive passages of the papers' PDFs, \
found by a keyword search for that question: they are pieces of pages, and the search can miss relevant text.
Answer from the catalogue and the passages. Cite papers by their citation keys exactly as written in the catalogue, \
in LaTeX form \\cite{Key} (several: \\cite{Key1, Key2}), and give the page of a passage as (Key, p. N). Never cite a \
key that is not in the catalogue. If the catalogue and the passages do not answer the question, say so, and say \
which papers might (from their abstracts) so that the scientist can check them; general knowledge must be labelled \
as such. Do not invent results, equations, numbers or references. Write mathematics in LaTeX ($...$ inline, \
$$...$$ displayed), never in code blocks: it is typeset. Be precise and concise; answer in the language of the \
question."""

SEARCH_TERMS_PROMPT = """You turn a question about a set of scientific papers into search terms for a keyword \
search of their full text. Reply with 4 to 12 search terms, one per line: single words or short phrases of two or \
three words that such papers would contain, with synonyms, spelled-out symbols and both British and American \
spellings where they differ. Nothing else: no numbering, no explanations."""

MAP_INSTRUCTIONS = f"""This question is asked of each paper of a project separately; the answers are compared \
afterwards. Answer from this paper only, in at most about {MAP_WORDS} words (a short list if the question asks for \
items), with pages as (p. N). If the paper does not address the question, answer exactly: {NOT_ADDRESSED}"""

QUICK_PROJECT_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("Overview", "Group the papers of this project by topic or approach, one or two sentences per group, citing "
     "every paper."),
    ("Compare", "Compare the methods and models of these papers in a table: one row per paper (\\cite{Key}), "
     "columns for the method, the material or system, and the main result."),
    ("Agreements", "Where do these papers agree and where do they disagree or contradict each other?"),
    ("Gaps", "Which questions do these papers leave open, as far as the catalogue and passages show?"),
    ("Related work", "Draft a related-work paragraph for a paper on the topic of this project, citing these papers "
     "with \\cite{Key} where they support a statement."),
)  # fmt: skip

_STOPWORDS = frozenset(
    "a about above after again all also an and any are as at be been being between both but by can could did do "
    "does doing during each few for from further had has have having how i if in into is it its itself just me "
    "more most my no nor not of on once only or other our out over own same she should so some such than that "
    "the their them then there these they this those through to too under until up very was we were what when "
    "where which while who whom why will with would you your paper papers article study work works author authors "
    "show shows use used using which give gives given find found does".split()
)


@dataclass(slots=True)
class Catalogue:
    text: str
    papers: int  # papers described
    omitted: int = 0  # papers left out because the project is too large for the configured length
    shortened: bool = False  # abstracts or notes were cut


# --------------------------------------------------------------------------- catalogue
def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return f"{cut} [...]"


def _authors_short(paper: Paper) -> str:
    authors = paper.meta.authors
    names = [a.family or a.literal for a in authors]
    if not names:
        return "(unknown authors)"
    if len(names) > 4:
        return f"{', '.join(names[:3])} et al."
    return ", ".join(names)


def catalogue_entry(paper: Paper, *, abstract: int = CATALOGUE_ABSTRACT, notes: int = CATALOGUE_NOTES) -> str:
    m = paper.meta
    venue = f" {m.journal}." if m.journal else ""
    lines = [f"[{paper.citation_key}] {_authors_short(paper)} ({m.year_label}). {m.title or '(untitled)'}.{venue}"]
    details = []
    if paper.rating:
        details.append(f"rated {paper.rating} of {MAX_RATING} by the scientist")
    if paper.tags.strip():
        details.append(f"tags: {paper.tags.strip()}")
    if m.keywords.strip():
        details.append(f"keywords: {m.keywords.strip()}")
    if not paper.has_pdf:
        details.append("no PDF")
    if details:
        lines.append("  " + "; ".join(details))
    if abstract and m.abstract.strip():
        lines.append(f"  Abstract: {_clip(m.abstract, abstract)}")
    if notes and paper.notes.strip():
        lines.append(f"  Scientist's notes: {_clip(paper.notes, notes)}")
    return "\n".join(lines)


def build_catalogue(papers: Sequence[Paper], max_chars: int) -> Catalogue:
    """The catalogue of ``papers`` within ``max_chars``: abstracts and notes get shorter as the project grows, and
    the papers that still do not fit are left out (the lowest rated and oldest first)."""
    for abstract, notes in ((CATALOGUE_ABSTRACT, CATALOGUE_NOTES), (700, 300), (300, 0), (0, 0)):
        entries = [catalogue_entry(p, abstract=abstract, notes=notes) for p in papers]
        if sum(len(e) + 2 for e in entries) <= max_chars:
            return Catalogue("\n\n".join(entries), len(entries), 0, abstract < CATALOGUE_ABSTRACT)
    keep = sorted(papers, key=lambda p: (-p.rating, -(p.meta.year or 0), p.citation_key))
    entries, used = [], 0
    for paper in keep:
        entry = catalogue_entry(paper, abstract=0, notes=0)
        if used + len(entry) + 2 > max_chars:
            break
        entries.append((paper.citation_key.casefold(), entry))
        used += len(entry) + 2
    entries.sort()
    return Catalogue("\n\n".join(e for _k, e in entries), len(entries), len(papers) - len(entries), True)


def catalogue_message(catalogue: Catalogue, project: str) -> str:
    """The catalogue as the first part of the first user message (identical every time: it is cached)."""
    note = ""
    if catalogue.omitted:
        note = (f" {catalogue.omitted} papers of the project are not listed: the project is larger than the "
                "configured length (the lowest rated and oldest were left out).")  # fmt: skip
    elif catalogue.shortened:
        note = " Abstracts and notes are shortened to fit the configured length."
    return f'Catalogue of the project "{project}" ({catalogue.papers} papers).{note}\n\n{catalogue.text}'


# --------------------------------------------------------------------------- passages
def chunk_pages(page_texts: Sequence[str], size: int = CHUNK_CHARS) -> list[tuple[int, str]]:
    """``(page, text)`` pieces of about ``size`` characters, cut between sentences, never across pages, without
    overlap (so that the pages can be put back together, ``Database.page_texts``)."""
    chunks: list[tuple[int, str]] = []
    for number, raw in enumerate(page_texts, start=1):
        text = re.sub(r"(\w)-\n(\w)", r"\1\2", raw or "")  # words hyphenated at the end of a line
        text = " ".join(text.split())
        if not text:
            continue
        sentences = re.split(r"(?<=[.!?;:])\s+(?=[A-Z0-9(\[$\\])", text)
        current = ""
        for sentence in sentences:
            while len(sentence) > 2 * size:  # a "sentence" without full stops (a table, a list of references)
                head, sentence = sentence[:size], sentence[size:]
                if current:
                    chunks.append((number, current))
                    current = ""
                chunks.append((number, head))
            if current and len(current) + 1 + len(sentence) > size:
                chunks.append((number, current))
                current = sentence
            else:
                current = f"{current} {sentence}" if current else sentence
        if current:
            chunks.append((number, current))
    return chunks


def local_search_terms(question: str) -> list[str]:
    """The words of the question that are worth searching for (when the model gives no search terms)."""
    words = re.findall(r"[^\W_][\w-]*", question)
    seen: dict[str, str] = {}
    for word in words:
        key = word.casefold()
        if len(key) > 2 and key not in _STOPWORDS and not key.isdigit():
            seen.setdefault(key, word)
    return list(seen.values())


def parse_search_terms(reply: str, limit: int = 16) -> list[str]:
    """Search terms from the model's reply: one per line, bullets, numbers and quotes removed."""
    terms: list[str] = []
    for line in reply.replace(",", "\n").splitlines():
        term = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip().strip("\"'`").strip()
        if 1 < len(term) <= 60 and term.casefold() not in (t.casefold() for t in terms):
            terms.append(term)
    return terms[:limit]


def fts_query(terms: Iterable[str]) -> str:
    """An FTS5 query matching any of the terms: a phrase for several words, a prefix for long single words
    (``viscoelastic*`` also finds viscoelasticity)."""
    parts: list[str] = []
    for term in terms:
        tokens = [t for t in re.findall(r"[^\W_]+", term) if not t.isdigit() or len(t) > 1]
        if not tokens:
            continue
        if len(tokens) == 1:
            token = tokens[0]
            if token.casefold() in _STOPWORDS or len(token) < 2:
                continue
            part = f'"{token}"*' if len(token) >= 5 else f'"{token}"'
        else:
            part = '"' + " ".join(tokens) + '"'
        if part not in parts:
            parts.append(part)
    return " OR ".join(parts)


def select_passages(
    hits: Sequence[Passage],
    *,
    limit: int = PASSAGES_PER_QUESTION,
    per_paper: int = PASSAGES_PER_PAPER,
    budget: int = PASSAGE_BUDGET,
) -> list[Passage]:
    """The best hits, at most ``per_paper`` from one paper and ``budget`` characters in all, in ranking order."""
    chosen: list[Passage] = []
    counts: dict[int, int] = {}
    used = 0
    for hit in hits:
        if len(chosen) >= limit:
            break
        if counts.get(hit.paper_id, 0) >= per_paper or used + len(hit.text) > budget:
            continue
        chosen.append(hit)
        counts[hit.paper_id] = counts.get(hit.paper_id, 0) + 1
        used += len(hit.text)
    return chosen


def question_message(question: str, passages: Sequence[Passage], keys: dict[int, str], *, searched: bool) -> str:
    """The user message of one question about a project: the passages found for it, then the question."""
    if passages:
        blocks = [f"[{keys.get(p.paper_id, '?')}, p. {p.page}]\n{p.text}" for p in passages]
        head = ("Passages of the papers' PDFs found for this question by a keyword search (pieces of pages; "
                "other relevant text may exist):\n\n" + "\n\n".join(blocks))  # fmt: skip
    elif searched:
        head = "No passage of the papers' PDFs matched a keyword search for this question: answer from the catalogue."
    else:
        head = "The text of the papers' PDFs is not available on this computer: answer from the catalogue."
    return f"{head}\n\nQuestion: {question.strip()}"


def web_prompt(project: str, catalogue: Catalogue, question: str) -> str:
    """What the GUI copies for a chat web site (the subscription route): instructions, catalogue, question."""
    return (
        f"{COLLECTION_PROMPT}\n\n{catalogue_message(catalogue, project)}\n\n"
        f"Question: {question.strip() or 'Group the papers of this project by topic or approach.'}"
    )


# --------------------------------------------------------------------------- ask each paper
@dataclass(slots=True)
class PaperAnswer:
    paper: Paper
    answer: str = ""
    error: str = ""

    @property
    def addressed(self) -> bool:
        return bool(self.answer.strip()) and not self.answer.strip().startswith(NOT_ADDRESSED.rstrip("."))


def synthesis_message(question: str, answers: Sequence[PaperAnswer]) -> str:
    blocks = []
    for item in answers:
        text = item.answer.strip() if not item.error else f"(no answer: {item.error})"
        blocks.append(f"[{item.paper.citation_key}]\n{text or NOT_ADDRESSED}")
    return (
        f"The question below was asked of each paper of the project separately, with the paper's full text. Their "
        f"answers:\n\n{chr(10).join(blocks)}\n\nUsing these answers (and the catalogue), write an overview that "
        f"answers the question across the project: what the papers agree on, how they differ, which do not address "
        f"it. Cite with \\cite{{Key}}.\n\nQuestion: {question.strip()}"
    )


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def answers_markdown(answers: Sequence[PaperAnswer]) -> str:
    """A table when every answer is short, otherwise one section per paper (those not addressing it last)."""
    ordered = sorted(answers, key=lambda a: (not a.addressed or bool(a.error), a.paper.citation_key.casefold()))

    def text(item: PaperAnswer) -> str:
        return f"*No answer: {item.error}*" if item.error else (item.answer.strip() or NOT_ADDRESSED)

    if all(len(text(a)) <= 220 and "\n" not in text(a).strip() for a in ordered):
        rows = ["| Paper | Answer |", "|---|---|"]
        rows += [f"| {_cell(a.paper.citation_key)} | {_cell(text(a))} |" for a in ordered]
        return "\n".join(rows)
    sections = []
    for item in ordered:
        m = item.paper.meta
        sections.append(f"**{item.paper.citation_key}** · {m.title or '(untitled)'}\n\n{text(item)}")
    return "\n\n".join(sections)


def answers_csv(question: str, answers: Sequence[PaperAnswer]) -> str:
    """The answers as CSV (citation key, authors, year, title, answer), for a spreadsheet."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["citation_key", "authors", "year", "title", "journal", "answer", question.strip()[:200]])
    for item in sorted(answers, key=lambda a: a.paper.citation_key.casefold()):
        m = item.paper.meta
        answer = f"[no answer: {item.error}]" if item.error else item.answer.strip()
        writer.writerow([item.paper.citation_key, m.authors_text(), m.year or "", m.title, m.journal, answer, ""])
    return out.getvalue()


# --------------------------------------------------------------------------- citations in answers
_CITE = re.compile(r"\\cite[tp]?\*?\{([^{}]*)\}")


def cited_keys(text: str) -> list[str]:
    """Citation keys in ``\\cite{...}`` commands of an answer, in order, each once."""
    keys: dict[str, None] = {}
    for m in _CITE.finditer(text):
        for key in m.group(1).split(","):
            if key.strip():
                keys.setdefault(key.strip(), None)
    return list(keys)


def link_citations(markdown: str, known: Iterable[str], scheme: str = "jref") -> str:
    """Make the citation keys of the library clickable: inside ``\\cite{...}`` and written bare, as in
    "(Anand_2023, p. 7)". Unknown keys inside ``\\cite`` are marked with a question mark (not in the library)."""
    by_fold = {key.casefold(): key for key in known}
    if not by_fold:
        return markdown
    bare = "|".join(re.escape(k) for k in sorted(by_fold.values(), key=len, reverse=True))
    pattern = re.compile(rf"\\cite[tp]?\*?\{{[^{{}}]*\}}|(?<![\w/\[])(?:{bare})(?![\w\]])")

    def link(key: str) -> str:
        real = by_fold.get(key.casefold())
        return f"[{key}]({scheme}:cite/{real})" if real else f"{key}<sup>?</sup>"

    def replace(m: re.Match[str]) -> str:
        token = m.group(0)
        if not token.startswith("\\cite"):
            return link(token)
        inner = token[token.index("{") + 1 : -1]
        keys = [k.strip() for k in inner.split(",")]
        return token[: token.index("{") + 1] + ", ".join(link(k) for k in keys if k) + "}"

    return pattern.sub(replace, markdown)

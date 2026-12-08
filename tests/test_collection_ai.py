"""Ask AI about a project: catalogue, passages, search terms, answers of each paper, citations (pure core)."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from bibmanager.core import Author, Library, Paper, PaperMetadata
from bibmanager.core.assistant import AssistantClient, AssistantSettings, ChatMessage, PaperContext
from bibmanager.core.collection_ai import (
    COLLECTION_PROMPT,
    NOT_ADDRESSED,
    Catalogue,
    PaperAnswer,
    answers_csv,
    answers_markdown,
    build_catalogue,
    catalogue_entry,
    catalogue_message,
    chunk_pages,
    cited_keys,
    fts_query,
    link_citations,
    local_search_terms,
    parse_search_terms,
    question_message,
    select_passages,
    synthesis_message,
)
from bibmanager.core.extractor import read_pdf
from bibmanager.core.models import Passage

from .test_core import meta


def paper(pid: int, key: str, *, year: int = 2020, abstract: str = "", rating: int = 0, notes: str = "",
          pdf: bool = True, **kw: Any) -> Paper:  # fmt: skip
    m = PaperMetadata(title=f"Title of {key}", authors=[Author(key.split("_")[0], "A.")], year=year,
                      journal="J. Mech. Phys. Solids", abstract=abstract, **kw)  # fmt: skip
    return Paper(id=pid, sha256=None, citation_key=key, relative_pdf_path="x.pdf" if pdf else None, meta=m,
                 favorite=bool(rating), rating=rating, notes=notes)  # fmt: skip


# --------------------------------------------------------------------------- catalogue
def test_catalogue_entry_lists_what_the_scientist_knows_of_a_paper() -> None:
    p = paper(1, "Anand_2023", abstract="A theory   for amorphous polymers.", rating=4, notes="Use eq. (12).",
              keywords="viscoplasticity; polymers")  # fmt: skip
    p.tags = "thesis"
    entry = catalogue_entry(p)
    assert entry.splitlines()[0] == "[Anand_2023] Anand (2020). Title of Anand_2023. J. Mech. Phys. Solids."
    assert "rated 4 of 5" in entry and "tags: thesis" in entry and "keywords: viscoplasticity; polymers" in entry
    assert "Abstract: A theory for amorphous polymers." in entry and "Scientist's notes: Use eq. (12)." in entry
    assert "no PDF" in catalogue_entry(paper(2, "Ogden_1972", pdf=False))


def test_large_projects_get_shorter_abstracts_then_lose_their_least_rated_papers() -> None:
    papers = [paper(i, f"P{i:03d}_2000", year=2000 + i % 20, abstract="word " * 400, rating=i % 6) for i in range(60)]
    full = build_catalogue(papers, 10_000_000)
    assert full.papers == 60 and not full.shortened and full.omitted == 0
    short = build_catalogue(papers, 60 * 900)
    assert short.papers == 60 and short.shortened and short.omitted == 0 and len(short.text) <= 60 * 900
    tiny = build_catalogue(papers, 3000)
    assert tiny.omitted > 0 and tiny.papers + tiny.omitted == 60 and len(tiny.text) <= 3000
    kept = {line[1:].split("]")[0] for line in tiny.text.splitlines() if line.startswith("[")}
    stars = {f"P{i:03d}_2000": i % 6 for i in range(60)}
    omitted = set(stars) - kept
    assert min(stars[k] for k in kept) >= max(stars[k] for k in omitted)  # the best rated are kept
    message = catalogue_message(tiny, "Soft robotics")
    assert message.startswith('Catalogue of the project "Soft robotics"') and "are not listed" in message


# --------------------------------------------------------------------------- passages
def test_pages_are_cut_into_passages_between_sentences_and_never_across_pages() -> None:
    page1 = "The free energy is split. " * 120 + "Defor-\nmation is large."
    page2 = "Short page."
    chunks = chunk_pages([page1, "", page2], size=400)
    assert {page for page, _ in chunks} == {1, 3}
    assert all(len(text) <= 400 for page, text in chunks if page == 1)
    assert chunks[-2][1].endswith("Deformation is large.") and chunks[-1] == (3, "Short page.")
    assert all(text.endswith(".") for _page, text in chunks)  # cut after a sentence
    table = chunk_pages(["x" * 5000], size=1000)  # no sentence ends: cut anyway
    assert [len(t) for _p, t in table] == [1000, 1000, 1000, 2000]


def test_search_terms_from_the_model_or_from_the_question() -> None:
    reply = "1. viscoelasticity\n- relaxation time\n• \"Prony series\"\nstrain rate, strain-rate\nviscoelasticity"
    assert parse_search_terms(reply) == ["viscoelasticity", "relaxation time", "Prony series", "strain rate",
                                         "strain-rate"]  # fmt: skip
    question = "Which papers use the Prony series for the relaxation of PDMS?"
    assert local_search_terms(question) == ["Prony", "series", "relaxation", "PDMS"]
    query = fts_query(["viscoelastic", "relaxation time", "the", "PDMS", "a", "Mullins"])
    assert query == '"viscoelastic"* OR "relaxation time" OR "PDMS" OR "Mullins"*'
    assert fts_query(["?!", ""]) == ""


def test_passages_are_chosen_best_first_with_a_cap_per_paper_and_in_all() -> None:
    hits = [Passage(1, n, "a" * 100, -10 + n) for n in range(1, 6)] + [Passage(2, 1, "b" * 100, -3)]
    chosen = select_passages(hits, limit=10, per_paper=3, budget=10_000)
    assert [(p.paper_id, p.page) for p in chosen] == [(1, 1), (1, 2), (1, 3), (2, 1)]
    assert len(select_passages(hits, limit=10, per_paper=3, budget=250)) == 2
    message = question_message("Which relaxation?", chosen[:1], {1: "Anand_2023"}, searched=True)
    assert message.startswith("Passages of the papers' PDFs") and "[Anand_2023, p. 1]\naaaa" in message
    assert message.endswith("Question: Which relaxation?")
    assert "matched a keyword search" in question_message("q", [], {}, searched=True)
    assert "not available on this computer" in question_message("q", [], {}, searched=False)


def test_library_indexes_passages_once_per_pdf_and_finds_them(
    library: Library, make_pdf: Callable[..., Path]
) -> None:
    pdf = make_pdf("a.pdf", lines=["The Mullins effect softens filled rubber."],
                   page2_lines=["Viscoelastic relaxation follows a Prony series."])  # fmt: skip
    a = library.ingest_pdf(pdf, metadata=meta("Rossi", year=2021)).paper
    b = library.add_reference(meta("Ogden", year=1972), None).paper  # no PDF: nothing to index
    papers = [library.get_paper(a.id), library.get_paper(b.id)]
    todo = library.passages_to_index(papers)
    assert [(pid, sig) for pid, _path, sig in todo] == [(a.id, papers[0].sha256)]
    chunks = chunk_pages(read_pdf(todo[0][1]).page_texts)
    library.store_passages(a.id, todo[0][2], chunks)
    assert library.passages_to_index(papers) == []  # same PDF: not again
    found = library.find_passages([a.id, b.id], ["Prony series", "relaxation"])
    assert [(p.paper_id, p.page) for p in found] == [(a.id, 2)]
    assert "Viscoelastic relaxation" in found[0].text
    assert library.db.page_texts(a.id)[1].startswith("Viscoelastic relaxation")
    assert library.db.passage_chars([a.id])[a.id] == sum(len(t) for _p, t in chunks)
    assert library.find_passages([b.id], ["Prony"]) == []  # only the papers asked about
    assert library.find_passages([a.id], ['"unbalanced']) == []  # FTS5 syntax errors give nothing
    library.db.conn.execute("UPDATE passage_sources SET signature = 'old' WHERE paper_id = ?", (a.id,))
    assert [pid for pid, _p, _s in library.passages_to_index(papers)] == [a.id]  # the PDF changed
    library.delete_paper(a.id)
    assert library.db.conn.execute("SELECT count(*) FROM passages_fts").fetchone()[0] == 0


def test_project_notes_are_kept(library: Library) -> None:
    project = library.create_collection("Soft robotics")
    assert project.notes == ""
    assert library.set_collection_notes(project.id, "Survey: $\\psi$ split").notes == "Survey: $\\psi$ split"
    assert library.db.get_collection(project.id).notes == "Survey: $\\psi$ split"


# --------------------------------------------------------------------------- ask each paper
def test_answers_of_each_paper_as_a_table_sections_and_csv() -> None:
    answers = [
        PaperAnswer(paper(1, "Ogden_1972"), "Hyperelastic | Ogden model (p. 3)."),
        PaperAnswer(paper(2, "Anand_2023"), NOT_ADDRESSED),
        PaperAnswer(paper(3, "Rossi_2021"), error="rate limit"),
    ]
    table = answers_markdown(answers)
    assert table.splitlines()[:3] == ["| Paper | Answer |", "|---|---|", "| Ogden_1972 | Hyperelastic \\| Ogden model (p. 3). |"]
    assert table.splitlines()[-1] == "| Rossi_2021 | *No answer: rate limit* |"
    answers[0].answer = "Long answer. " * 30
    sections = answers_markdown(answers)
    assert sections.startswith("**Ogden_1972** · Title of Ogden_1972\n\nLong answer.")
    rows = list(csv.reader(io.StringIO(answers_csv("Which model?", answers))))
    assert rows[0][:6] == ["citation_key", "authors", "year", "title", "journal", "answer"]
    assert [r[0] for r in rows[1:]] == ["Anand_2023", "Ogden_1972", "Rossi_2021"]
    assert rows[3][5] == "[no answer: rate limit]"
    synthesis = synthesis_message("Which model?", answers)
    assert "[Rossi_2021]\n(no answer: rate limit)" in synthesis and synthesis.endswith("Question: Which model?")


# --------------------------------------------------------------------------- citations
def test_citation_keys_of_the_library_become_links() -> None:
    known = ["Anand_2023", "Ciambella_et_al_2025"]
    text = "As shown \\cite{Anand_2023, Fake_1999} and (Ciambella_et_al_2025, p. 7); not Anand_2023b."
    linked = link_citations(text, known)
    assert linked == (
        "As shown \\cite{[Anand_2023](jref:cite/Anand_2023), Fake_1999<sup>?</sup>} and "
        "([Ciambella_et_al_2025](jref:cite/Ciambella_et_al_2025), p. 7); not Anand_2023b."
    )
    assert link_citations(text, []) == text
    assert cited_keys("\\cite{A_1, B_2} then \\citep{A_1}") == ["A_1", "B_2"]


# --------------------------------------------------------------------------- requests
def test_project_and_plain_contexts_in_the_request() -> None:
    bodies: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        events = [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Prony\nrelaxation"}}]
        return httpx.Response(200, content="".join(f"data: {json.dumps(e)}\n\n" for e in events).encode())

    http = httpx.Client(transport=httpx.MockTransport(respond))
    client = AssistantClient(AssistantSettings(provider="anthropic", model="m"), "k", client=http)
    catalogue = catalogue_message(Catalogue("[Anand_2023] Anand (2023). T.", 1), "Soft robotics")
    project = PaperContext(paper_id=0, header="", text=catalogue, kind="collection")
    client.ask(project, [ChatMessage("user", "q0"), ChatMessage("assistant", "a0")], "q1", lambda _t: None)
    body = bodies[-1]
    assert body["system"] == COLLECTION_PROMPT
    first = body["messages"][0]["content"]
    assert first[0] == {"type": "text", "text": catalogue, "cache_control": {"type": "ephemeral"}}
    plain = PaperContext(paper_id=0, header="", text="", kind="plain", instructions="Give search terms.")
    text, _usage = client.ask_text(plain, [], "Which relaxation?")
    assert text == "Prony\nrelaxation"
    assert bodies[-1]["system"] == "Give search terms."
    assert bodies[-1]["messages"] == [{"role": "user", "content": [{"type": "text", "text": "Which relaxation?"}]}]
    with_instructions = PaperContext(paper_id=1, header="Title: T", text="--- page 1 ---\nx", instructions="Briefly.")
    client.ask(with_instructions, [], "q", lambda _t: None)
    assert bodies[-1]["system"].endswith("Briefly.\n\nLibrary record of the paper:\nTitle: T")


@pytest.mark.parametrize("provider", ["openai", "gemini", "ollama"])
def test_plain_context_sends_no_paper_part(provider: str) -> None:
    bodies: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=b"")

    http = httpx.Client(transport=httpx.MockTransport(respond))
    client = AssistantClient(AssistantSettings(provider=provider, model="m"), "k", client=http)
    client.ask(PaperContext(0, "", "", kind="plain", instructions="Terms."), [], "q", lambda _t: None)
    body = json.dumps(bodies[-1])
    assert "Text of the paper" not in body and "No text of the paper" not in body and '"q"' in body

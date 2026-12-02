"""Tests du découpage en chunks (documents construits à la main)."""

from __future__ import annotations

import pytest

from contract_rag.parsing.chunking import chunk_document, estimate_tokens
from contract_rag.parsing.types import Block, ParsedDocument


def _doc(*blocks: Block) -> ParsedDocument:
    return ParsedDocument("pdf", list(blocks))


def _h(text: str, page: int | None = 1, level: int | None = 5) -> Block:
    return Block("heading", text, page, level)


def _p(text: str, page: int | None = 1) -> Block:
    return Block("paragraph", text, page)


def test_estimate_tokens() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_preambule_et_articles() -> None:
    doc = _doc(
        _p("Entre les soussignés...", 1),
        _h("ARTICLE 1 - Objet", 1),
        _p("Le présent contrat a pour objet des travaux.", 1),
        _h("Article 2 : Pénalités", 2),
        _p("Pénalité de 1/1000 par jour.", 2),
        _p("Plafond de 10 %.", 3),
    )
    chunks = chunk_document(doc)
    assert [c.ordinal for c in chunks] == [0, 1, 2]
    pre, a1, a2 = chunks
    assert pre.article_ref is None
    assert pre.section_path == "Préambule"
    assert pre.content == "Entre les soussignés..."
    assert a1.article_ref == "1"
    assert a1.content.startswith("Article 1 - Objet\n\n")
    assert a1.section_path == "Article 1 - Objet"
    assert a2.article_ref == "2"
    assert a2.content == "Article 2 - Pénalités\n\nPénalité de 1/1000 par jour.\n\nPlafond de 10 %."
    assert (a2.page_start, a2.page_end) == (2, 3)
    assert all(c.chunk_type == "text" for c in chunks)
    assert all(c.token_estimate == estimate_tokens(c.content) for c in chunks)


def test_sections_et_chemin() -> None:
    doc = _doc(
        _h("CHAPITRE II : Clauses financières", 4, 2),
        _h("Article 12 - Pénalités", 4),
        _p("Texte.", 4),
        _h("CHAPITRE III", 5, 2),
        _p("Intro du chapitre III.", 5),
        _h("Article 13", 5),
        _p("Autre.", 5),
    )
    chunks = chunk_document(doc)
    assert [(c.section_path, c.article_ref) for c in chunks] == [
        ("CHAPITRE II - Clauses financières > Article 12 - Pénalités", "12"),
        ("CHAPITRE III", None),
        ("CHAPITRE III > Article 13", "13"),
    ]
    assert chunks[1].content == "CHAPITRE III\n\nIntro du chapitre III."


def test_paragraphe_commencant_par_un_titre_d_article() -> None:
    doc = _doc(_p("Article 3 - Délais\nLe délai est de 30 jours.", 2))
    (chunk,) = chunk_document(doc)
    assert chunk.article_ref == "3"
    assert chunk.content == "Article 3 - Délais\n\nLe délai est de 30 jours."


def test_mention_en_milieu_de_phrase_ne_coupe_pas() -> None:
    doc = _doc(
        _h("Article 4 - Prix"),
        _p("Article 5 du CCAG s'applique."),
        _p("Conformément à l'article 12 du CCAG."),
    )
    chunks = chunk_document(doc)
    assert len(chunks) == 1
    assert chunks[0].article_ref == "4"


def test_long_article_recouvrement() -> None:
    paragraphs = [f"Paragraphe {i} " + "mot " * 20 for i in range(12)]
    doc = _doc(_h("Article 9 - Long"), *[_p(t.strip()) for t in paragraphs])
    chunks = chunk_document(doc, max_tokens=100, overlap_tokens=30)
    assert len(chunks) > 2
    for c in chunks:
        assert c.token_estimate <= 100
        assert c.content.startswith("Article 9 - Long\n\n")
        assert c.article_ref == "9"
    # recouvrement : le dernier paragraphe d'un chunk ouvre le suivant
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        last = prev.content.split("\n\n")[-1]
        assert last in nxt.content.split("\n\n")
    covered = "\n\n".join(c.content for c in chunks)
    assert all(p.strip() in covered for p in paragraphs)


def test_sans_recouvrement() -> None:
    doc = _doc(_h("Article 9"), *[_p("x" * 100) for _ in range(6)])
    chunks = chunk_document(doc, max_tokens=60, overlap_tokens=0)
    bodies = [c.content.split("\n\n")[1:] for c in chunks]
    assert sum(len(b) for b in bodies) == 6


def test_paragraphe_trop_long_coupe_aux_phrases() -> None:
    sentence = "Ceci est une phrase de test assez longue pour le découpage. "
    doc = _doc(_h("Article 1"), _p(sentence * 40))
    chunks = chunk_document(doc, max_tokens=100, overlap_tokens=0)
    assert len(chunks) > 1
    for c in chunks:
        assert c.token_estimate <= 100
        assert c.content.rstrip().endswith("découpage.")


def test_paragraphe_sans_ponctuation_coupe_en_dur() -> None:
    doc = _doc(_h("Article 1"), _p("mot " * 500))
    chunks = chunk_document(doc, max_tokens=50, overlap_tokens=0)
    assert len(chunks) > 5
    assert all(c.token_estimate <= 50 for c in chunks)
    assert all(c.content.startswith("Article 1\n\n") for c in chunks)


def test_tableau_chunk_distinct() -> None:
    table = "| A | B |\n| --- | --- |\n| 1 | 2 |"
    doc = _doc(
        _h("Article 6 - Prix", 2),
        _p("Avant le tableau.", 2),
        Block("table", table, 3),
        _p("Après le tableau.", 3),
    )
    chunks = chunk_document(doc)
    assert [c.chunk_type for c in chunks] == ["text", "table", "text"]
    assert chunks[1].content == f"Article 6 - Prix\n\n{table}"
    assert chunks[1].article_ref == "6"
    assert chunks[1].section_path == chunks[0].section_path
    assert (chunks[1].page_start, chunks[1].page_end) == (3, 3)
    assert [c.ordinal for c in chunks] == [0, 1, 2]


def test_tableau_long_decoupe_avec_entete_repete() -> None:
    rows = [f"| ligne{i} | " + "v" * 40 + " |" for i in range(30)]
    table = "\n".join(["| Col | Val |", "| --- | --- |", *rows])
    chunks = chunk_document(_doc(_h("Article 1"), Block("table", table, 1)), max_tokens=100)
    tables = [c for c in chunks if c.chunk_type == "table"]
    assert len(tables) > 1
    for c in tables:
        assert "| Col | Val |\n| --- | --- |" in c.content
        assert c.token_estimate <= 100
    body = "\n".join(c.content for c in tables)
    assert all(r in body for r in rows)


def test_pages_none_pour_docx() -> None:
    doc = ParsedDocument("docx", [_h("Article 1", None, 2), _p("Texte.", None)])
    (chunk,) = chunk_document(doc)
    assert chunk.page_start is None
    assert chunk.page_end is None


def test_titre_generique_docx_devient_section() -> None:
    doc = ParsedDocument(
        "docx",
        [
            _h("Conditions générales", None, 1),
            _h("Article 1 - Objet", None, 2),
            _p("Texte.", None),
            _h("Sous-titre", None, 3),
            _p("Détail.", None),
            _h("Annexes", None, 1),
            _p("Contenu annexe.", None),
        ],
    )
    chunks = chunk_document(doc)
    paths = [c.section_path for c in chunks]
    assert paths == ["Conditions générales > Article 1 - Objet", "Annexes"]
    assert "Sous-titre" in chunks[0].content
    assert "Détail." in chunks[0].content


def test_pas_de_chunk_vide() -> None:
    doc = _doc(_h("CHAPITRE I"), _h("CHAPITRE II"), _p("   "), _h("Article 1"))
    assert chunk_document(doc) == []


def test_article_avec_titre_sans_corps() -> None:
    (chunk,) = chunk_document(_doc(_h("Article 8 - Néant")))
    assert chunk.content == "Article 8 - Néant"


def test_parametres_invalides() -> None:
    with pytest.raises(ValueError):
        chunk_document(_doc(), max_tokens=10, overlap_tokens=10)

"""Tests du nettoyage de texte."""

from __future__ import annotations

from contract_rag.parsing.cleaning import TABLE_MARKER_PREFIX, normalize_text, remove_repeated_lines


def test_ligatures_et_nfc() -> None:
    assert normalize_text("ﬁnal ﬂux ﬀ ﬃ ﬄ") == "final flux ff ffi ffl"
    assert normalize_text("e\u0301te\u0301") == "été"


def test_nfc_pas_nfkc() -> None:
    assert normalize_text("surface 25 m²") == "surface 25 m²"


def test_tirets_conditionnels_et_controles() -> None:
    assert normalize_text("con\u00adtrat\x00\x07 ok") == "contrat ok"
    assert normalize_text("a\tb\nc") == "a b\nc"


def test_espaces_insecables() -> None:
    assert normalize_text("1\u00a0000\u202f000 DA") == "1 000 000 DA"


def test_cesure() -> None:
    assert normalize_text("le con-\ntrat est") == "le contrat est"
    assert normalize_text("le con-  \n  trat") == "le contrat"


def test_cesure_conservee_si_majuscule_ou_chiffre() -> None:
    assert normalize_text("Jean-\nPaul") == "Jean-\nPaul"
    assert normalize_text("article 12-\n3") == "article 12-\n3"


def test_espaces_et_lignes_vides() -> None:
    assert normalize_text("a   b  \n\n\n\n c \n") == "a b\n\nc"


def _pages(n: int) -> list[str]:
    words = ["un", "deux", "trois", "quatre", "cinq", "six"]
    return [
        f"CONTRAT DE TRAVAUX\nArticle {i}\nalpha {w}\nbravo {w}\ncharlie {w}\n"
        f"Texte unique {w} lorem.\nPage {i} sur 12\n{i}"
        for i, w in enumerate(words[:n], start=1)
    ]


def test_entetes_pieds_supprimes() -> None:
    result = remove_repeated_lines(_pages(4))
    for i, page in enumerate(result, start=1):
        assert "CONTRAT DE TRAVAUX" not in page
        assert "Page" not in page
        assert "Texte unique" in page
        assert f"Article {i}" in page


def test_pas_de_detection_sous_trois_pages() -> None:
    result = remove_repeated_lines(["ENTETE\ntexte a\n3", "ENTETE\ntexte b"])
    assert result[0].startswith("ENTETE")
    assert "3" not in result[0].split("\n")


def test_numeros_de_page_decores_en_bordure() -> None:
    page = "\n".join(["- 3 -", "Page 3", "texte", "3/12", "Page 3 sur 12"])
    assert remove_repeated_lines([page]) == ["texte"]


def test_nombre_seul_au_milieu_de_page_conserve() -> None:
    page = "\n".join(["Bordereau", "Désignation", "12", "Béton", "45", "Acier", "3", "fin", "bas"])
    assert remove_repeated_lines([page]) == [page]


_WORDS = ["un", "deux", "trois", "quatre"]


def _body(word: str) -> str:
    return "\n".join(f"ligne {k} {word * (k + 1)} distincte" for k in range(8))


def test_nombre_seul_au_milieu_conserve_meme_avec_pagination() -> None:
    pages = [f"{_body(w)}\n12\n{_body(w[::-1])}\n{i}" for i, w in enumerate(_WORDS, start=1)]
    result = remove_repeated_lines(pages)
    for i, page in enumerate(result, start=1):
        assert "\n12\n" in page
        assert not page.rstrip().endswith(f"\n{i}")


def test_numero_nu_en_sequence_supprime() -> None:
    pages = [f"{_body(w)}\n{i}" for i, w in enumerate(_WORDS, start=1)]
    assert remove_repeated_lines(pages) == [_body(w) for w in _WORDS]


def test_numero_nu_hors_sequence_conserve() -> None:
    pages = [f"{_body(w)}\n{n}" for w, n in zip(_WORDS, (40, 7, 123, 8), strict=True)]
    assert remove_repeated_lines(pages) == pages


def test_repere_de_tableau_intact() -> None:
    marker = TABLE_MARKER_PREFIX + "0"
    pages = [f"{marker}\n{_body(w)}\n{marker}" for w in _WORDS]
    assert remove_repeated_lines(pages) == pages


def test_ligne_non_repetee_conservee() -> None:
    pages = ["A\nb1\nc", "A\nb2\nd", "A\nb3\ne", "Z\nb4\nf"]
    result = remove_repeated_lines(pages)
    assert all(not p.startswith("A") for p in result[:3])
    assert result[3].startswith("Z")

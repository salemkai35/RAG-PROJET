"""Tests du classement des documents et de l'analyse des avenants (lot 7, parties pures)."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from contract_rag.amendments.classify import classify_document
from contract_rag.amendments.parse import parse_amendment
from contract_rag.amendments.types import AmendmentInfo, ChangeCandidate
from contract_rag.extraction.schema import ChunkInput
from contract_rag.ingestion.pipeline import parse_bytes
from contract_rag.parsing.chunking import chunk_document
from tests.fixtures.fake_contracts import ContractSpec, generate_corpus

D = Decimal


def mk_chunk(content: str, article_ref: str | None = None, title: str = "doc") -> ChunkInput:
    return ChunkInput(uuid.uuid4(), content, "", article_ref, 1, title)


def chunks_from_text(text: str, title: str = "doc") -> list[ChunkInput]:
    """Découpe un texte écrit à la main : un passage de préambule puis un passage par article."""
    parts = re.split(r"(?m)^(?=(?:Article|ARTICLE|Art\.)\s+\d)", text.strip())
    out: list[ChunkInput] = []
    for part in parts:
        m = re.match(r"(?:Article|ARTICLE|Art\.)\s+(\d+(?:\s*bis)?)", part)
        out.append(mk_chunk(part.strip(), m.group(1) if m else None, title))
    return out


# --------------------------------------------------------------------------- classification


def classify(
    title: str, text: str = "", *, filename: str = "doc.pdf", table: bool = False
) -> tuple[str, float, list[str]]:
    chunks = chunks_from_text(text, title) if text else []
    result = classify_document(title, filename, chunks, has_price_table=table)
    return result.kind, result.confidence, result.reasons


ARTICLES = "Article 1 - Objet\nTexte.\n\nArticle 2 - Prix\nTexte."


def test_classify_avenant_titre() -> None:
    kind, conf, reasons = classify("Avenant n° 2 au marché n° 045/2024", ARTICLES)
    assert kind == "avenant"
    assert conf >= 0.95
    assert reasons


def test_classify_avenant_par_le_texte_malgre_marche() -> None:
    text = (
        "Entre les soussignés : le Maître d'ouvrage et l'Entrepreneur.\n"
        "Vu le marché n° 045/2024 signé le 3 mai 2024 ;\n"
        "Article 1 - Objet\nLe présent avenant a pour objet de modifier le marché n° 045/2024."
    )
    kind, conf, _ = classify("Document scanné", text)
    assert kind == "avenant"
    assert conf == pytest.approx(0.8)


def test_classify_avenant_nom_de_fichier() -> None:
    kind, conf, _ = classify("", ARTICLES, filename="avenant_IAP-EP-2024-060-AV1.pdf")
    assert (kind, conf) == ("avenant", 0.95)


def test_classify_contrat() -> None:
    kind, conf, _ = classify("Marché de travaux – Construction d'une école", ARTICLES)
    assert (kind, conf) == ("contrat", 0.95)


def test_classify_contrat_par_le_texte() -> None:
    text = "MARCHÉ N° 12/2025\nEntre les soussignés :\nArticle 1 - Objet\nTexte."
    kind, conf, _ = classify("scan_001", text)
    assert (kind, conf) == ("contrat", 0.8)


def test_classify_contrat_sans_article_est_faible() -> None:
    kind, conf, _ = classify("Marché de travaux", "Quelques lignes sans article.")
    assert (kind, conf) == ("contrat", 0.5)


def test_classify_bordereau() -> None:
    kind, conf, _ = classify("Bordereau des prix unitaires", table=True)
    assert (kind, conf) == ("bordereau", 0.95)
    kind, conf, _ = classify("Devis quantitatif estimatif lot 2", table=True)
    assert kind == "bordereau"


def test_classify_bordereau_sans_tableau_est_faible() -> None:
    kind, conf, _ = classify("Bordereau des prix", "Texte libre.", table=False)
    assert (kind, conf) == ("bordereau", 0.5)


def test_classify_bordereau_par_contenu_de_tableaux() -> None:
    rows = "\n".join(f"| {i} | Béton | m3 | 10 | 5 000,00 | 50 000,00 |" for i in range(1, 8))
    kind, conf, reasons = classify("Lot 3", rows, table=True)
    assert kind == "bordereau"
    assert any("tableaux" in r for r in reasons)


def test_classify_bordereau_nom_de_fichier_malgre_titre_marche() -> None:
    kind, _, _ = classify(
        "Marché de travaux – école", ARTICLES, filename="bordereau_X.docx", table=True
    )
    assert kind == "bordereau"


def test_classify_cahier_des_charges() -> None:
    for title in (
        "CPS – Cahier des prescriptions spéciales",
        "CCTP lot gros œuvre",
        "Cahier des charges",
    ):
        assert classify(title, ARTICLES)[0] == "cahier_charges"
    assert classify("Pièce 4", "CCAP\nArticle 1 - Objet\nTexte.")[0] == "cahier_charges"


def test_classify_proces_verbal() -> None:
    assert classify("Procès-verbal de réception provisoire")[0] == "proces_verbal"
    kind, conf, _ = classify("PV de réception des travaux du marché n° 12/2024", ARTICLES)
    assert (kind, conf) == ("proces_verbal", 0.95)


def test_classify_pv_citant_un_avenant_reste_pv() -> None:
    title = "Procès-verbal de réception – travaux de l'avenant n° 1 au marché n° 12/2024"
    assert classify(title, ARTICLES)[0] == "proces_verbal"


def test_classify_annexe() -> None:
    assert classify("Annexe 3 au marché n° 12/2024", ARTICLES)[0] == "annexe"
    assert classify("ANNEXE : liste du personnel", ARTICLES)[0] == "annexe"
    assert classify("Annexe 1 à l'avenant n° 2", ARTICLES)[0] == "annexe"


def test_classify_autre() -> None:
    kind, conf, reasons = classify("Note de service", "Bonjour, ceci est une note.")
    assert kind == "autre"
    assert conf < 0.5
    assert reasons


# --------------------------------------------------------------------------- avenants à la main


@dataclass
class Expect:
    """Modification attendue : seuls les champs renseignés sont comparés."""

    change_type: str = "modified"
    topic: str | None = None
    target: str | None = None
    delta: str | None = None
    new_amount: str | None = None
    basis: str | None = None
    currency: str | None = None
    dur_delta: int | None = None
    new_dur: int | None = None
    approx: bool | None = None


@dataclass
class Case:
    name: str
    text: str
    number: str
    base: str
    signed: date | None
    expected: list[Expect]
    effective: date | None = None
    rule: str | None = None
    extra: dict[str, object] = field(default_factory=dict)


CASES: list[Case] = [
    Case(
        name="article 5 modifié, porté à X DA TTC",
        text="""AVENANT N° 2 AU MARCHÉ N° 045/2024

Vu le marché n° 045/2024 signé le 3 mai 2024 ;

Article 1 – Objet de l'avenant
Le présent avenant a pour objet de modifier le marché n° 045/2024.

Article 2 – Montant du marché
L'article 5 du marché est modifié comme suit :
« Le montant du marché est porté à 12 500 000,00 DA TTC. »

Article 3 – Dispositions inchangées
Les autres clauses du marché demeurent inchangées.

Fait à Alger, le 12 mars 2025
Le Maître d'ouvrage          L'Entrepreneur""",
        number="2",
        base="045/2024",
        signed=date(2025, 3, 12),
        expected=[
            Expect(
                topic="amount",
                target="5",
                new_amount="12500000.00",
                basis="TTC",
                currency="DZD",
            )
        ],
        rule=None,
    ),
    Case(
        name="suppression d'un article, nombre en lettres, effet explicite",
        text="""Avenant numéro deux au marché n° M-2023-17

Article 1 - Objet
Le présent avenant a pour objet de supprimer une clause.

Article 2 - Suppression de l'article 9
L'article 9 du marché relatif à la sous-traitance est supprimé.

Article 3 - Entrée en vigueur
Le présent avenant, signé le 5 janvier 2024, prend effet le 01/04/2025.""",
        number="2",
        base="M-2023-17",
        signed=date(2024, 1, 5),
        expected=[Expect(change_type="deleted", target="9", topic="other")],
        effective=date(2025, 4, 1),
    ),
    Case(
        name="ajout d'un article 12 bis",
        text="""AVENANT N° 4 AU MARCHÉ N° 77/2022

Article 1 - Objet
Le présent avenant a pour objet d'ajouter une clause d'assurance.

Article 2 - Assurances complémentaires
Il est ajouté au marché un article 12 bis intitulé « Assurances complémentaires » ainsi rédigé :
« L'entrepreneur souscrit une assurance tous risques chantier. »

Article 3 - Entrée en vigueur
Le présent avenant prend effet à compter de sa signature.""",
        number="4",
        base="77/2022",
        signed=None,
        expected=[Expect(change_type="added", target="12 bis")],
        rule="à compter de sa signature",
    ),
    Case(
        name="diminution hors taxes",
        text="""Avenant n°3 au marché n° 18/2021

Article 1 - Objet
Le présent avenant a pour objet de réduire la consistance des travaux.

Article 2 - Moins-value
Le montant du marché, fixé à 50 000 000,00 DA HT, est diminué de 1 250 000,00 DA hors taxes.

Article 3 - Entrée en vigueur
Le présent avenant prend effet à compter de sa notification.
Fait à Oran, le 2 février 2022""",
        number="3",
        base="18/2021",
        signed=date(2022, 2, 2),
        expected=[Expect(topic="amount", delta="-1250000.00", basis="HT", currency="DZD")],
        rule="à compter de sa notification",
    ),
    Case(
        name="prolongation en mois",
        text="""AVENANT N° 1 AU MARCHÉ N° 2024/033

Article 1 - Objet
Le présent avenant a pour objet de prolonger le délai.

Article 2 - Délai d'exécution
Le délai d'exécution du marché est prolongé de trois (03) mois
à compter de l'expiration du délai initial.

Article 3 - Clauses inchangées
Toutes les autres dispositions du marché demeurent applicables.""",
        number="1",
        base="2024/033",
        signed=None,
        expected=[Expect(topic="duration", dur_delta=90, approx=True)],
    ),
    Case(
        name="nombres en lettres, réduction du délai",
        text="""AVENANT N° 5 AU MARCHÉ N° 31/2020

Article 1 - Objet
Le présent avenant modifie le marché n° 31/2020.

Article 2 - Délai
Le délai d'exécution est réduit de quarante-cinq jours calendaires.

Article 3 - Montant
Le montant du marché est augmenté de deux millions de dinars.""",
        number="5",
        base="31/2020",
        signed=None,
        expected=[Expect(topic="duration", dur_delta=-45, approx=False), Expect(topic="amount")],
    ),
    Case(
        name="délai porté de A à B et pénalités, effet à une date en toutes lettres",
        text="""Avenant n° 6 au marché n° 99/2023

Article 1 - Objet
Le présent avenant a pour objet de modifier les articles 4 et 8 du marché.

Article 2 - Pénalités de retard
Le taux des pénalités de retard est porté à 1/500 par jour de retard.

Article 3 - Délai d'exécution
Le délai d'exécution est porté de 180 à 240 jours calendaires.

Article 4 - Avance forfaitaire
Conformément à l'article 12 du marché, l'avance forfaitaire demeure fixée à 10 %.

Article 5 - Entrée en vigueur
Le présent avenant prend effet à compter du 1er avril 2025.
Fait à Blida, le 20 mars 2025""",
        number="6",
        base="99/2023",
        signed=date(2025, 3, 20),
        expected=[Expect(topic="penalty"), Expect(topic="duration", new_dur=240, approx=False)],
        effective=date(2025, 4, 1),
    ),
    Case(
        name="augmentation avec renvoi piège à l'article 3 et article visé",
        text="""AVENANT N° 7 AU MARCHÉ N° 5/2022

Article 1 - Objet
Le présent avenant a pour objet de modifier le marché n° 5/2022.

Article 2 - Modification de l'article 6 du marché
Le montant du marché initial, fixé à 100 000 000,00 DA hors taxes,
est augmenté de 7 500 000,00 DA hors taxes.
Il est ainsi porté à 107 500 000,00 DA hors taxes.
Conformément à l'article 3 du marché initial, ce montant demeure ferme et non actualisable.""",
        number="7",
        base="5/2022",
        signed=None,
        expected=[
            Expect(
                topic="amount",
                target="6",
                delta="7500000.00",
                new_amount="107500000.00",
                basis="HT",
                currency="DZD",
            )
        ],
    ),
]


def matches(change: ChangeCandidate, exp: Expect) -> bool:
    checks = [
        change.change_type == exp.change_type,
        exp.topic is None or change.topic == exp.topic,
        exp.target is None or change.target_article_ref == exp.target,
        exp.delta is None or change.amount_delta == D(exp.delta),
        exp.new_amount is None or change.new_amount == D(exp.new_amount),
        exp.basis is None or change.amount_basis == exp.basis,
        exp.currency is None or change.currency == exp.currency,
        exp.dur_delta is None or change.duration_delta_days == D(exp.dur_delta),
        exp.new_dur is None or change.new_duration_days == D(exp.new_dur),
        exp.approx is None or change.duration_approx == exp.approx,
    ]
    return all(checks)


def parse_case(case: Case) -> tuple[list[ChunkInput], AmendmentInfo]:
    chunks = chunks_from_text(case.text, case.name)
    return chunks, parse_amendment(chunks)


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_hand_written_amendments(case: Case) -> None:
    chunks, info = parse_case(case)
    assert info.number == case.number
    assert info.base_reference == case.base
    assert info.base_reference_quote is not None
    assert case.base in info.base_reference_quote
    by_id = {c.chunk_id: c for c in chunks}
    assert info.base_reference_chunk_id is not None
    assert info.base_reference_quote in by_id[info.base_reference_chunk_id].content
    assert info.signed_date == case.signed
    assert info.effective_date == case.effective
    assert info.effective_rule == case.rule
    assert len(info.changes) == len(case.expected), [c.clause_title for c in info.changes]
    for change, exp in zip(info.changes, case.expected, strict=True):
        assert matches(change, exp), (change, exp)
        assert change.chunk_id is not None
        source = by_id[change.chunk_id].content
        assert change.quote in source
        assert 0 < len(change.quote) <= 400
        assert change.after_text in source
        assert not change.after_text.startswith("Article")


def test_amendment_pieges_renvoi_et_montant_initial() -> None:
    case = CASES[-1]
    _, info = parse_case(case)
    (change,) = info.changes
    # Le montant initial (fixé à 100 000 000) n'est ni un delta ni un nouveau montant ;
    # le renvoi à l'article 3 n'est pas la cible.
    assert change.amount_delta == D("7500000.00")
    assert change.new_amount == D("107500000.00")
    assert change.target_article_ref == "6"
    assert change.confidence == pytest.approx(0.9)
    assert change.provenance == "explicit"


def test_amendment_nombres_en_lettres_deduits() -> None:
    _, info = parse_case(CASES[5])
    change, amount = info.changes
    assert amount.amount_delta is None  # « deux millions de dinars » n'est pas converti
    assert change.provenance == "deduced"
    assert change.confidence == pytest.approx(0.7)
    assert change.duration_delta_days == D(-45)


def test_amendment_modification_sans_valeur_chiffree() -> None:
    _, info = parse_case(CASES[6])
    penalty = info.changes[0]
    assert penalty.topic == "penalty"
    assert penalty.confidence == pytest.approx(0.7)
    assert penalty.amount_delta is None
    # « Avance forfaitaire » (renvoi sans verbe de modification) n'est pas une modification.
    assert all(c.topic != "advance" for c in info.changes)


def test_amendment_texte_en_un_seul_passage() -> None:
    case = CASES[0]
    info = parse_amendment([mk_chunk(case.text)])
    assert info.number == "2"
    assert len(info.changes) == 1
    assert info.changes[0].new_amount == D("12500000.00")
    assert info.changes[0].quote in case.text


def test_amendment_vide() -> None:
    info = parse_amendment([])
    assert info.number is None
    assert info.changes == []
    assert info.base_reference is None


# --------------------------------------------------------------------------- corpus fictif


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[ContractSpec]]:
    out = tmp_path_factory.mktemp("corpus")
    return out, generate_corpus(out, n=20, seed=42)


def corpus_amendments(
    corpus: tuple[Path, list[ContractSpec]],
) -> list[tuple[ContractSpec, list[ChunkInput], AmendmentInfo]]:
    out_dir, specs = corpus
    result = []
    for spec in specs:
        if spec.kind != "avenant":
            continue
        doc = parse_bytes((out_dir / spec.filename).read_bytes())
        chunks = [
            ChunkInput(
                uuid.uuid4(), c.content, c.section_path, c.article_ref, c.page_start, spec.title
            )
            for c in chunk_document(doc)
        ]
        result.append((spec, chunks, parse_amendment(chunks)))
    return result


def test_corpus_amendments(corpus: tuple[Path, list[ContractSpec]]) -> None:
    items = corpus_amendments(corpus)
    assert len(items) == 2
    for spec, chunks, info in items:
        by_id = {c.chunk_id: c for c in chunks}
        assert info.number == spec.number.rsplit("-AV", 1)[1]
        assert info.base_reference == spec.base_contract_number
        assert info.base_reference_quote is not None
        assert info.base_reference_chunk_id is not None
        assert info.base_reference_quote in by_id[info.base_reference_chunk_id].content
        assert info.signed_date == date.fromisoformat(spec.date_signed)
        assert info.effective_date is None
        assert info.effective_rule is not None
        assert "notification" in info.effective_rule
        assert len(info.changes) == 2
        money, delay = info.changes
        assert money.topic == "amount"
        assert money.change_type == "modified"
        assert money.amount_delta == spec.amount_ht
        assert money.new_amount is not None
        assert money.amount_basis == "HT"
        assert money.currency == spec.currency
        assert money.target_article_ref is None  # renvoi à l'article 3 : pas la cible
        assert delay.topic == "duration"
        assert delay.duration_delta_days == D(spec.duration_days)
        assert delay.new_duration_days is not None
        assert delay.new_duration_days - D(spec.duration_days) > 0
        for change in info.changes:
            assert change.chunk_id is not None
            assert change.quote in by_id[change.chunk_id].content
            assert change.confidence == pytest.approx(0.9)


def test_corpus_classification(corpus: tuple[Path, list[ContractSpec]]) -> None:
    out_dir, specs = corpus
    kinds = {"contrat": "contrat", "avenant": "avenant", "bordereau": "bordereau"}
    ok = total = 0
    for spec in specs:
        if spec.kind not in kinds or spec.scanned_pages or spec.duplicate_of:
            continue
        doc = parse_bytes((out_dir / spec.filename).read_bytes())
        chunks = [
            ChunkInput(
                uuid.uuid4(), c.content, c.section_path, c.article_ref, c.page_start, spec.title
            )
            for c in chunk_document(doc)
        ]
        has_table = bool(spec.bordereau) or any(
            c.page_start is not None and "|" in c.content for c in chunks
        )
        got = classify_document(spec.title, spec.filename, chunks, has_price_table=has_table)
        total += 1
        ok += got.kind == kinds[spec.kind]
    assert total >= 3
    assert ok == total


# --------------------------------------------------------------------------- critère du lot


def test_detection_rate(corpus: tuple[Path, list[ContractSpec]]) -> None:
    """Au moins 90 % des modifications financières et de délai attendues sont bien détectées."""
    expected = 0
    found = 0

    def check(changes: list[ChangeCandidate], exp: Expect) -> None:
        nonlocal expected, found
        expected += 1
        found += any(matches(c, exp) for c in changes)

    for case in CASES:
        _, info = parse_case(case)
        for exp in case.expected:
            if any([exp.delta, exp.new_amount, exp.dur_delta is not None, exp.new_dur is not None]):
                check(info.changes, exp)
    for spec, _chunks, info in corpus_amendments(corpus):
        check(info.changes, Expect(delta=str(spec.amount_ht)))
        check(info.changes, Expect(dur_delta=spec.duration_days))
    rate = found / expected
    print(f"\nTaux de détection (montants, délais) : {found}/{expected} = {rate:.0%}")
    assert rate >= 0.9

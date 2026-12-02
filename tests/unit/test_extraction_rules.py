"""Tests des extracteurs par règles : cas unitaires variés + mesure sur le corpus fictif."""

# ruff: noqa: E501  (phrases françaises complètes : lisibilité avant longueur de ligne)

from __future__ import annotations

import re
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from contract_rag.extraction.rules import extract_rules
from contract_rag.extraction.schema import Candidate, ChunkInput, FieldName
from contract_rag.ingestion.pipeline import parse_bytes
from contract_rag.parsing.chunking import chunk_document
from tests.fixtures.fake_contracts import ContractSpec, fr_amount, generate_corpus

F = FieldName


# --------------------------------------------------------------------------- #
# Outils
# --------------------------------------------------------------------------- #
def chunk(
    content: str,
    title: str | None = None,
    *,
    ref: str | None = None,
    doc: str = "doc",
) -> ChunkInput:
    """Passage de test : ``title`` donne le chemin de section (« Article 4 - Montant… »)."""
    if title is None:
        path, art = "", ref
    else:
        path, art = f"Article {ref or '1'} - {title}", ref or "1"
    return ChunkInput(uuid.uuid4(), content, path, art, 1, doc)


def run(content: str, title: str | None = None, ref: str | None = None) -> list[Candidate]:
    return extract_rules([chunk(content, title, ref=ref)])


def of(cands: list[Candidate], field: FieldName) -> list[Candidate]:
    return [c for c in cands if c.field == field]


def one(cands: list[Candidate], field: FieldName) -> Candidate:
    found = of(cands, field)
    assert found, f"aucun candidat {field.value} dans {[c.field.value for c in cands]}"
    return max(found, key=lambda c: c.confidence)


def nums(cands: list[Candidate], field: FieldName) -> set[Decimal]:
    return {c.value_num for c in of(cands, field) if c.value_num is not None}


# --------------------------------------------------------------------------- #
# Invariants communs
# --------------------------------------------------------------------------- #
def test_invariants_quote_extractor_confidence() -> None:
    text = (
        "Article 3 - Pénalités de retard\n\n"
        "L'entrepreneur encourt une pénalité de 1/1000 du montant du marché par jour de retard. "
        "Le cumul des pénalités est plafonné à 10 % du montant du marché."
    )
    cands = run(text, "Pénalités de retard", ref="3")
    assert cands
    for c in cands:
        assert c.extractor == "rules-v1"
        assert c.quote and c.quote in text and len(c.quote) <= 300
        assert c.confidence in (0.9, 0.75)
        assert c.chunk_id is not None


def test_confidence_depends_on_article_title() -> None:
    sentence = "Une retenue de garantie de 5 % est opérée sur chaque acompte."
    in_title = one(run(sentence, "Retenue de garantie", ref="9"), F.RETENTION_RATE)
    elsewhere = one(run(sentence, "Divers", ref="9"), F.RETENTION_RATE)
    assert in_title.confidence == 0.9
    assert elsewhere.confidence == 0.75


def test_long_sentence_quote_is_bounded_and_contains_value() -> None:
    filler = "des travaux de toute nature " * 30
    text = f"Une retenue de garantie de 5 % est opérée sur {filler}chaque acompte."
    cand = one(run(text), F.RETENTION_RATE)
    assert len(cand.quote) <= 300 and cand.quote in text and "5 %" in cand.quote


def test_empty_input() -> None:
    assert extract_rules([]) == []
    assert extract_rules([chunk("")]) == []


# --------------------------------------------------------------------------- #
# contract_number
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("MARCHÉ DE TRAVAUX N° IAP-EP-2025-014\nConstruction d'un bloc", "IAP-EP-2025-014"),
        ("Le présent marché n° 15/2023/IAP est conclu entre les parties.", "15/2023/IAP"),
        ("Contrat n° MC-12-2024 relatif à la réhabilitation du centre.", "MC-12-2024"),
        ("Marché N° 07/2024 passé selon la procédure de gré à gré.", "07/2024"),
    ],
)
def test_contract_number_variants(text: str, expected: str) -> None:
    assert one(run(text), F.CONTRACT_NUMBER).value_text == expected


def test_contract_number_not_emitted_for_avenant() -> None:
    text = "AVENANT N° 2 AU MARCHÉ N° 15/2023/IAP\n\nEntre les soussignés :"
    assert of(run(text), F.CONTRACT_NUMBER) == []
    other = "Le présent avenant a pour objet de modifier le marché n° MC-12-2024."
    assert of(run(other), F.CONTRACT_NUMBER) == []


def test_contract_number_avenant_by_document_title() -> None:
    cands = extract_rules(
        [
            chunk("Avenant n° 1 au marché n° MC-12-2024", doc="avenant_x"),
            chunk("Vu le marché n° MC-12-2024 signé le 3 mars 2024.", doc="avenant_x"),
        ]
    )
    assert of(cands, F.CONTRACT_NUMBER) == []
    # ... mais le même texte dans un autre document n'est pas un avenant
    cands = extract_rules([chunk("Vu le marché n° MC-12-2024.", doc="marche_y")])
    assert one(cands, F.CONTRACT_NUMBER).value_text == "MC-12-2024"


def test_contract_number_ignores_other_numbers() -> None:
    text = "Vu la décision d'attribution n° 723/DEP/2025 du 20 juillet 2025 ;"
    assert of(run(text), F.CONTRACT_NUMBER) == []


def test_contract_number_confidence_preamble_vs_body() -> None:
    pre = one(run("MARCHÉ N° AB-12-2024"), F.CONTRACT_NUMBER)
    body = one(
        run("pour l'exécution du marché n° AB-12-2024.", "Obligations", ref="3"), F.CONTRACT_NUMBER
    )
    assert pre.confidence == 0.9 and body.confidence == 0.75


# --------------------------------------------------------------------------- #
# contractor
# --------------------------------------------------------------------------- #
def test_contractor_denomination_pdf_style() -> None:
    text = (
        "Entre les soussignés :\nL'IAP, établissement fictif, ci-après dénommé « le Maître d'ouvrage » ;\n"
        "D'une part,\nEt :\nSARL Amalou Constructions, au capital de 5 000 000,00 DA, immatriculée au\n"
        "registre du commerce sous le n° 22/00-5855124 B 22, représentée par M. Lyes Haddadj, en\n"
        "qualité de gérant, ci-après dénommée « l'Entrepreneur »\n;\nD'autre part,"
    )
    cands = run(text)
    assert one(cands, F.CONTRACTOR).value_text == "SARL Amalou Constructions"
    assert all("Maître" not in c.value_text for c in of(cands, F.CONTRACTOR))


def test_contractor_denomination_variants() -> None:
    a = "EURL Tizi Ouarda Génie Civil, sise à Béjaïa, ci-après désignée le Titulaire ;"
    b = "L'entreprise ETB Hadjar Nour, dont le siège est à Sétif, ci-après « l'Entreprise », s'engage."
    assert one(run(a), F.CONTRACTOR).value_text == "EURL Tizi Ouarda Génie Civil"
    assert one(run(b), F.CONTRACTOR).value_text == "ETB Hadjar Nour"


def test_contractor_titulaire_colon() -> None:
    cands = run("Titulaire : SPA Zerrane Travaux Publics, sise zone industrielle d'Alger.")
    assert one(cands, F.CONTRACTOR).value_text == "SPA Zerrane Travaux Publics"


def test_contractor_entreprise_in_preamble() -> None:
    text = "Entre les soussignés : le Maître d'ouvrage et l'entreprise SARL Belkadra Bâtiment, représentée par M. X."
    assert one(run(text), F.CONTRACTOR).value_text == "SARL Belkadra Bâtiment"


def test_contractor_not_extracted_for_generic_sentences() -> None:
    assert of(run("L'entreprise doit respecter les délais."), F.CONTRACTOR) == []
    assert (
        of(
            run("L'Entrepreneur exécute les travaux conformément aux règles de l'art."),
            F.CONTRACTOR,
        )
        == []
    )


# --------------------------------------------------------------------------- #
# signed_date
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Fait à Tala Nour, le 12 mars 2025, en trois (3) exemplaires originaux.",
            date(2025, 3, 12),
        ),
        (
            "Le présent contrat, signé le 12/03/2025 en trois exemplaires, prend effet.",
            date(2025, 3, 12),
        ),
        ("Fait à Oran le 1er avril 2024.", date(2024, 4, 1)),
        ("Fait à Aïn Tamsalt, le 5 février 2023 ; Le Maître d'ouvrage", date(2023, 2, 5)),
        ("Date de signature : 01.09.2024", date(2024, 9, 1)),
    ],
)
def test_signed_date_variants(text: str, expected: date) -> None:
    cand = one(run(text), F.SIGNED_DATE)
    assert cand.value_date == expected and cand.provenance == "explicit"


def test_signed_date_ignores_base_contract_date_and_other_dates() -> None:
    text = "Vu le marché n° IAP-EP-2024-060 signé le 18 décembre 2024 ;"
    assert of(run(text), F.SIGNED_DATE) == []
    other = (
        "L'entrepreneur remet une caution au plus tard le 3 avril 2025, conformément au contrat."
    )
    assert of(run(other), F.SIGNED_DATE) == []
    assert of(run("Fait à Alger, le 31/02/2025."), F.SIGNED_DATE) == []  # date impossible


# --------------------------------------------------------------------------- #
# amount_ht / amount_ttc
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Le montant du marché est fixé, hors taxes, à la somme de 12 345 678,90 DA.",
            "12345678.90",
        ),
        ("Le prix global du marché s'élève à 5 000 000,00 DZD HT.", "5000000.00"),
        ("Le montant global du marché hors taxes est de 1.234.567,50 DA.", "1234567.50"),
        ("Le marché est conclu pour un montant de 750 000,00 DA hors taxes.", "750000.00"),
    ],
)
def test_amount_ht_variants(text: str, expected: str) -> None:
    cand = one(run(text, "Montant du marché", ref="4"), F.AMOUNT_HT)
    assert cand.value_num == Decimal(expected) and cand.unit == "DZD"
    assert cand.confidence == 0.9 and not of(run(text), F.AMOUNT_TTC)


def test_amount_ttc_and_vat() -> None:
    text = (
        "La taxe sur la valeur ajoutée, au taux de 19 %, s'ajoute à ce montant à hauteur de "
        "2 345 678,00 DA, ce qui porte le montant toutes taxes comprises à 14 691 356,90 DA."
    )
    cands = run(text, "Montant du marché", ref="4")
    assert one(cands, F.AMOUNT_TTC).value_num == Decimal("14691356.90")
    assert of(cands, F.AMOUNT_HT) == []  # la TVA elle-même n'est pas un montant du marché
    assert one(cands, F.VAT_RATE).value_num == Decimal(19)


def test_amount_ht_and_ttc_same_sentence() -> None:
    text = "Le montant du marché est de 100 000,00 DA HT, soit 119 000,00 DA TTC."
    cands = run(text)
    assert one(cands, F.AMOUNT_HT).value_num == Decimal("100000.00")
    assert one(cands, F.AMOUNT_TTC).value_num == Decimal("119000.00")


def test_amount_traps_penalty_advance_bond_capital() -> None:
    texts = [
        "Une pénalité de un millième du montant du marché par jour de retard, soit 12 345,00 DA par jour.",
        "Une avance forfaitaire de 15 % du montant du marché, soit 1 500 000,00 DA hors taxes, est accordée.",
        "La caution de bonne exécution est égale à 5 % du montant du marché, soit 500 000,00 DA hors taxes.",
        "La société, au capital de 5 000 000,00 DA, représentée par M. X, signe le marché.",
        "Le cumul de la retenue de garantie ne peut excéder 250 000,00 DA hors taxes.",
        "Il est opéré une retenue sur le montant de chaque situation, soit 80 000,00 DA hors taxes.",
    ]
    for t in texts:
        cands = run(t, "Montant du marché", ref="4")
        assert of(cands, F.AMOUNT_HT) == [], t
        assert of(cands, F.AMOUNT_TTC) == [], t


def test_amount_avenant_not_emitted() -> None:
    cands = extract_rules(
        [
            chunk("AVENANT N° 1 AU MARCHÉ N° X-1", doc="avenant_1"),
            chunk(
                "Le montant du marché initial, fixé à 100 000,00 DA hors taxes, est porté à 110 000,00 DA hors taxes.",
                "Incidence financière",
                doc="avenant_1",
            ),
        ]
    )
    assert of(cands, F.AMOUNT_HT) == []


def test_amount_without_keyword_or_tax_status_is_ignored() -> None:
    assert of(run("Le versement de 12 345,00 DA est effectué demain."), F.AMOUNT_HT) == []
    assert of(run("Le montant du marché est de 1 000 000,00 DA."), F.AMOUNT_HT) == []


# --------------------------------------------------------------------------- #
# vat_rate
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected", "prov"),
    [
        ("Le montant est majoré de la TVA (19 %).", 19, "explicit"),
        ("La taxe sur la valeur ajoutée est calculée au taux de 9 %.", 9, "explicit"),
        ("TVA au taux de dix-neuf pour cent (19 %) en sus.", 19, "explicit"),
        ("Les prix s'entendent hors TVA, au taux de dix-neuf pour cent.", 19, "deduced"),
    ],
)
def test_vat_rate_variants(text: str, expected: int, prov: str) -> None:
    cand = one(run(text), F.VAT_RATE)
    assert cand.value_num == Decimal(expected) and cand.provenance == prov


def test_vat_rate_not_taken_from_other_percentages() -> None:
    cands = run("Il est opéré une retenue de garantie de 5 % ; la TVA est due en sus.")
    assert of(cands, F.VAT_RATE) == []


# --------------------------------------------------------------------------- #
# duration
# --------------------------------------------------------------------------- #
def test_duration_days_explicit() -> None:
    text = "Le délai d'exécution des travaux est fixé à 180 jours calendaires, à compter de l'ordre de service."
    cand = one(run(text, "Délai d'exécution", ref="5"), F.DURATION)
    assert (cand.value_num, cand.unit, cand.provenance, cand.confidence) == (
        Decimal(180),
        "jours",
        "explicit",
        0.9,
    )


def test_duration_words_with_parenthesis_is_explicit() -> None:
    cand = one(run("Le délai d'exécution est fixé à trois (3) mois."), F.DURATION)
    assert (cand.value_num, cand.unit, cand.provenance) == (Decimal(3), "mois", "explicit")


def test_duration_words_only_is_deduced() -> None:
    cand = one(run("Le délai d'exécution du marché est de trois mois."), F.DURATION)
    assert (cand.value_num, cand.unit, cand.provenance) == (Decimal(3), "mois", "deduced")
    cand = one(run("La durée d'exécution est de vingt-quatre mois."), F.DURATION)
    assert cand.value_num == Decimal(24)


def test_duration_after_service_order() -> None:
    text = "L'entrepreneur réalise les travaux dans un délai de 8 mois à compter de l'ordre de service de démarrage."
    cand = one(run(text), F.DURATION)
    assert (cand.value_num, cand.unit) == (Decimal(8), "mois")


def test_duration_traps() -> None:
    texts = [
        "Chaque situation est réglée dans un délai de 45 jours à compter de la réception de la facture.",
        "L'avance est accordée dans un délai de trente (30) jours après la notification de l'ordre de service.",
        "Le dépassement du délai d'exécution fixé par l'article 5 donne lieu à des pénalités de 30 jours.",
        "Un planning compatible avec le délai d'exécution est remis dans les quinze (15) jours.",
    ]
    for t in texts:
        assert of(run(t), F.DURATION) == [], t


# --------------------------------------------------------------------------- #
# payment_terms
# --------------------------------------------------------------------------- #
def test_payment_terms_article() -> None:
    text = (
        "Article 8 - Modalités de paiement\n\n"
        "Les paiements sont effectués par virement bancaire sur présentation de situations mensuelles. "
        "Chaque situation est réglée dans un délai de quarante-cinq (45) jours à compter de la réception de la facture."
    )
    cands = of(run(text, "Modalités de paiement", ref="8"), F.PAYMENT_TERMS)
    assert len(cands) == 2 and all(c.confidence == 0.9 for c in cands)
    delay = next(c for c in cands if c.value_num is not None)
    assert (
        delay.value_num == Decimal(45) and delay.unit == "jours" and delay.provenance == "explicit"
    )
    assert "quarante-cinq (45) jours" in delay.value_text
    assert all(not c.value_text.lower().startswith("article") for c in cands)


def test_payment_terms_other_formulations() -> None:
    a = run(
        "Le règlement intervient sous 30 jours à compter du dépôt de la facture.",
        "Paiement",
        ref="6",
    )
    assert one(a, F.PAYMENT_TERMS).value_num == Decimal(30)
    b = run(
        "Les situations de travaux sont payées dans un délai de soixante jours.",
        "Paiement",
        ref="6",
    )
    cand = one(b, F.PAYMENT_TERMS)
    assert (cand.value_num, cand.provenance) == (Decimal(60), "deduced")
    c = run("Le paiement est effectué dans un délai de 30 jours après facture.", "Divers", ref="12")
    assert one(c, F.PAYMENT_TERMS).confidence == 0.75


def test_payment_terms_ignores_unrelated_articles() -> None:
    assert (
        of(
            run("Le délai de réponse du maître d'ouvrage est de 10 jours.", "Litiges", ref="14"),
            F.PAYMENT_TERMS,
        )
        == []
    )


# --------------------------------------------------------------------------- #
# advance / retention / bond / cap
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Une avance forfaitaire de quinze pour cent (15 %) est accordée à l'entrepreneur.", 15),
        ("L'avance forfaitaire est fixée à 10% du montant du marché.", 10),
        ("Le maître d'ouvrage verse une avance de démarrage de 20 pour cent contre caution.", 20),
        ("Il est accordé une avance de cinq pour cent.", 5),
    ],
)
def test_advance_rate_variants(text: str, expected: int) -> None:
    assert one(run(text, "Avance forfaitaire", ref="7"), F.ADVANCE_RATE).value_num == Decimal(
        expected
    )


def test_advance_rate_ignores_reimbursement_ceiling() -> None:
    text = (
        "L'avance est remboursée par précompte sur chaque situation, jusqu'à l'atteinte de "
        "quatre-vingts pour cent (80 %) du montant du marché."
    )
    assert of(run(text, "Avance forfaitaire", ref="7"), F.ADVANCE_RATE) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Il est opéré sur chaque acompte une retenue de garantie de cinq pour cent (5 %).", 5),
        ("Une retenue de garantie de 10% est prélevée sur chaque situation.", 10),
        ("La retenue de garantie est fixée à 5 pour cent du montant de chaque décompte.", 5),
        (
            "Une retenue de 7,5 % est opérée à titre de garantie sur chaque paiement.",
            Decimal("7.5"),
        ),
    ],
)
def test_retention_rate_variants(text: str, expected: int | Decimal) -> None:
    assert one(run(text, "Retenue de garantie", ref="9"), F.RETENTION_RATE).value_num == Decimal(
        expected
    )


def test_retention_rate_ignores_cross_reference_and_other_rates() -> None:
    a = run("Conformément à l'article 7, la retenue de garantie est de 5 %.")
    assert nums(a, F.RETENTION_RATE) == {Decimal(5)}
    b = run("La retenue de garantie est restituée après la réception, sous réserve de l'article 7.")
    assert of(b, F.RETENTION_RATE) == []
    c = run("Une avance de 15 % est accordée ; la retenue de garantie sera restituée à 100 %.")
    assert of(c, F.RETENTION_RATE) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "L'entrepreneur remet une caution de bonne exécution égale à dix pour cent (10 %) du montant.",
            10,
        ),
        ("Une caution de bonne exécution de 5 % du montant du marché est exigée.", 5),
        ("Le cautionnement définitif est fixé à 3 % du montant des travaux.", 3),
        ("Une garantie de bonne exécution de cinq pour cent est constituée.", 5),
    ],
)
def test_performance_bond_variants(text: str, expected: int) -> None:
    assert one(
        run(text, "Caution de bonne exécution", ref="10"), F.PERFORMANCE_BOND_RATE
    ).value_num == Decimal(expected)


def test_performance_bond_not_confused_with_advance_guarantee() -> None:
    text = "L'avance est garantie par une caution de restitution d'avance de 15 %."
    assert of(run(text), F.PERFORMANCE_BOND_RATE) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Le cumul des pénalités est plafonné à dix pour cent (10 %) du montant du marché.", 10),
        ("Les pénalités de retard ne peuvent excéder 5 % du montant initial.", 5),
        ("Le montant des pénalités ne peut dépasser 8% du marché.", 8),
        ("Les pénalités sont plafonnées à 10 % du montant du marché.", 10),
    ],
)
def test_penalty_cap_variants(text: str, expected: int) -> None:
    assert one(run(text, "Pénalités de retard", ref="6"), F.PENALTY_CAP_RATE).value_num == Decimal(
        expected
    )


def test_penalty_cap_not_taken_from_retention_cap() -> None:
    text = "La retenue de garantie ne peut excéder 5 % du montant du marché."
    assert of(run(text), F.PENALTY_CAP_RATE) == []
    assert nums(run(text), F.RETENTION_RATE) == {Decimal(5)}


# --------------------------------------------------------------------------- #
# penalty_rate
# --------------------------------------------------------------------------- #
def test_penalty_rate_fraction() -> None:
    text = (
        "Une pénalité de 1/1000 du montant du marché est appliquée par jour calendaire de retard."
    )
    cand = one(run(text, "Pénalités de retard", ref="6"), F.PENALTY_RATE)
    assert (cand.value_num, cand.value_text, cand.provenance) == (
        Decimal("0.001"),
        "1/1000",
        "explicit",
    )


def test_penalty_rate_words_with_fraction_in_parenthesis() -> None:
    text = "Pénalité de un millième (1/1000) du montant du marché par jour de retard, soit 12 345,00 DA par jour."
    cand = one(run(text), F.PENALTY_RATE)
    assert (cand.value_num, cand.provenance) == (Decimal("0.001"), "explicit")


def test_penalty_rate_words_only_is_deduced() -> None:
    cand = one(
        run("L'entrepreneur encourt une pénalité d'un millième du montant par jour de retard."),
        F.PENALTY_RATE,
    )
    assert (cand.value_num, cand.provenance) == (Decimal("0.001"), "deduced")


def test_penalty_rate_pour_mille_and_percent() -> None:
    a = one(run("Pénalité de 1 pour mille par jour calendaire de retard."), F.PENALTY_RATE)
    assert (a.value_num, a.provenance) == (Decimal("0.001"), "deduced")
    b = one(run("Il est appliqué une pénalité de 0,1 % par jour de retard."), F.PENALTY_RATE)
    assert b.value_num == Decimal("0.001")
    c = one(run("Les pénalités de retard sont de 2/1 000 par jour calendaire."), F.PENALTY_RATE)
    assert c.value_num == Decimal("0.002")


def test_penalty_rate_ignores_cap_and_non_daily() -> None:
    cap = "Les pénalités de retard sont plafonnées à 10 % du montant du marché."
    assert of(run(cap), F.PENALTY_RATE) == []
    both = "La pénalité est de 1/1000 par jour de retard, plafonnée à 10 %."
    assert nums(run(both), F.PENALTY_RATE) == {Decimal("0.001")}
    assert nums(run(both), F.PENALTY_CAP_RATE) == {Decimal(10)}
    date_like = "En cas de retard, le courrier du 12/03/2025 fait foi."
    assert of(run(date_like), F.PENALTY_RATE) == []


# --------------------------------------------------------------------------- #
# warranty_period
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("text", "value", "unit"),
    [
        (
            "Le délai de garantie est de douze (12) mois à compter de la réception provisoire.",
            12,
            "mois",
        ),
        ("Le marché est assorti d'une garantie de un (1) an à compter de la réception.", 1, "ans"),
        (
            "La réception définitive est prononcée à l'expiration d'un délai de garantie d'un (1) an.",
            1,
            "ans",
        ),
        ("La période de garantie est fixée à 24 mois.", 24, "mois"),
    ],
)
def test_warranty_variants(text: str, value: int, unit: str) -> None:
    cand = one(run(text, "Réception", ref="12"), F.WARRANTY_PERIOD)
    assert (cand.value_num, cand.unit) == (Decimal(value), unit)


def test_warranty_words_only_is_deduced_and_traps() -> None:
    cand = one(run("Le délai de garantie est de deux ans."), F.WARRANTY_PERIOD)
    assert (cand.value_num, cand.provenance) == (Decimal(2), "deduced")
    assert (
        of(run("Une retenue de garantie de cinq pour cent (5 %) est opérée."), F.WARRANTY_PERIOD)
        == []
    )
    assert (
        of(
            run("La retenue de garantie est restituée dans le mois suivant la réception."),
            F.WARRANTY_PERIOD,
        )
        == []
    )


# --------------------------------------------------------------------------- #
# Découpage en phrases (abréviations, listes)
# --------------------------------------------------------------------------- #
def test_abbreviations_do_not_split_sentences() -> None:
    text = "Fait à Alger, le 3 mai 2025, par M. Karim Benzerroug, directeur, et Mme Nadia Zeroual, gérante."
    assert one(run(text), F.SIGNED_DATE).value_date == date(2025, 5, 3)


def test_deduplication_per_chunk() -> None:
    text = "Retenue de garantie de 5 %. Retenue de garantie de 5 %."
    assert len(of(run(text), F.RETENTION_RATE)) == 1


# --------------------------------------------------------------------------- #
# Mesure sur le corpus fictif
# --------------------------------------------------------------------------- #
def _pct(text: str, pattern: str) -> Decimal | None:
    m = re.search(pattern, text, re.S)
    return Decimal(m.group(1)) if m else None


def _truth(spec: ContractSpec) -> dict[FieldName, object]:
    """Vérité terrain d'un contrat, limitée à ce qui figure dans le texte natif (hors scans)."""
    text = "\n".join(
        p
        for a in spec.articles
        if a.number not in spec.scanned_article_numbers
        for p in (a.heading_line, *a.paragraphs)
    )
    flat = re.sub(r"\s+", " ", text)
    truth: dict[FieldName, object] = {
        F.CONTRACT_NUMBER: spec.number,
        F.CONTRACTOR: spec.company,
        F.SIGNED_DATE: date.fromisoformat(spec.date_signed),
    }
    if spec.kind == "avenant":
        return truth
    if fr_amount(spec.amount_ht) in flat:
        truth[F.AMOUNT_HT] = spec.amount_ht
    if f"{spec.duration_days} jours calendaires" in flat:
        truth[F.DURATION] = Decimal(spec.duration_days)
    rules = {
        F.RETENTION_RATE: r"retenue de garantie de [^()]*\((\d+) ?%\)",
        F.ADVANCE_RATE: r"avance forfaitaire de [^()]*\((\d+) ?%\)",
        F.PERFORMANCE_BOND_RATE: r"caution de bonne exécution égale à [^()]*\((\d+) ?%\)",
        F.PENALTY_CAP_RATE: r"plafonné à [^()]*\((\d+) ?%\)",
        F.VAT_RATE: r"au taux de (\d+) ?%",
    }
    for field, pattern in rules.items():
        value = _pct(flat, pattern)
        if value is not None:
            truth[field] = value
    if "(1/1000)" in flat:
        truth[F.PENALTY_RATE] = Decimal("0.001")
    if "délai de garantie d'un (1) an" in flat:
        truth[F.WARRANTY_PERIOD] = Decimal(1)
    return truth


def _actual(cand: Candidate) -> object:
    if cand.field in (F.CONTRACT_NUMBER, F.CONTRACTOR):
        return cand.value_text
    if cand.field == F.SIGNED_DATE:
        return cand.value_date
    return cand.value_num


def test_corpus_accuracy(tmp_path: Path) -> None:
    specs = generate_corpus(tmp_path, n=20)
    hits: dict[FieldName, list[bool]] = {}
    all_cands = 0
    bad_quotes: list[str] = []
    for spec in specs:
        if spec.duplicate_of:
            continue
        doc = parse_bytes((tmp_path / spec.filename).read_bytes())
        stem = Path(spec.filename).stem
        chunks = [
            ChunkInput(uuid.uuid4(), c.content, c.section_path, c.article_ref, c.page_start, stem)
            for c in chunk_document(doc)
        ]
        by_id = {c.chunk_id: c for c in chunks}
        cands = extract_rules(chunks)
        for cand in cands:
            all_cands += 1
            src = by_id[cand.chunk_id] if cand.chunk_id else None
            if src is None or cand.quote not in src.content or not 0 < len(cand.quote) <= 300:
                bad_quotes.append(f"{spec.filename}:{cand.field.value}:{cand.quote[:60]!r}")
        for field, expected in _truth(spec).items():
            if field == F.CONTRACT_NUMBER and spec.kind == "avenant":
                continue
            found = of(cands, field)
            best = max(found, key=lambda c: c.confidence) if found else None
            hits.setdefault(field, []).append(best is not None and _actual(best) == expected)
        if (
            spec.kind == "avenant"
        ):  # le n° du marché de base ne doit pas être pris pour celui de l'avenant
            hits.setdefault(F.CONTRACT_NUMBER, []).append(not of(cands, F.CONTRACT_NUMBER))
    total = sum(len(v) for v in hits.values())
    correct = sum(sum(v) for v in hits.values())
    print()
    for field in FieldName:
        if field in hits:
            ok = sum(hits[field])
            print(f"  {field.value:22s} {ok}/{len(hits[field])} = {ok / len(hits[field]):.2f}")
    print(f"  {'GLOBAL':22s} {correct}/{total} = {correct / total:.3f} ; candidats : {all_cands}")
    assert not bad_quotes, bad_quotes[:5]
    assert all_cands > 100
    assert correct / total >= 0.90
    for field in (F.CONTRACT_NUMBER, F.CONTRACTOR, F.SIGNED_DATE, F.AMOUNT_HT, F.DURATION):
        assert sum(hits[field]) / len(hits[field]) >= 0.9, field.value

"""Tests du moteur d'état consolidé (valeurs calculées à la main)."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from contract_rag.amendments.consolidation import consolidate
from contract_rag.amendments.types import AmendmentRecord, BaseFacts, ChangeRecord
from contract_rag.comparison.types import DocumentRef

D = Decimal
BASE_DOC = DocumentRef(uuid.uuid4(), "Marché 12/2024", "marche.pdf")
ARTICLES = [
    ("1", "Objet du marché", "Travaux de route."),
    ("2", "Montant du marché", "Le montant est de 1000."),
    ("3", "Délai d'exécution", "Le délai est de 100 jours."),
    ("4", "Pénalités", "10 pour mille."),
]


def make_base(**kw: Any) -> BaseFacts:
    params: dict[str, Any] = {
        "document": BASE_DOC,
        "amount_ht": D("1000.00"),
        "currency": "DZD",
        "duration_days": D("100"),
        "duration_approx": False,
        "signed_date": date(2024, 1, 1),
        "articles": [],
    }
    params.update(kw)
    return BaseFacts(**params)


def make_change(**kw: Any) -> ChangeRecord:
    params: dict[str, Any] = {
        "change_id": uuid.uuid4(),
        "change_type": "modified",
        "topic": "amount",
        "target_article_ref": None,
        "clause_title": "Montant",
        "after_text": "",
        "amount_delta": None,
        "new_amount": None,
        "amount_basis": None,
        "currency": None,
        "duration_delta_days": None,
        "new_duration_days": None,
        "duration_approx": False,
        "validated": True,
        "page_no": 1,
        "quote": "extrait",
    }
    params.update(kw)
    return ChangeRecord(**params)


def make_amendment(
    number: str | None,
    changes: list[ChangeRecord],
    *,
    effective: date | None = None,
    signed: date | None = None,
    link_validated: bool = True,
    title: str | None = None,
) -> AmendmentRecord:
    doc = DocumentRef(uuid.uuid4(), title or f"Avenant {number}", "av.pdf")
    return AmendmentRecord(uuid.uuid4(), doc, number, signed, effective, link_validated, changes)


AS_OF = date(2026, 1, 1)


def test_deux_avenants_successifs_delta_puis_total() -> None:
    # 1000000.00 + 200000 = 1200000.00 ; puis « porté à » 1500000 -> delta 300000
    base = make_base(amount_ht=D("1000000.00"))
    av1 = make_amendment("1", [make_change(amount_delta=D("200000"))], effective=date(2025, 3, 1))
    av2 = make_amendment("2", [make_change(new_amount=D("1500000"))], effective=date(2025, 6, 1))
    state = consolidate(base, [av2, av1], as_of=AS_OF)
    assert state.amount_ht == D("1500000.00")
    assert state.applied == [av1.amendment_id, av2.amendment_id]
    first, second = state.timeline
    assert (first.before, first.after, first.delta) == (
        D("1000000.00"),
        D("1200000.00"),
        D("200000.00"),
    )
    assert (second.before, second.after, second.delta) == (
        D("1200000.00"),
        D("1500000.00"),
        D("300000.00"),
    )
    assert second.field == "amount_ht"
    assert second.effective_date == date(2025, 6, 1)
    assert state.warnings == []


def test_meme_date_ordre_par_numero_numerique() -> None:
    # Ordre correct : n°2 (+100 -> 1100) puis n°10 (porté à 1500, delta 400) = 1500.
    # Ordre alphabétique erroné : 10 (1500) puis 2 (+100) = 1600.
    av2 = make_amendment("2", [make_change(amount_delta=D("100"))], effective=date(2025, 5, 1))
    av10 = make_amendment("10", [make_change(new_amount=D("1500"))], effective=date(2025, 5, 1))
    state = consolidate(make_base(), [av10, av2], as_of=AS_OF)
    assert state.applied == [av2.amendment_id, av10.amendment_id]
    assert state.amount_ht == D("1500.00")
    assert state.timeline[1].delta == D("400.00")


def test_avenant_posterieur_a_as_of_ignore() -> None:
    av = make_amendment("1", [make_change(amount_delta=D("100"))], effective=date(2025, 6, 1))
    state = consolidate(make_base(), [av], as_of=date(2025, 4, 1))
    assert state.amount_ht == D("1000.00")
    assert state.applied == []
    assert state.timeline == []
    assert state.ignored[0][0] == av.amendment_id
    assert "postérieur" in state.ignored[0][1]


def test_avenant_non_valide_ignore_puis_inclus_en_apercu() -> None:
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("250"))],
        effective=date(2025, 6, 1),
        link_validated=False,
    )
    strict = consolidate(make_base(), [av], as_of=AS_OF)
    assert strict.amount_ht == D("1000.00")
    assert strict.ignored == [(av.amendment_id, "rattachement non validé")]
    assert strict.warnings == []

    preview = consolidate(make_base(), [av], as_of=AS_OF, include_unvalidated=True)
    assert preview.include_unvalidated is True
    assert preview.amount_ht == D("1250.00")  # 1000 + 250
    assert preview.applied == [av.amendment_id]
    assert preview.timeline[0].validated is False
    assert "aperçu incluant des éléments non validés" in preview.warnings


def test_modification_non_validee() -> None:
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("300"), validated=False)],
        effective=date(2025, 6, 1),
    )
    strict = consolidate(make_base(), [av], as_of=AS_OF)
    assert strict.amount_ht == D("1000.00")
    assert strict.timeline == []
    assert strict.applied == [av.amendment_id]  # l'avenant est pris en compte, pas la modif
    assert any("non validée" in w for w in strict.warnings)

    preview = consolidate(make_base(), [av], as_of=AS_OF, include_unvalidated=True)
    assert preview.amount_ht == D("1300.00")  # 1000 + 300
    assert preview.timeline[0].validated is False
    assert "aperçu incluant des éléments non validés" in preview.warnings


def test_incoherence_nouveau_montant_different_de_avant_plus_delta() -> None:
    # avant 1000 + delta 100 = 1100 ≠ 1200 explicite -> on retient 1200, delta réel 200
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("100"), new_amount=D("1200"))],
        effective=date(2025, 6, 1),
    )
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1200.00")
    entry = state.timeline[0]
    assert entry.delta == D("200.00")
    assert any("incohérence" in n for n in entry.notes)


def test_coherence_a_un_centime_pres_sans_note() -> None:
    # 1000 + 100.005 -> 100.01 (ROUND_HALF_UP) = 1100.01 ; new 1100.01 : cohérent
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("100.005"), new_amount=D("1100.01"))],
        effective=date(2025, 6, 1),
    )
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1100.01")
    assert state.timeline[0].notes == []


def test_arrondi_demi_superieur() -> None:
    # 1000.00 + 0.005 -> 0.01 (ROUND_HALF_UP) -> 1000.01
    av = make_amendment("1", [make_change(amount_delta=D("0.005"))], effective=date(2025, 6, 1))
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1000.01")


def test_montant_ttc_non_applique() -> None:
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("200"), amount_basis="TTC")],
        effective=date(2025, 6, 1),
    )
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1000.00")
    assert state.timeline == []
    assert any("montant TTC : non converti" in w for w in state.warnings)


def test_devise_differente_non_appliquee() -> None:
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("200"), currency="EUR")],
        effective=date(2025, 6, 1),
    )
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1000.00")
    assert state.currency == "DZD"
    assert state.timeline == []
    assert any("devise" in w for w in state.warnings)


def test_base_inconnue_et_delta_seul_montant_inconnu() -> None:
    av = make_amendment("1", [make_change(amount_delta=D("500"))], effective=date(2025, 6, 1))
    state = consolidate(make_base(amount_ht=None), [av], as_of=AS_OF)
    assert state.amount_ht is None
    entry = state.timeline[0]
    assert (entry.before, entry.after, entry.delta) == (None, None, D("500.00"))
    assert entry.notes


def test_delai_en_mois_approximatif() -> None:
    # 100 j + 60 j (2 mois ≈ 60 j, approximatif) = 160 j, approximatif
    av = make_amendment(
        "1",
        [
            make_change(
                topic="duration",
                clause_title="Délai",
                duration_delta_days=D("60"),
                duration_approx=True,
            )
        ],
        effective=date(2025, 6, 1),
    )
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.duration_days == D("160")
    assert state.duration_approx is True
    entry = state.timeline[0]
    assert entry.field == "duration_days"
    assert (entry.before, entry.after, entry.delta) == (D("100"), D("160"), D("60"))
    assert state.amount_ht == D("1000.00")


def test_delai_nouveau_total_explicite_calcule_delta() -> None:
    # porté à 120 j : delta = 120 - 100 = 20 ; non approximatif
    av = make_amendment(
        "1",
        [make_change(topic="duration", new_duration_days=D("120"))],
        effective=date(2025, 6, 1),
    )
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.duration_days == D("120")
    assert state.duration_approx is False
    assert state.timeline[0].delta == D("20")


def test_date_effet_absente_utilise_date_signature() -> None:
    av = make_amendment("1", [make_change(amount_delta=D("100"))], signed=date(2025, 2, 1))
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1100.00")
    entry = state.timeline[0]
    assert entry.effective_date == date(2025, 2, 1)
    assert "date d'effet non précisée : date de signature utilisée" in entry.notes


def test_aucune_date_ignore() -> None:
    av = make_amendment("1", [make_change(amount_delta=D("100"))])
    state = consolidate(make_base(), [av], as_of=AS_OF)
    assert state.amount_ht == D("1000.00")
    assert state.applied == []
    assert state.ignored[0][0] == av.amendment_id
    assert "sans date" in state.ignored[0][1]


def test_etat_a_date_anterieure_a_tout_avenant_est_initial() -> None:
    base = make_base(articles=list(ARTICLES))
    av = make_amendment(
        "1",
        [make_change(amount_delta=D("100"), after_text="Nouveau montant")],
        effective=date(2025, 6, 1),
    )
    state = consolidate(base, [av], as_of=date(2024, 12, 31))
    assert state.amount_ht == D("1000.00")
    assert state.duration_days == D("100")
    assert state.timeline == []
    assert state.applied == []
    assert [c.status for c in state.clauses] == ["initial"] * 4
    assert [c.current_text for c in state.clauses] == [a[2] for a in ARTICLES]
    assert state.base == BASE_DOC


def _clauses_state(changes: list[ChangeRecord]) -> Any:
    base = make_base(articles=list(ARTICLES))
    av = make_amendment("1", changes, effective=date(2025, 6, 1))
    return consolidate(base, [av], as_of=AS_OF)


def test_clause_modifiee_par_numero_explicite() -> None:
    state = _clauses_state(
        [
            make_change(
                topic="penalty",
                target_article_ref="4",
                clause_title="Pénalités",
                after_text="5 pour mille.",
            )
        ]
    )
    clause = state.clauses[3]
    assert clause.status == "modified"
    assert clause.current_text == "5 pour mille."
    assert clause.modified_by == ["Avenant n° 1 (2025-06-01)"]
    assert state.clauses[0].status == "initial"


def test_clause_modifiee_par_theme_montant_et_delai() -> None:
    state = _clauses_state(
        [
            make_change(clause_title="Nouveau prix", after_text="Montant porté à 1500."),
            make_change(
                topic="duration", clause_title="Prolongation", after_text="Délai porté à 120 j."
            ),
        ]
    )
    assert state.clauses[1].current_text == "Montant porté à 1500."
    assert state.clauses[1].status == "modified"
    assert state.clauses[2].current_text == "Délai porté à 120 j."
    assert state.clauses[2].modified_by == ["Avenant n° 1 (2025-06-01)"]


def test_clause_ajoutee() -> None:
    state = _clauses_state(
        [
            make_change(
                change_type="added",
                topic="other",
                target_article_ref="5",
                clause_title="Révision des prix",
                after_text="Les prix sont révisables.",
            )
        ]
    )
    assert len(state.clauses) == 5
    new = state.clauses[4]
    assert (new.article_ref, new.title, new.status) == ("5", "Révision des prix", "added")
    assert new.current_text == "Les prix sont révisables."
    assert state.warnings == []


def test_clause_supprimee() -> None:
    state = _clauses_state(
        [make_change(change_type="deleted", topic="penalty", target_article_ref="Article 4")]
    )
    clause = state.clauses[3]
    assert clause.status == "deleted"
    assert clause.modified_by == ["Avenant n° 1 (2025-06-01)"]
    assert len(state.clauses) == 4


def test_clause_cible_introuvable_ajoutee_avec_avertissement() -> None:
    state = _clauses_state(
        [
            make_change(
                topic="other",
                target_article_ref="99",
                clause_title="Divers",
                after_text="Texte divers.",
            )
        ]
    )
    assert len(state.clauses) == 5
    assert state.clauses[4].status == "added"
    assert state.clauses[4].current_text == "Texte divers."
    assert any("99" in w and "introuvable" in w for w in state.warnings)

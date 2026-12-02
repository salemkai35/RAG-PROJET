"""Moteur d'état consolidé d'un marché et de ses avenants (PUR : aucun accès base de données).

Règles (déterministes) :

* un avenant est pris en compte si son rattachement est validé (ou en aperçu) et si sa date
  d'application (date d'effet, sinon date de signature) est antérieure ou égale à ``as_of`` ;
* les avenants sont appliqués par date d'application, puis numéro (numérique si possible), puis
  titre ;
* seules les modifications validées sont appliquées, sauf aperçu explicite ;
* calculs en ``Decimal`` ; montants arrondis au centime (ROUND_HALF_UP) ; rien n'est converti
  (ni devise, ni TTC) ; tout ce qui ne peut pas être appliqué est signalé, jamais deviné.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from contract_rag.amendments.types import (
    AmendmentRecord,
    BaseFacts,
    ChangeRecord,
    ClauseState,
    ConsolidatedState,
    TimelineEntry,
    Topic,
)

_CENT = Decimal("0.01")
_TOLERANCE = Decimal("0.01")

_PREVIEW_WARNING = "aperçu incluant des éléments non validés"
_DATE_FALLBACK_NOTE = "date d'effet non précisée : date de signature utilisée"

ClauseStatus = Literal["initial", "modified", "added", "deleted"]

# Mots-clés (repliés sans accents) rattachant un thème à l'intitulé d'un article du marché.
_TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "amount": ("montant", "prix"),
    "duration": ("delai", "duree"),
    "penalty": ("penalite",),
    "advance": ("avance",),
    "retention": ("retenue",),
    "bond": ("caution",),
    "payment": ("paiement", "reglement"),
    "warranty": ("garantie", "reception"),
    "scope": ("objet", "consistance"),
}


def _fold(text: str) -> str:
    """Replie un texte : sans accents, minuscules, espaces normalisés."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())


def _normalize_ref(ref: str) -> str:
    """Normalise un numéro d'article (« Article 5 », « art. 5 », « 5 » -> « 5 »)."""
    folded = _fold(ref)
    folded = re.sub(r"^(?:article|art\b\.?)\s*(?:n°|no\b\.?)?\s*", "", folded)
    return folded.strip().rstrip(".")


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _identity(value: Decimal) -> Decimal:
    return value


@dataclass(slots=True)
class _Clause:
    """Clause en cours de consolidation (mutable, interne)."""

    article_ref: str | None
    title: str
    status: ClauseStatus
    text: str
    modified_by: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Resolved:
    """Résultat du calcul avant/après d'une valeur numérique."""

    after: Decimal | None
    delta: Decimal | None
    notes: list[str]


def _resolve(
    before: Decimal | None,
    delta: Decimal | None,
    new: Decimal | None,
    *,
    label: str,
    money: bool,
) -> _Resolved | None:
    """Résout la nouvelle valeur d'un montant/délai à partir de l'avant, du delta et du total.

    Renvoie ``None`` si l'avenant ne porte ni delta ni nouveau total.
    """
    if new is None and delta is None:
        return None
    rnd = _quantize_money if money else _identity
    notes: list[str] = []
    if new is not None:
        after = rnd(new)
        if before is None:
            notes.append(f"{label} de départ inconnu : variation non vérifiable")
            return _Resolved(after, rnd(delta) if delta is not None else None, notes)
        if delta is not None and abs(after - (before + rnd(delta))) > _TOLERANCE:
            notes.append(
                f"incohérence : nouveau {label} {after} différent de "
                f"{before} + {rnd(delta)} ; valeur explicite retenue"
            )
        return _Resolved(after, after - before, notes)
    # Variation seule.
    assert delta is not None  # noqa: S101 - garanti par le test précédent
    if before is None:
        notes.append(f"{label} de départ inconnu : {label} consolidé inconnu")
        return _Resolved(None, rnd(delta), notes)
    return _Resolved(before + rnd(delta), rnd(delta), notes)


def _application_date(amendment: AmendmentRecord) -> tuple[date | None, bool]:
    """Date d'application et indicateur « date de signature utilisée en repli »."""
    if amendment.effective_date is not None:
        return amendment.effective_date, False
    if amendment.signed_date is not None:
        return amendment.signed_date, True
    return None, False


def _sort_key(item: tuple[AmendmentRecord, date]) -> tuple[date, int, int, str, str]:
    amendment, applied_on = item
    number = (amendment.number or "").strip()
    match = re.search(r"\d+", number)
    if match is not None:
        return (applied_on, 0, int(match.group()), number, amendment.document.title)
    return (applied_on, 1, 0, number, amendment.document.title)


def _label(amendment: AmendmentRecord, applied_on: date) -> str:
    if amendment.number:
        return f"Avenant n° {amendment.number} ({applied_on.isoformat()})"
    return f"Avenant ({applied_on.isoformat()})"


class _Consolidator:
    """État mutable interne ; ``consolidate`` en expose le résultat figé."""

    def __init__(self, base: BaseFacts, *, include_unvalidated: bool) -> None:
        self.base = base
        self.include_unvalidated = include_unvalidated
        self.amount: Decimal | None = base.amount_ht
        self.currency: str | None = base.currency
        self.duration: Decimal | None = base.duration_days
        self.duration_approx: bool = base.duration_approx
        self.timeline: list[TimelineEntry] = []
        self.warnings: list[str] = []
        self.used_unvalidated = False
        self.clauses: list[_Clause] = [
            _Clause(ref, title, "initial", text) for ref, title, text in base.articles
        ]

    # -- Valeurs numériques ------------------------------------------------------------

    def _apply_amount(
        self,
        change: ChangeRecord,
        amendment: AmendmentRecord,
        applied_on: date,
        label: str,
        extra_notes: list[str],
        validated: bool,
    ) -> None:
        if change.new_amount is None and change.amount_delta is None:
            return
        if change.amount_basis == "TTC":
            self.warnings.append(
                f"{label} : montant TTC : non converti, non appliqué au montant HT"
            )
            return
        if (
            change.currency is not None
            and self.currency is not None
            and change.currency.strip().upper() != self.currency.strip().upper()
        ):
            self.warnings.append(
                f"{label} : devise différente ({change.currency} au lieu de {self.currency}) : "
                "non appliqué au montant"
            )
            return
        resolved = _resolve(
            self.amount, change.amount_delta, change.new_amount, label="montant", money=True
        )
        if resolved is None:
            return
        self.timeline.append(
            TimelineEntry(
                effective_date=applied_on,
                amendment_id=amendment.amendment_id,
                amendment_number=amendment.number,
                document_title=amendment.document.title,
                field="amount_ht",
                before=self.amount,
                after=resolved.after,
                delta=resolved.delta,
                change_id=change.change_id,
                validated=validated,
                page_no=change.page_no,
                quote=change.quote,
                notes=[*extra_notes, *resolved.notes],
            )
        )
        self.amount = resolved.after
        if self.currency is None and change.currency:
            self.currency = change.currency

    def _apply_duration(
        self,
        change: ChangeRecord,
        amendment: AmendmentRecord,
        applied_on: date,
        extra_notes: list[str],
        validated: bool,
    ) -> None:
        resolved = _resolve(
            self.duration,
            change.duration_delta_days,
            change.new_duration_days,
            label="délai",
            money=False,
        )
        if resolved is None:
            return
        notes = [*extra_notes, *resolved.notes]
        if change.duration_approx:
            notes.append("durée approximative (mois/années convertis en jours)")
        self.timeline.append(
            TimelineEntry(
                effective_date=applied_on,
                amendment_id=amendment.amendment_id,
                amendment_number=amendment.number,
                document_title=amendment.document.title,
                field="duration_days",
                before=self.duration,
                after=resolved.after,
                delta=resolved.delta,
                change_id=change.change_id,
                validated=validated,
                page_no=change.page_no,
                quote=change.quote,
                notes=notes,
            )
        )
        if resolved.after is not None:
            if change.new_duration_days is not None:
                self.duration_approx = change.duration_approx
            else:
                self.duration_approx = self.duration_approx or change.duration_approx
            self.duration = resolved.after

    # -- Clauses -----------------------------------------------------------------------

    def _find_clause(self, change: ChangeRecord) -> _Clause | None:
        if change.target_article_ref is not None and change.target_article_ref.strip():
            wanted = _normalize_ref(change.target_article_ref)
            for clause in self.clauses:
                if clause.article_ref is not None and _normalize_ref(clause.article_ref) == wanted:
                    return clause
            return None
        keywords = _TOPIC_KEYWORDS.get(change.topic, ())
        if not keywords:
            return None
        for clause in self.clauses:
            title = _fold(clause.title)
            if any(keyword in title for keyword in keywords):
                return clause
        return None

    def _apply_clause(self, change: ChangeRecord, label: str) -> None:
        target = self._find_clause(change)
        if change.change_type == "added":
            self.clauses.append(
                _Clause(
                    change.target_article_ref,
                    change.clause_title,
                    "added",
                    change.after_text,
                    [label],
                )
            )
            return
        if change.change_type == "deleted":
            if target is None:
                self.warnings.append(
                    f"{label} : article à supprimer introuvable "
                    f"({change.target_article_ref or change.clause_title})"
                )
                return
            target.status = "deleted"
            target.modified_by.append(label)
            return
        # modified
        if not change.after_text.strip():
            return
        if target is None:
            ref = change.target_article_ref or change.clause_title
            self.warnings.append(
                f"{label} : article modifié introuvable ({ref}) : clause ajoutée en fin de liste"
            )
            self.clauses.append(
                _Clause(
                    change.target_article_ref,
                    change.clause_title,
                    "added",
                    change.after_text,
                    [label],
                )
            )
            return
        target.text = change.after_text
        if target.status != "added":
            target.status = "modified"
        target.modified_by.append(label)

    # -- Avenant -----------------------------------------------------------------------

    def apply_amendment(self, amendment: AmendmentRecord, applied_on: date, fallback: bool) -> None:
        label = _label(amendment, applied_on)
        extra_notes: list[str] = []
        if fallback:
            extra_notes.append(_DATE_FALLBACK_NOTE)
            self.warnings.append(f"{label} : {_DATE_FALLBACK_NOTE}")
        if not amendment.link_validated:
            self.used_unvalidated = True
        for change in amendment.changes:
            if not change.validated and not self.include_unvalidated:
                self.warnings.append(
                    f"{label} : modification non validée ignorée ({change.clause_title})"
                )
                continue
            validated = change.validated and amendment.link_validated
            if not change.validated:
                self.used_unvalidated = True
            topic: Topic = change.topic
            if change.change_type != "deleted":
                if topic == "amount":
                    self._apply_amount(change, amendment, applied_on, label, extra_notes, validated)
                elif topic == "duration":
                    self._apply_duration(change, amendment, applied_on, extra_notes, validated)
            self._apply_clause(change, label)


def consolidate(
    base: BaseFacts,
    amendments: list[AmendmentRecord],
    *,
    as_of: date,
    include_unvalidated: bool = False,
) -> ConsolidatedState:
    """Calcule l'état consolidé du marché à la date ``as_of``.

    Args:
        base: valeurs initiales du marché de base.
        amendments: avenants rattachés au marché (dans un ordre quelconque).
        as_of: date de référence ; les avenants postérieurs sont écartés.
        include_unvalidated: aperçu incluant rattachements et modifications non validés.

    Returns:
        L'état consolidé : valeurs courantes, chronologie, avenants appliqués/écartés (avec
        raison), clauses et avertissements.
    """
    ignored: list[tuple[uuid.UUID, str]] = []
    selected: list[tuple[AmendmentRecord, date]] = []
    fallbacks: dict[uuid.UUID, bool] = {}

    for amendment in amendments:
        if not amendment.link_validated and not include_unvalidated:
            ignored.append((amendment.amendment_id, "rattachement non validé"))
            continue
        applied_on, fallback = _application_date(amendment)
        if applied_on is None:
            ignored.append((amendment.amendment_id, "sans date d'effet ni de signature"))
            continue
        if applied_on > as_of:
            ignored.append(
                (
                    amendment.amendment_id,
                    f"postérieur à la date de référence ({applied_on.isoformat()} > "
                    f"{as_of.isoformat()})",
                )
            )
            continue
        selected.append((amendment, applied_on))
        fallbacks[amendment.amendment_id] = fallback

    selected.sort(key=_sort_key)

    engine = _Consolidator(base, include_unvalidated=include_unvalidated)
    applied: list[uuid.UUID] = []
    for amendment, applied_on in selected:
        applied.append(amendment.amendment_id)
        engine.apply_amendment(amendment, applied_on, fallbacks[amendment.amendment_id])

    warnings = list(engine.warnings)
    if include_unvalidated and engine.used_unvalidated:
        warnings.append(_PREVIEW_WARNING)

    clauses = [
        ClauseState(c.article_ref, c.title, c.status, c.text, list(c.modified_by))
        for c in engine.clauses
    ]
    return ConsolidatedState(
        base=base.document,
        as_of=as_of,
        include_unvalidated=include_unvalidated,
        amount_ht=engine.amount,
        currency=engine.currency,
        duration_days=engine.duration,
        duration_approx=engine.duration_approx,
        timeline=engine.timeline,
        applied=applied,
        ignored=ignored,
        clauses=clauses,
        warnings=warnings,
    )

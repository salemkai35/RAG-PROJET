"""Exports Excel (.xlsx) des comparaisons de champs et de bordereaux.

Principes :

* les classeurs sont construits en mémoire (``io.BytesIO``), sans macros ;
* aucune formule Excel : tous les chiffres (totaux, écarts) sont ceux calculés par
  l'application en ``Decimal`` ; la conversion en ``float`` n'a lieu qu'à l'écriture ;
* toute chaîne issue des documents est écrite en texte (``write_string``) et, si elle
  commence par ``=``, ``+``, ``-`` ou ``@``, marquée « préfixe de citation » pour empêcher
  toute interprétation comme formule (injection CSV/Excel) ;
* les mises en forme conditionnelles utilisent des formules de *style* uniquement
  (elles ne sont pas des cellules de formule).
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import xlsxwriter

from contract_rag.comparison.types import (
    BordereauComparison,
    Deviation,
    DocumentRef,
    ExchangeRate,
    FactValue,
    FieldCell,
    FieldComparison,
    LineComparison,
    MatchKind,
    PriceLine,
)

AUTHOR = "Contract RAG"

DISCLAIMER = (
    "Calculs effectués par l'application (arithmétique décimale exacte). "
    "Les valeurs marquées « à vérifier » sont incertaines ; se reporter aux sources. "
    "Document généré à partir de données extraites automatiquement."
)

MATCH_LABELS: dict[MatchKind, str] = {
    "code": "même code",
    "designation": "désignation",
    "uncertain": "à vérifier",
    "only_a": "seulement A",
    "only_b": "seulement B",
}

FMT_AMOUNT = "#,##0.00"
FMT_PCT = '0.00 "%"'
FMT_DAYS = "0"
FMT_GENERAL = "General"

_FORMULA_PREFIXES = ("=", "+", "-", "@")
_MIN_WIDTH = 8
_MAX_WIDTH = 60
_WRAP_WIDTH = 45

_GREY = "#E7E6E6"
_RED = "#F8CBAD"
_ORANGE = "#FFE0B2"
_YELLOW = "#FFF9C4"

_PCT_UNITS = {"%", "pct", "percent", "pourcentage"}
_DAY_UNITS = {"j", "jour", "jours", "day", "days"}


@dataclass
class ReportMeta:
    """Métadonnées d'un rapport (feuille « Informations »)."""

    title: str
    generated_by: str
    generated_at: datetime
    parameters: dict[str, str]


# ---------------------------------------------------------------------------
# Outils d'écriture
# ---------------------------------------------------------------------------


def _num(value: Decimal | float | int | None) -> float | None:
    """Convertit en ``float`` pour l'écriture ; ``None`` et valeurs non finies → ``None``."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    return float(value)


def _is_dangerous(text: str) -> bool:
    return text.startswith(_FORMULA_PREFIXES)


class _Sheet:
    """Enveloppe d'une feuille : écriture sûre, formats mis en cache, largeurs bornées."""

    def __init__(self, workbook: Any, name: str, formats: dict[str, Any]) -> None:
        if len(name) > 31:
            raise ValueError("nom de feuille trop long (31 caractères maximum)")
        self.ws = workbook.add_worksheet(name)
        self._wb = workbook
        self._formats = formats
        self._widths: dict[int, int] = {}

    def fmt(self, **props: Any) -> Any:
        key = repr(sorted(props.items()))
        if key not in self._formats:
            self._formats[key] = self._wb.add_format(props)
        return self._formats[key]

    def put(
        self,
        row: int,
        col: int,
        value: str | Decimal | float | int | None,
        *,
        num_format: str | None = None,
        wrap: bool = False,
        bold: bool = False,
        bg: str | None = None,
    ) -> None:
        """Écrit une valeur : texte → chaîne, nombre → nombre, ``None`` → cellule vide."""
        props: dict[str, Any] = {"valign": "top"}
        if num_format:
            props["num_format"] = num_format
        if wrap:
            props["text_wrap"] = True
        if bold:
            props["bold"] = True
        if bg:
            props["bg_color"] = bg
        if isinstance(value, str):
            if _is_dangerous(value):
                props["quote_prefix"] = True
            self.ws.write_string(row, col, value, self.fmt(**props))
            length = max((len(p) for p in value.split("\n")), default=0)
            self._grow(col, min(length, _WRAP_WIDTH) if wrap else length)
            return
        number = _num(value)
        if number is None:
            self.ws.write_blank(row, col, None, self.fmt(**props))
            return
        self.ws.write_number(row, col, number, self.fmt(**props))
        self._grow(col, len(f"{number:,.2f}") + 1)

    def header(self, row: int, headers: Sequence[str]) -> None:
        """Ligne d'en-tête : gras, fond gris clair, retour à la ligne."""
        for col, text in enumerate(headers):
            self.ws.write_string(
                row,
                col,
                text,
                self.fmt(bold=True, bg_color=_GREY, text_wrap=True, valign="top", border=1),
            )
            self._grow(col, min(len(text), 28))

    def _grow(self, col: int, width: int) -> None:
        if width > self._widths.get(col, 0):
            self._widths[col] = width

    def apply_widths(self) -> None:
        for col, width in self._widths.items():
            self.ws.set_column(col, col, max(_MIN_WIDTH, min(width + 2, _MAX_WIDTH)))


def _new_workbook(meta: ReportMeta, title: str) -> tuple[io.BytesIO, Any]:
    buffer = io.BytesIO()
    workbook = xlsxwriter.Workbook(buffer, {"in_memory": True, "remove_timezone": True})
    workbook.set_properties(
        {
            "title": meta.title or title,
            "author": AUTHOR,
            "subject": title,
            "comments": DISCLAIMER,
        }
    )
    return buffer, workbook


def _doc_label(doc: DocumentRef) -> str:
    return doc.original_filename or doc.title


def _write_info_sheet(
    workbook: Any,
    formats: dict[str, Any],
    meta: ReportMeta,
    documents: Sequence[tuple[str, DocumentRef]],
    rates: Sequence[ExchangeRate],
    warnings: Sequence[str],
) -> None:
    """Feuille « Informations » commune aux deux exports."""
    sh = _Sheet(workbook, "Informations", formats)
    row = 0
    sh.put(row, 0, meta.title, bold=True)
    row += 2
    sh.put(row, 0, "Généré par", bold=True)
    sh.put(row, 1, meta.generated_by)
    row += 1
    sh.put(row, 0, "Date de génération", bold=True)
    sh.put(row, 1, meta.generated_at.strftime("%Y-%m-%d %H:%M:%S"))
    row += 2

    sh.put(row, 0, "Paramètres", bold=True)
    row += 1
    for key, value in meta.parameters.items():
        sh.put(row, 0, key)
        sh.put(row, 1, value, wrap=True)
        row += 1
    row += 1

    sh.put(row, 0, "Documents comparés", bold=True)
    row += 1
    sh.header(row, ["Rôle", "Fichier", "Titre"])
    row += 1
    for role, doc in documents:
        sh.put(row, 0, role)
        sh.put(row, 1, doc.original_filename)
        sh.put(row, 2, doc.title)
        row += 1
    row += 1

    sh.put(row, 0, "Taux de change utilisés", bold=True)
    row += 1
    if rates:
        sh.header(row, ["De", "Vers", "Taux", "Date", "Source"])
        row += 1
        for rate in rates:
            sh.put(row, 0, rate.from_currency)
            sh.put(row, 1, rate.to_currency)
            sh.put(row, 2, rate.rate, num_format="0.0000####")
            sh.put(row, 3, rate.as_of.isoformat())
            sh.put(row, 4, rate.source, wrap=True)
            row += 1
    else:
        sh.put(row, 0, "Aucun taux utilisé.")
        row += 1
    row += 1

    sh.put(row, 0, "Avertissements", bold=True)
    row += 1
    if warnings:
        for warning in warnings:
            sh.put(row, 0, warning, wrap=True)
            row += 1
    else:
        sh.put(row, 0, "Aucun avertissement.")
        row += 1
    row += 1
    sh.put(row, 0, DISCLAIMER, wrap=True)
    sh.apply_widths()
    sh.ws.set_column(0, 0, 32)
    sh.ws.set_column(1, 1, 45)
    sh.ws.set_column(2, 4, 28)


def _pct_cf(sh: _Sheet, first_row: int, last_row: int, col: int) -> None:
    """Mise en forme conditionnelle des écarts relatifs : ≥ 10 % rouge, 5–10 % orange."""
    from xlsxwriter.utility import xl_rowcol_to_cell

    if last_row < first_row:
        return
    cell = xl_rowcol_to_cell(first_row, col)
    red = sh.fmt(bg_color=_RED)
    orange = sh.fmt(bg_color=_ORANGE)
    sh.ws.conditional_format(
        first_row,
        col,
        last_row,
        col,
        {
            "type": "formula",
            "criteria": f"=AND(ISNUMBER({cell}),ABS({cell})>=10)",
            "format": red,
            "stop_if_true": True,
        },
    )
    sh.ws.conditional_format(
        first_row,
        col,
        last_row,
        col,
        {
            "type": "formula",
            "criteria": f"=AND(ISNUMBER({cell}),ABS({cell})>=5)",
            "format": orange,
            "stop_if_true": True,
        },
    )


def _row_cf(
    sh: _Sheet, first_row: int, last_row: int, first_col: int, last_col: int, criteria: str
) -> None:
    """Surligne en jaune clair un bloc de cellules selon une condition."""
    if last_row < first_row:
        return
    sh.ws.conditional_format(
        first_row,
        first_col,
        last_row,
        last_col,
        {"type": "formula", "criteria": criteria, "format": sh.fmt(bg_color=_YELLOW)},
    )


# ---------------------------------------------------------------------------
# Comparaison de champs
# ---------------------------------------------------------------------------


def _norm_format(unit: str | None) -> str:
    """Format numérique de la valeur normalisée selon son unité."""
    if unit is None:
        return FMT_AMOUNT
    low = unit.strip().lower()
    if low in _PCT_UNITS:
        return FMT_PCT
    if low in _DAY_UNITS:
        return FMT_DAYS
    return FMT_AMOUNT


def _row_unit(cells: Sequence[FieldCell]) -> str | None:
    for cell in cells:
        if cell.normalized_unit:
            return cell.normalized_unit
    for cell in cells:
        if cell.value is not None and cell.value.unit:
            return cell.value.unit
    return None


def _col_letter(col: int) -> str:
    from xlsxwriter.utility import xl_col_to_name

    return str(xl_col_to_name(col))


def fields_comparison_xlsx(cmp: FieldComparison, meta: ReportMeta) -> bytes:
    """Génère le classeur de comparaison de champs (feuilles Informations, Comparaison, Sources)."""
    buffer, workbook = _new_workbook(meta, "Comparaison de champs")
    formats: dict[str, Any] = {}
    docs = cmp.documents
    roles = [
        ("Référence" if d.document_id == cmp.reference_id else f"Document {i + 1}", d)
        for i, d in enumerate(docs)
    ]
    _write_info_sheet(workbook, formats, meta, roles, cmp.rates_used, cmp.warnings)

    sh = _Sheet(workbook, "Comparaison", formats)
    headers = ["Champ", "Unité"]
    for role, doc in roles:
        name = f"{_doc_label(doc)} ({role})"
        headers += [
            f"{name} - Valeur",
            f"{name} - Valeur normalisée",
            f"{name} - Écart absolu",
            f"{name} - Écart relatif (%)",
            f"{name} - À vérifier",
        ]
    sh.header(0, headers)

    for r, frow in enumerate(cmp.rows, start=1):
        sh.put(r, 0, frow.label, wrap=True)
        unit = _row_unit(frow.cells)
        sh.put(r, 1, unit)
        by_doc = {c.document_id: c for c in frow.cells}
        nfmt = _norm_format(unit)
        for i, doc in enumerate(docs):
            base = 2 + i * 5
            cell = by_doc.get(doc.document_id)
            if cell is None:
                for k in range(5):
                    sh.put(r, base + k, None)
                continue
            dev = cell.deviation
            sh.put(r, base, cell.value.value_text if cell.value else None, wrap=True)
            sh.put(r, base + 1, cell.normalized, num_format=nfmt)
            sh.put(r, base + 2, dev.absolute if dev else None, num_format=nfmt)
            sh.put(r, base + 3, dev.relative_pct if dev else None, num_format=FMT_PCT)
            sh.put(r, base + 4, "à vérifier" if cell.uncertain else "")

    last = len(cmp.rows)
    for i in range(len(docs)):
        base = 2 + i * 5
        _pct_cf(sh, 1, last, base + 3)
        flag = _col_letter(base + 4)
        _row_cf(sh, 1, last, base, base + 4, f'=${flag}2="à vérifier"')
    sh.ws.freeze_panes(1, 1)
    if headers:
        sh.ws.autofilter(0, 0, max(last, 1), len(headers) - 1)
    sh.apply_widths()
    sh.ws.set_row(0, 45)

    src = _Sheet(workbook, "Sources", formats)
    src.header(
        0,
        [
            "Champ",
            "Document",
            "Page",
            "Article",
            "Provenance",
            "Confiance",
            "Statut de validation",
            "Citation",
        ],
    )
    labels = {d.document_id: _doc_label(d) for d in docs}
    r = 1
    for frow in cmp.rows:
        for cell in frow.cells:
            fact: FactValue | None = cell.value
            if fact is None:
                continue
            src.put(r, 0, frow.label, wrap=True)
            src.put(r, 1, labels.get(cell.document_id, str(cell.document_id)))
            src.put(r, 2, fact.page_no, num_format="0")
            src.put(r, 3, fact.article_ref)
            src.put(r, 4, fact.provenance)
            src.put(r, 5, fact.confidence, num_format="0.00")
            src.put(r, 6, fact.status)
            src.put(r, 7, fact.quote, wrap=True)
            r += 1
    src.ws.freeze_panes(1, 0)
    src.ws.autofilter(0, 0, max(r - 1, 1), 7)
    src.apply_widths()

    workbook.close()
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Comparaison de bordereaux
# ---------------------------------------------------------------------------


def _line_cols(line: PriceLine | None, unit: str | None) -> list[str | Decimal | None]:
    if line is None:
        return [None, None, unit, None, None, None]
    return [
        line.item_code,
        line.designation,
        unit if unit is not None else line.unit,
        line.quantity,
        line.unit_price,
        line.amount,
    ]


def _dev_cols(dev: Deviation | None) -> list[Decimal | None]:
    if dev is None:
        return [None, None]
    return [dev.absolute, dev.relative_pct]


def bordereau_comparison_xlsx(cmp: BordereauComparison, meta: ReportMeta) -> bytes:
    """Génère le classeur de comparaison de bordereaux (Informations, Bordereau, Synthèse)."""
    buffer, workbook = _new_workbook(meta, "Comparaison de bordereaux")
    formats: dict[str, Any] = {}
    _write_info_sheet(
        workbook,
        formats,
        meta,
        [("Document A", cmp.document_a), ("Document B", cmp.document_b)],
        cmp.rates_used,
        cmp.warnings,
    )

    sh = _Sheet(workbook, "Bordereau", formats)
    headers = [
        "Appariement",
        "Similarité",
        "A - Code",
        "A - Désignation",
        "A - Unité",
        "A - Quantité",
        "A - PU",
        "A - Montant",
        "B - Code",
        "B - Désignation",
        "B - Unité",
        "B - Quantité",
        "B - PU",
        "B - Montant",
        "Écart quantité",
        "Écart quantité (%)",
        "Écart PU",
        "Écart PU (%)",
        "Écart montant",
        "Écart montant (%)",
        "Notes",
    ]
    sh.header(0, headers)
    # (index de colonne, format) pour A et B : code, désignation, unité, qté, PU, montant
    line_formats = [None, None, None, FMT_AMOUNT, FMT_AMOUNT, FMT_AMOUNT]
    pct_cols = (15, 17, 19)

    for r, lc in enumerate(cmp.lines, start=1):
        _write_line(sh, r, lc, line_formats)
    last = len(cmp.lines)
    for col in pct_cols:
        _pct_cf(sh, 1, last, col)
    _row_cf(sh, 1, last, 0, len(headers) - 1, '=$A2="à vérifier"')
    sh.ws.freeze_panes(1, 0)
    sh.ws.autofilter(0, 0, max(last, 1), len(headers) - 1)

    tot = last + 1
    sh.put(tot, 0, "Totaux", bold=True, bg=_GREY)
    for col in range(1, len(headers)):
        sh.put(tot, col, None, bg=_GREY)
    sh.put(tot, 7, cmp.total_a, num_format=FMT_AMOUNT, bold=True, bg=_GREY)
    sh.put(tot, 13, cmp.total_b, num_format=FMT_AMOUNT, bold=True, bg=_GREY)
    sh.put(tot, 18, cmp.total_deviation.absolute, num_format=FMT_AMOUNT, bold=True, bg=_GREY)
    sh.put(tot, 19, cmp.total_deviation.relative_pct, num_format=FMT_PCT, bold=True, bg=_GREY)
    sh.apply_widths()
    sh.ws.set_column(3, 3, _WRAP_WIDTH)
    sh.ws.set_column(9, 9, _WRAP_WIDTH)
    sh.ws.set_column(20, 20, _WRAP_WIDTH)
    sh.ws.set_row(0, 32)

    syn = _Sheet(workbook, "Synthèse", formats)
    dev = cmp.total_deviation
    rows: list[tuple[str, str | Decimal | int | None, str | None]] = [
        ("Devise de comparaison", cmp.currency, None),
        (f"Total A ({_doc_label(cmp.document_a)})", cmp.total_a, FMT_AMOUNT),
        (f"Total B ({_doc_label(cmp.document_b)})", cmp.total_b, FMT_AMOUNT),
        ("Écart total (B - A)", dev.absolute, FMT_AMOUNT),
        ("Écart total relatif (%)", dev.relative_pct, FMT_PCT),
        ("Écart comparable", "oui" if dev.comparable else "non", None),
        ("Raison si non comparable", dev.reason, None),
        ("Lignes appariées", cmp.matched, "0"),
        ("Lignes à vérifier", cmp.uncertain, "0"),
        ("Lignes seulement dans A", cmp.only_a, "0"),
        ("Lignes seulement dans B", cmp.only_b, "0"),
        ("Nombre total de lignes", len(cmp.lines), "0"),
    ]
    syn.header(0, ["Indicateur", "Valeur"])
    for i, (label, value, nfmt) in enumerate(rows, start=1):
        syn.put(i, 0, label, bold=True)
        syn.put(i, 1, value, num_format=nfmt)
    syn.apply_widths()
    syn.ws.freeze_panes(1, 0)

    workbook.close()
    return buffer.getvalue()


def _write_line(sh: _Sheet, r: int, lc: LineComparison, line_formats: Sequence[str | None]) -> None:
    sh.put(r, 0, MATCH_LABELS.get(lc.kind, lc.kind))
    sh.put(r, 1, lc.similarity, num_format="0.00")
    for offset, line, unit in ((2, lc.a, lc.unit_a), (8, lc.b, lc.unit_b)):
        for k, value in enumerate(_line_cols(line, unit)):
            sh.put(r, offset + k, value, num_format=line_formats[k], wrap=(k == 1))
    for offset, dev in ((14, lc.quantity), (16, lc.unit_price), (18, lc.amount)):
        absolute, relative = _dev_cols(dev)
        sh.put(r, offset, absolute, num_format=FMT_AMOUNT)
        sh.put(r, offset + 1, relative, num_format=FMT_PCT)
    sh.put(r, 20, "\n".join(lc.notes) if lc.notes else None, wrap=True)

"""Extraction d'un classeur XLSX : une feuille = un titre + un tableau par zone de données."""

from __future__ import annotations

import io
import logging
import math
from collections.abc import Iterator
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from openpyxl import load_workbook

from contract_rag.parsing.tables import rows_to_markdown
from contract_rag.parsing.types import Block, ParsedDocument, ParsingError

logger = logging.getLogger(__name__)

MAX_SHEETS = 50
"""Nombre maximal de feuilles (au-delà : `ParsingError`)."""

MAX_NON_EMPTY_CELLS = 200_000
"""Nombre maximal de cellules non vides, tous onglets visibles confondus."""

MIN_GAP_ROWS = 2
"""Nombre de lignes vides consécutives séparant deux zones de données."""


def _format_number(value: float) -> str:
    """Nombre au format français : `12 345,50` ; entiers sans décimales."""
    if not math.isfinite(value):
        return ""
    if value == int(value):
        text = f"{int(value):,}"
    else:
        rounded = round(value, 2)
        if math.isclose(rounded, value, rel_tol=0.0, abs_tol=1e-9):
            text = f"{rounded:,.2f}"
        else:
            text = f"{value:,.6f}".rstrip("0")
    return text.replace(",", " ").replace(".", ",")


def _format_cell(value: object) -> str:
    """Convertit une valeur de cellule en texte français."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, int):
        return f"{value:,}".replace(",", " ")
    if isinstance(value, float):
        return _format_number(value)
    if isinstance(value, Decimal):
        return _format_number(float(value))
    if isinstance(value, datetime):
        if value.time() == time(0, 0):
            return value.strftime("%d/%m/%Y")
        return value.strftime("%d/%m/%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    return str(value).strip()


def _iter_zones(rows: list[list[str]]) -> Iterator[list[list[str]]]:
    """Découpe les lignes en zones contiguës (séparées par au moins `MIN_GAP_ROWS` vides)."""
    zone: list[list[str]] = []
    gap = 0
    for row in rows:
        if any(row):
            zone.append(row)
            gap = 0
            continue
        gap += 1
        if gap == MIN_GAP_ROWS and zone:
            yield zone
            zone = []
    if zone:
        yield zone


def _drop_empty_columns(zone: list[list[str]]) -> list[list[str]]:
    width = max(len(r) for r in zone)
    padded = [r + [""] * (width - len(r)) for r in zone]
    keep = [c for c in range(width) if any(r[c] for r in padded)]
    return [[r[c] for c in keep] for r in padded]


def _sheet_rows(sheet: Any, formula_sheet: Any, counters: dict[str, int]) -> list[list[str]]:
    """Lignes de texte d'une feuille ; compte les cellules non vides et formules sans cache."""
    rows: list[list[str]] = []
    formulas = formula_sheet.iter_rows(values_only=True)
    for values in sheet.iter_rows(values_only=True):
        formula_values = next(formulas, ())
        row: list[str] = []
        for index, value in enumerate(values):
            if value is None:
                formula = formula_values[index] if index < len(formula_values) else None
                if isinstance(formula, str) and formula.startswith("="):
                    counters["uncached"] += 1
                row.append("")
                continue
            text = _format_cell(value)
            if text:
                counters["cells"] += 1
                if counters["cells"] > MAX_NON_EMPTY_CELLS:
                    raise ParsingError(
                        f"Classeur trop volumineux (> {MAX_NON_EMPTY_CELLS} cellules)"
                    )
            row.append(text)
        rows.append(row)
    return rows


def parse_xlsx(data: bytes) -> ParsedDocument:
    """Analyse un classeur XLSX : titre de feuille (niveau 1) puis un tableau par zone.

    Les valeurs sont celles calculées en cache (`data_only=True`) : une formule jamais
    recalculée (fichier produit par une bibliothèque sans moteur de calcul) donne une cellule
    vide et le nombre de telles cellules est journalisé. Les feuilles masquées sont ignorées ;
    en lecture seule, les cellules fusionnées n'ont de valeur qu'en haut à gauche.

    Raises:
        ParsingError: classeur corrompu, protégé, de plus de 50 feuilles ou de plus de
            200 000 cellules non vides.
    """
    blocks: list[Block] = []
    counters = {"cells": 0, "uncached": 0}
    try:
        values_book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        formulas_book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception as exc:
        raise ParsingError(f"XLSX illisible, corrompu ou protégé : {exc}") from exc
    try:
        if len(values_book.sheetnames) > MAX_SHEETS:
            raise ParsingError(f"Trop de feuilles ({len(values_book.sheetnames)} > {MAX_SHEETS})")
        for name in values_book.sheetnames:
            sheet = values_book[name]
            if getattr(sheet, "sheet_state", "visible") != "visible" or not hasattr(
                sheet, "iter_rows"
            ):
                continue
            blocks.append(Block("heading", name, None, 1))
            rows = _sheet_rows(sheet, formulas_book[name], counters)
            for zone in _iter_zones(rows):
                markdown = rows_to_markdown(_drop_empty_columns(zone))
                if markdown:
                    blocks.append(Block("table", markdown, None))
    except ParsingError:
        raise
    except Exception as exc:
        raise ParsingError(f"XLSX illisible ou corrompu : {exc}") from exc
    finally:
        values_book.close()
        formulas_book.close()
    if counters["uncached"]:
        logger.warning(
            "%d cellule(s) formule sans valeur en cache : laissées vides", counters["uncached"]
        )
    return ParsedDocument("xlsx", blocks, page_count=None, pages=[])

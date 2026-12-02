"""Classement d'un document (contrat, avenant, annexe, bordereau, cahier des charges, PV, autre).

Analyse pure (aucune base de données, aucun LLM) à partir du titre, du nom de fichier et du début
du texte.

Ordre de priorité (le premier critère satisfait l'emporte) :

1. **Phase « titre / nom de fichier »** (confiance 0,95) :
   annexe (titre qui *commence* par « Annexe ») > procès-verbal (qui commence le titre)
   > avenant > procès-verbal (ailleurs) > bordereau (avec tableau de prix) > cahier des charges
   > contrat (« Marché », « Contrat », « Convention » + articles numérotés).
2. **Phase « texte »** (confiance 0,8), même ordre, sur le début du document seulement.
3. Indices faibles (0,5) : titre de contrat sans article, bordereau sans tableau de prix.
4. Sinon « autre ».

Un avenant cite toujours « le marché n° … » : l'avenant est donc testé *avant* le contrat, et le
mot « marché » ne suffit jamais à classer un document comme contrat s'il porte déjà un indice
d'avenant, de procès-verbal ou d'annexe.
"""

from __future__ import annotations

import re

from contract_rag.amendments.types import Classification, ClassifiedKind
from contract_rag.extraction.schema import ChunkInput
from contract_rag.search.text import fold

HEAD_CHARS = 1500  # début du document examiné pour la phase « texte »
_HEADER_CHARS = 400  # en-tête : indices de bordereau / cahier des charges / PV
_AVENANT_HEAD_CHARS = 600  # « Avenant n° k au marché » doit figurer en tête de document
CONF_TITLE = 0.95
CONF_TEXT = 0.8
CONF_WEAK = 0.5
_TABLE_RATIO = 0.6  # part de lignes « tableau de prix » pour un document de type bordereau

_SPACES = re.compile(r"\s+")
_ANNEXE_START = re.compile(r"^\W*annexes?\b")
_PV_START = re.compile(r"^\W*(?:proces[\s-]*verbal|pv)\b")
_PV_ANY = re.compile(r"\bproces[\s-]*verbal\b|\bpv\b")
_AVENANT_ANY = re.compile(r"\bavenants?\b")
_BORDEREAU = re.compile(
    r"\b(?:bordereaux?|bpu|dqe|devis\s+quantitatif|detail\s+quantitatif|estimatif"
    r"|decomposition\s+du\s+prix)\b"
)
_CAHIER = re.compile(
    r"\bcahiers?\s+(?:des\s+)?(?:prescriptions|charges|clauses)\b|\b(?:cps|ccap|cctp|ccag)\b"
)
_CONTRAT_START = re.compile(r"^\W*(?:marche|contrat|convention)\b")
_CONTRAT_ANY = re.compile(r"\b(?:marche|contrat|convention)\b")
_AVENANT_TEXT = re.compile(
    r"\ble\s+present\s+avenant\b"
    r"|\bavenant\s+(?:n\s*[°º]|no\b|numero|num\b)\s*\.?\s*[\w-]+\s+(?:au|du|a)\s+"
    r"(?:marche|contrat|convention)\b"
)
_CONTRAT_TEXT = re.compile(
    r"\b(?:marche|contrat|convention)\s+(?:public\s+)?(?:n\s*[°º]|no\b|numero)"
    r"|\bentre\s+les\s+soussignes\b"
)
_ARTICLE_LINE = re.compile(r"(?im)^\s*(?:article|art\.)\s+(?:\d+|premier)\b")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def _norm(text: str) -> str:
    """Minuscules sans accents, apostrophes droites, espaces réduits."""
    return _SPACES.sub(" ", fold(text).lower().replace("’", "'")).strip()


def _filename_text(filename: str) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    return _norm(re.sub(r"[_\-.]+", " ", stem))


def _has_articles(chunks: list[ChunkInput], text: str) -> bool:
    return any(c.article_ref for c in chunks) or _ARTICLE_LINE.search(text) is not None


def _table_ratio(text: str) -> float:
    """Part des lignes non vides qui ressemblent à une ligne de tableau (``|`` ou ≥ 3 nombres)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return 0.0
    table = sum(1 for ln in lines if "|" in ln or len(_NUMBER.findall(ln)) >= 3)
    return table / len(lines)


def _result(kind: ClassifiedKind, confidence: float, *reasons: str) -> Classification:
    return Classification(kind=kind, confidence=confidence, reasons=list(reasons))


def classify_document(
    title: str, filename: str, chunks: list[ChunkInput], *, has_price_table: bool
) -> Classification:
    """Classe un document d'après son titre, son nom de fichier et le début de son texte.

    Args:
        title: titre du document (peut être vide).
        filename: nom du fichier d'origine.
        chunks: passages du document, dans l'ordre.
        has_price_table: ``True`` si un tableau de prix (bordereau) a été détecté.

    Returns:
        La classification ; ``reasons`` explique en français les indices retenus.
    """
    sources = [("le titre", _norm(title)), ("le nom de fichier", _filename_text(filename))]
    full = "\n".join(c.content for c in chunks)
    head = _norm(full[: HEAD_CHARS * 2])[:HEAD_CHARS]
    top = head[:_HEADER_CHARS]
    has_articles = _has_articles(chunks, full)
    weak: Classification | None = None

    # --- Phase 1 : titre / nom de fichier ---------------------------------------------------
    for label, text in sources:
        if _ANNEXE_START.search(text):
            return _result("annexe", CONF_TITLE, f"{label} commence par « Annexe »")
    for label, text in sources:
        if _PV_START.search(text):
            return _result("proces_verbal", CONF_TITLE, f"{label} commence par « procès-verbal »")
    for label, text in sources:
        if _AVENANT_ANY.search(text):
            return _result("avenant", CONF_TITLE, f"{label} contient « avenant »")
    for label, text in sources:
        if _PV_ANY.search(text):
            return _result("proces_verbal", CONF_TITLE, f"{label} mentionne un procès-verbal")
    for label, text in sources:
        if _BORDEREAU.search(text):
            if has_price_table:
                return _result(
                    "bordereau",
                    CONF_TITLE,
                    f"{label} évoque un bordereau / devis quantitatif",
                    "un tableau de prix a été détecté",
                )
            weak = _result(
                "bordereau",
                CONF_WEAK,
                f"{label} évoque un bordereau mais aucun tableau de prix n'a été détecté",
            )
    for label, text in sources:
        if _CAHIER.search(text):
            return _result("cahier_charges", CONF_TITLE, f"{label} évoque un cahier des charges")
    for label, text in sources:
        if _CONTRAT_START.search(text) or _CONTRAT_ANY.search(text):
            starts = _CONTRAT_START.search(text) is not None
            if has_articles:
                return _result(
                    "contrat",
                    CONF_TITLE if starts else CONF_TEXT,
                    f"{label} évoque un marché / contrat / convention",
                    "le texte contient des articles numérotés",
                )
            weak = weak or _result(
                "contrat",
                CONF_WEAK,
                f"{label} évoque un marché / contrat mais aucun article numéroté n'a été trouvé",
            )

    # --- Phase 2 : début du texte ------------------------------------------------------------
    if _ANNEXE_START.search(top):
        return _result("annexe", CONF_TEXT, "le texte commence par « Annexe »")
    if re.search(r"^\W*(?:proces[\s-]*verbal)\b", top) or re.search(r"\bproces[\s-]*verbal\b", top):
        return _result("proces_verbal", CONF_TEXT, "l'en-tête du texte mentionne un procès-verbal")
    avenant_head = head[:_AVENANT_HEAD_CHARS]
    if (
        _AVENANT_TEXT.search(head)
        or re.search(r"^\W*avenant\b", head)
        or re.search(r"\bavenant\s+(?:n\s*[°º]|no\b|numero)\s*\.?\s*\d+", avenant_head)
    ):
        return _result(
            "avenant",
            CONF_TEXT,
            "le début du texte contient « avenant n° … » / « le présent avenant »",
        )
    if _BORDEREAU.search(top) and has_price_table:
        return _result(
            "bordereau",
            CONF_TEXT,
            "l'en-tête du texte évoque un bordereau / devis quantitatif",
            "un tableau de prix a été détecté",
        )
    if has_price_table and not has_articles and _table_ratio(full) >= _TABLE_RATIO:
        return _result(
            "bordereau",
            CONF_TEXT - 0.05,
            "le contenu est presque uniquement composé de tableaux de prix",
        )
    if _CAHIER.search(top):
        return _result("cahier_charges", CONF_TEXT, "l'en-tête évoque un cahier des charges")
    if has_articles and (_CONTRAT_TEXT.search(head) or _CONTRAT_START.search(head)):
        return _result(
            "contrat",
            CONF_TEXT,
            "le début du texte évoque un marché / contrat et le texte contient des articles",
        )

    if weak is not None:
        return weak
    return _result("autre", 0.3, "aucun indice de type de document reconnu")

"""Extracteurs PAR RÈGLES (déterministes, sans LLM) des champs contractuels.

Chaque règle travaille phrase par phrase : un mot-clé du champ et sa valeur doivent se trouver
dans la même phrase (jamais au-delà). La confiance vaut 0,9 lorsque, en plus, le passage
appartient à l'article dont le titre correspond au champ (ex. « Retenue de garantie »), 0,75
sinon. Les valeurs écrites en chiffres sont ``explicit`` ; celles interprétées (nombre en
lettres seul, « 1 pour mille »…) sont ``deduced``.

Les patrons sont génériques (formulations courantes des marchés de travaux en français) et ne
dépendent d'aucun gabarit particulier. Les montants réutilisent
:func:`contract_rag.parsing.bordereau.parse_french_number` et
:func:`contract_rag.parsing.bordereau.detect_currency`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from contract_rag.extraction.schema import Candidate, ChunkInput, FieldName, Provenance
from contract_rag.parsing.bordereau import detect_currency, parse_french_number

__all__ = ["EXTRACTOR_NAME", "extract_rules"]

EXTRACTOR_NAME = "rules-v1"
_MAX_QUOTE = 300
_CONF_STRONG = 0.9
_CONF_WEAK = 0.75
_I = re.IGNORECASE

# --------------------------------------------------------------------------- #
# Outils texte
# --------------------------------------------------------------------------- #


def _fold(text: str) -> str:
    """Minuscules sans accents (apostrophes typographiques normalisées)."""
    decomposed = unicodedata.normalize("NFD", text.replace("’", "'"))
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn").lower()


_ABBREVIATIONS = frozenset(
    {"m", "mme", "mlle", "mr", "dr", "art", "arts", "n", "no", "cf", "env", "tel", "st", "ste", "p"}
)
_BOUNDARY = re.compile(r"[.;!?](?=\s)|\n[ \t]*\n|(?<=\|)[ \t]*\n")


def _is_boundary(text: str, match: re.Match[str]) -> bool:
    """Vrai si le signe de ponctuation ``match`` termine réellement une phrase."""
    mark = match.group()
    if mark[0] not in ".!?":
        return True
    before = text[max(0, match.start() - 12) : match.start()]
    word = re.search(r"(\w+)$", before)
    if mark[0] == ".":
        if word and word.group(1).lower() in _ABBREVIATIONS:
            return False
        if word and len(word.group(1)) == 1 and word.group(1).isalpha() and word.group(1).isupper():
            return False  # initiale ou sigle (« S.A.R.L. », « M. »)
    following = text[match.end() :].lstrip()
    return not following[:1].islower()


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """Découpe en phrases (début, fin) ; les sauts de ligne simples sont de simples espaces."""
    cuts: list[tuple[int, int]] = []  # (fin de la phrase, début de la suivante)
    for match in _BOUNDARY.finditer(text):
        if not _is_boundary(text, match):
            continue
        end = match.end() if match.group()[0] in ".;!?" else match.start()
        cuts.append((end, match.end()))
    cuts.append((len(text), len(text)))
    spans: list[tuple[int, int]] = []
    start = 0
    for end, nxt in cuts:
        a, b = start, end
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if b > a:
            spans.append((a, b))
        start = nxt
    return spans


def _quote(content: str, s: int, e: int, a: int, b: int) -> str:
    """Extrait exact (≤ 300 car.) de la phrase ``content[s:e]`` contenant la preuve ``[a, b)``."""
    if e - s <= _MAX_QUOTE:
        return content[s:e].strip()
    a, b = max(s, min(a, e)), max(s, min(b, e))
    if b - a >= _MAX_QUOTE:
        return content[a : a + _MAX_QUOTE].strip()
    pad = (_MAX_QUOTE - (b - a)) // 2
    ws = max(s, a - pad)
    we = min(e, ws + _MAX_QUOTE)
    while ws < a and ws > s and not content[ws - 1].isspace():
        ws += 1
    while we > b and we < e and not content[we].isspace():
        we -= 1
    return content[ws:we].strip()


def _line_quote(content: str, s: int, e: int, a: int, b: int) -> str:
    """Comme :func:`_quote` mais restreint à la ligne physique contenant la preuve."""
    ls = content.rfind("\n", 0, a) + 1
    le = content.find("\n", b)
    le = len(content) if le < 0 else le
    ls, le = max(ls, s), min(le, e)
    return _quote(content, ls, le, a, b)


# --------------------------------------------------------------------------- #
# Nombres en lettres, pourcentages, quantités
# --------------------------------------------------------------------------- #
_UNITS = {
    "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6,
    "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "treize": 13,
    "quatorze": 14, "quinze": 15, "seize": 16,
}  # fmt: skip
_TENS = {
    "vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
}  # fmt: skip
_NUMWORD = (
    r"(?:z[ée]ro|une?|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|onze|douze|treize|quatorze"
    r"|quinze|seize|vingts?|trente|quarante|cinquante|soixante|cents?|mille)"
)
_WORDS = rf"\b{_NUMWORD}(?:[\s\-]+(?:et[\s\-]+)?{_NUMWORD})*\b"
_NUM = r"\d+(?:[.,]\d+)?"


def _words_to_int(text: str) -> int | None:
    """« quarante-cinq » → 45 ; « quatre-vingts » → 80 ; None si un mot est inconnu."""
    total = cur = 0
    prev = ""
    seen = False
    for tok in re.split(r"[\s\-]+", _fold(text).strip()):
        if not tok or tok == "et":
            continue
        seen = True
        if tok in _UNITS:
            cur += _UNITS[tok]
        elif tok in _TENS:
            if tok.startswith("vingt") and prev == "quatre":
                cur += 76  # 4 déjà compté : quatre-vingt = 80
            else:
                cur += _TENS[tok]
        elif tok in ("cent", "cents"):
            cur = (cur or 1) * 100
        elif tok == "mille":
            total += (cur or 1) * 1000
            cur = 0
        else:
            return None
        prev = tok
    return total + cur if seen else None


def _dec(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "."))
    except InvalidOperation:
        return None


def _fmt(value: Decimal) -> str:
    """Décimal sans zéros inutiles (``Decimal("180.0")`` → ``"180"``)."""
    text = format(value.normalize(), "f")
    return text


_PCT_RE = re.compile(
    rf"(?P<w1>{_WORDS})\s+pour\s+cent\s*\(\s*(?P<d1>{_NUM})\s*(?:%|pour\s+cent)?\s*\)"
    rf"|(?P<w2>{_WORDS})\s*\(\s*(?P<d2>{_NUM})\s*\)\s*(?:%|pour\s+cent\b)"
    rf"|(?P<d3>{_NUM})\s*(?:%|pour\s*cent\b)"
    rf"|(?P<w3>{_WORDS})\s+pour\s+cent\b",
    _I,
)


def _pct_value(m: re.Match[str]) -> tuple[Decimal, Provenance] | None:
    """Valeur (en %) et provenance d'un pourcentage reconnu par ``_PCT_RE``."""
    for name in ("d1", "d2", "d3"):
        if m.group(name):
            val = _dec(m.group(name))
            return (val, "explicit") if val is not None else None
    words = m.group("w3")
    num = _words_to_int(words) if words else None
    return (Decimal(num), "deduced") if num is not None else None


_QTY = rf"(?:(?P<qw>{_WORDS})\s*\(\s*(?P<qp>{_NUM})\s*\)|(?P<qd>{_NUM})(?![\d/])|(?P<qo>{_WORDS}))"
_UNIT = (
    r"(?P<u>jours?|mois|semaines?|ans?|ann[ée]es?)\b"
    r"(?:\s+(?P<cal>calendaires?|ouvrables?|ouvr[ée]s?|francs?|cons[ée]cutifs?))?"
)
_QTY_UNIT = re.compile(rf"{_QTY}\s*{_UNIT}", _I)


def _qty_value(m: re.Match[str]) -> tuple[Decimal, Provenance] | None:
    """Quantité d'un ``_QTY`` : le chiffre entre parenthèses prime sur le nombre en lettres."""
    for name in ("qp", "qd"):
        if m.group(name):
            val = _dec(m.group(name))
            return (val, "explicit") if val is not None else None
    words = m.group("qo")
    num = _words_to_int(words) if words else None
    return (Decimal(num), "deduced") if num is not None else None


def _unit_name(raw: str) -> str:
    folded = _fold(raw)
    if folded.startswith("jour"):
        return "jours"
    if folded.startswith("mois"):
        return "mois"
    if folded.startswith("semaine"):
        return "semaines"
    return "ans"


# --------------------------------------------------------------------------- #
# Contexte de passage
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _Ctx:
    """Passage préparé : phrases, titre d'article replié, nature du document."""

    chunk: ChunkInput
    sentences: tuple[tuple[int, int], ...]
    title: str
    avenant: bool

    @property
    def content(self) -> str:
        return self.chunk.content

    @property
    def preamble(self) -> bool:
        """Passage situé avant le premier article (titre, parties, visas)."""
        return self.chunk.article_ref is None

    def conf(self, title_re: re.Pattern[str]) -> float:
        """0,9 si l'article courant correspond au champ, 0,75 sinon."""
        return _CONF_STRONG if title_re.search(self.title) else _CONF_WEAK

    def texts(self) -> list[tuple[int, int, str]]:
        return [(s, e, self.content[s:e]) for s, e in self.sentences]

    def make(
        self,
        field: FieldName,
        text: str,
        prov: Provenance,
        conf: float,
        quote: str,
        *,
        num: Decimal | None = None,
        when: date | None = None,
        unit: str | None = None,
    ) -> Candidate:
        return Candidate(
            field=field,
            value_text=text,
            provenance=prov,
            confidence=conf,
            chunk_id=self.chunk.chunk_id,
            quote=quote,
            extractor=EXTRACTOR_NAME,
            value_num=num,
            value_date=when,
            unit=unit,
        )


def _title_of(chunk: ChunkInput) -> str:
    label = chunk.section_path.split(" > ")[-1] if chunk.section_path else ""
    if not label:
        label = chunk.content.split("\n", 1)[0]
    return _fold(label)


_AVENANT_DOC = re.compile(
    r"(?im)^\s*avenant\s+n\s*[°º˚o]?\s*\w+|\bpr[ée]sent\s+avenant\b|^\s*avenant\s+(?:au|du)\s+march"
)


def _avenant_titles(chunks: list[ChunkInput]) -> set[str]:
    """Titres de documents qui sont des avenants (le n° et le montant visés sont ceux du marché)."""
    found: set[str] = set()
    for ch in chunks:
        if _fold(ch.document_title).lstrip("_- ").startswith("avenant") or _AVENANT_DOC.search(
            ch.content
        ):
            found.add(ch.document_title)
    return found


# --------------------------------------------------------------------------- #
# Pourcentages : avance, retenue, caution, plafond des pénalités, TVA
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class _PctRule:
    field: FieldName
    keyword: re.Pattern[str]
    title: re.Pattern[str]
    stop: re.Pattern[str]  # mots interdits entre le mot-clé et le pourcentage
    require: re.Pattern[str] | None = None  # mot que la phrase doit contenir
    max_gap: int = 70
    max_value: int = 100


_RULES_PCT: tuple[_PctRule, ...] = (
    _PctRule(
        FieldName.ADVANCE_RATE,
        re.compile(r"\bavance(?:\s+(?:forfaitaire|de\s+d[ée]marrage))?", _I),
        re.compile(r"avance"),
        re.compile(
            r"retenue|caution|p[ée]nalit|plafon|\btva\b|taxe|rembours|pr[ée]compt|restitu"
            r"|lib[ée]r|jusqu|atteinte|proportionnel|d[ée]duit|imput",
            _I,
        ),
    ),
    _PctRule(
        FieldName.RETENTION_RATE,
        re.compile(r"\bretenues?(?:\s+(?:de\s+|pour\s+)?garantie)?", _I),
        re.compile(r"retenue|garantie"),
        re.compile(
            r"avance|caution|plafon|\btva\b|taxe|restitu|lib[ée]r|remplac|jusqu|rembours", _I
        ),
    ),
    _PctRule(
        FieldName.PERFORMANCE_BOND_RATE,
        re.compile(
            r"\b(?:caution(?:nement)?|garantie)\s+(?:d[ée]finitive?\s+|de\s+bonne\s+ex[ée]cution"
            r"|de\s+bonne\s+fin)|\bbonne\s+ex[ée]cution|\bcautionnement\s+d[ée]finitif"
            r"|\bcaution\s+d[ée]finitive",
            _I,
        ),
        re.compile(r"caution|garantie|execution"),
        re.compile(r"avance|retenue|p[ée]nalit|plafon|\btva\b|taxe|lib[ée]r|restitu|jusqu", _I),
    ),
    _PctRule(
        FieldName.PENALTY_CAP_RATE,
        re.compile(
            r"\bplafon\w*|\bne\s+(?:peu\w*|pourr\w*)\s+(?:pas\s+)?(?:exc[ée]der|d[ée]passer)"
            r"|\bne\s+(?:d[ée]passe\w*|exc[èe]de\w*)\s+pas|\blimit[ée]e?s?\s+[àa]\b"
            r"|\bau\s+maximum\b|\bmaximum\b",
            _I,
        ),
        re.compile(r"penalit|retard"),
        re.compile(r"avance|retenue|caution|\btva\b|taxe|\bjour", _I),
        require=re.compile(r"p[ée]nalit", _I),
    ),
    _PctRule(
        FieldName.VAT_RATE,
        re.compile(r"\bTVA\b|\btaxe\s+(?:sur|à|a)\s+la\s+valeur\s+ajout[ée]e", _I),
        re.compile(r"montant|prix|tva|taxe"),
        re.compile(r"avance|retenue|caution|p[ée]nalit|plafon", _I),
        max_gap=90,
    ),
)
_GAP_FORBIDDEN = re.compile(r"[\d%;.]")
_REVERSE_GAP_FORBIDDEN = re.compile(r"[\d%;.,:]")


def _percent_candidates(ctx: _Ctx, rule: _PctRule) -> list[Candidate]:
    out: list[Candidate] = []
    content = ctx.content
    for s, e, text in ctx.texts():
        if rule.require and not rule.require.search(text):
            continue
        pcts = list(_PCT_RE.finditer(text))
        if not pcts:
            continue
        for kw in rule.keyword.finditer(text):
            chosen: re.Match[str] | None = None
            for pm in pcts:
                if pm.start() < kw.end():
                    continue
                gap = text[kw.end() : pm.start()]
                if (
                    len(gap) <= rule.max_gap
                    and not _GAP_FORBIDDEN.search(gap)
                    and not rule.stop.search(gap)
                ):
                    chosen = pm
                break  # seul le premier pourcentage après le mot-clé est candidat
            span_a, span_b = kw.start(), kw.end()
            if chosen is None:
                for pm in reversed(pcts):
                    if pm.end() > kw.start():
                        continue
                    gap = text[pm.end() : kw.start()]
                    if (
                        len(gap) <= rule.max_gap
                        and not _REVERSE_GAP_FORBIDDEN.search(gap)
                        and not rule.stop.search(gap)
                    ):
                        chosen = pm
                    break
            if chosen is None:
                continue
            parsed = _pct_value(chosen)
            if parsed is None or not 0 < parsed[0] <= rule.max_value:
                continue
            value, prov = parsed
            a, b = min(span_a, chosen.start()), max(span_b, chosen.end())
            out.append(
                ctx.make(
                    rule.field,
                    f"{_fmt(value)} %",
                    prov,
                    ctx.conf(rule.title),
                    _quote(content, s, e, s + a, s + b),
                    num=value,
                )
            )
    return out


def _extract_percents(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    for rule in _RULES_PCT:
        out.extend(_percent_candidates(ctx, rule))
    return out


# --------------------------------------------------------------------------- #
# Montants HT / TTC
# --------------------------------------------------------------------------- #
_AMT_RE = re.compile(
    r"(?P<num>\d{1,3}(?:[\s.]\d{3})+(?:,\d{1,2})?|\d+,\d{1,2}|\d{4,})"
    r"(?:\s*(?P<cur>(?:DZD|DA|D\.A\.?)(?![\w])|dinars?\b(?:\s+alg[ée]riens?)?))?",
    _I,
)
_OTHER_AMT = re.compile(
    r"p[ée]nalit|avance|caution|retenue|plafon|par\s+jour|\btva\b|taxe\s+sur\s+la\s+valeur"
    r"|acompte|r[ée]vision|augment|diminu|major|r[ée]duit|variation|capital|[ée]quivalent"
    r"|suppl[ée]ment|compl[ée]mentaire|avenant|initial|bordereau|\bsituation\b|d[ée]compte",
    _I,
)
_HT_RE = re.compile(r"hors[\s-]+taxes?|\bH\.?T\b\.?", _I)
_TTC_RE = re.compile(r"toutes\s+taxes\s+comprises?|taxes?\s+comprises?|\bT\.?T\.?C\b\.?", _I)
_MAIN_KW = re.compile(r"montant|prix|somme|co[uû]t|valeur", _I)
_SUBJ_KW = re.compile(r"march[ée]|contrat|global|total|forfaitaire|offre|travaux|ensemble", _I)
_AMT_TITLE = re.compile(r"montant|prix|offre|remuneration|financ")


def _tax_flag(lead: str, trail: str) -> str | None:
    """« ht » ou « ttc » : la mention accolée au montant prime, sinon la dernière du préfixe."""
    near = re.match(
        r"[\s(,]*(?:(?P<ht>hors[\s-]+taxes?|H\.?T\b)|(?P<ttc>toutes\s+taxes|T\.?T\.?C\b))",
        trail,
        _I,
    )
    if near:
        return "ht" if near.group("ht") else "ttc"
    last_ht = [m.start() for m in _HT_RE.finditer(lead)]
    last_ttc = [m.start() for m in _TTC_RE.finditer(lead)]
    if not last_ht and not last_ttc:
        return None
    if last_ttc and (not last_ht or last_ttc[-1] > last_ht[-1]):
        return "ttc"
    return "ht"


def _extract_amounts(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    content = ctx.content
    title_ok = bool(_AMT_TITLE.search(ctx.title))
    for s, e, text in ctx.texts():
        prev_end = 0
        prev_ok = False
        for am in _AMT_RE.finditer(text):
            lead_start = prev_end
            lead, trail = text[lead_start : am.start()], text[am.end() : am.end() + 40]
            prev_end = am.end()
            raw_num = am.group("num")
            if not am.group("cur") and not re.search(r"[\s.,]", raw_num):
                prev_ok = False
                continue  # entier nu sans devise (année, numéro…)
            value = parse_french_number(raw_num)
            ok = False
            flag = _tax_flag(lead, trail)
            main = _MAIN_KW.search(lead)
            if (
                value is not None
                and value > 0
                and flag is not None
                and not _OTHER_AMT.search(lead)
                and (main or prev_ok)
                and (_SUBJ_KW.search(text) or title_ok or prev_ok)
            ):
                ok = True
                field = FieldName.AMOUNT_HT if flag == "ht" else FieldName.AMOUNT_TTC
                a = s + (lead_start + main.start() if main else am.start())
                unit = detect_currency(am.group(0), trail[:20], text)
                out.append(
                    ctx.make(
                        field,
                        am.group(0).strip(),
                        "explicit",
                        ctx.conf(_AMT_TITLE),
                        _quote(content, s, e, a, s + am.end()),
                        num=value,
                        unit=unit,
                    )
                )
            prev_ok = ok
    return out


# --------------------------------------------------------------------------- #
# Délai d'exécution, garantie, paiement
# --------------------------------------------------------------------------- #
_DUR_KW = re.compile(
    r"\b(?:d[ée]lai|dur[ée]e)\s+(?:(?:global|contractuel|total)\s+)?"
    r"(?:(?:d['’]\s*|de\s+|des\s+|du\s+)(?:ex[ée]cution|r[ée]alisation|ach[èe]vement|travaux"
    r"|march[ée]|contrat))|\bd[ée]lai\s+(?:global|contractuel|total)\b",
    _I,
)
_DUR_STOP = re.compile(
    r"p[ée]nalit|garantie|paiement|retard|prolong|port[ée]|augment|suppl|dans\s+les|remis"
    r"|fourni|transmis|d[ée]pos",
    _I,
)
_DUR_ODS = re.compile(
    rf"\bd[ée]lai\s+(?:maximum\s+|maximal\s+)?de\s+{_QTY}\s*{_UNIT}\s+[àa]\s+compter\s+"
    r"(?:de|du|des)\s+(?:la\s+)?(?:date\s+(?:de\s+)?)?(?:(?:la\s+)?notification\s+(?:de\s+)?)?"
    r"(?:l['’]\s*)?(?:ordre\s+de\s+service|d[ée]marrage|commencement|signature)",
    _I,
)
_DUR_CONTEXT = re.compile(r"travaux|ex[ée]cut|r[ée]alis|ouvrage|ach[èe]v|march[ée]", _I)
_DUR_TITLE = re.compile(r"delai|duree")


def _duration_from(
    ctx: _Ctx,
    field: FieldName,
    s: int,
    e: int,
    start: int,
    m: re.Match[str],
    ev_a: int,
    conf: float,
) -> Candidate | None:
    parsed = _qty_value(m)
    if parsed is None or parsed[0] <= 0:
        return None
    value, prov = parsed
    unit = _unit_name(m.group("u"))
    cal = _fold(m.group("cal") or "")
    text = f"{_fmt(value)} {unit}" + (f" {cal}" if cal else "")
    b = start + m.end()
    return ctx.make(
        field,
        text,
        prov,
        conf,
        _quote(ctx.content, s, e, s + ev_a, s + b),
        num=value,
        unit=unit,
    )


def _extract_duration(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    conf = ctx.conf(_DUR_TITLE)
    for s, e, text in ctx.texts():
        for kw in _DUR_KW.finditer(text):
            rest = text[kw.end() :]
            val = _QTY_UNIT.search(rest)
            if val is None:
                continue
            gap = rest[: val.start()]
            if len(gap) > 90 or re.search(r"[\d;.]", gap) or _DUR_STOP.search(gap):
                continue
            cand = _duration_from(ctx, FieldName.DURATION, s, e, kw.end(), val, kw.start(), conf)
            if cand:
                out.append(cand)
        if _DUR_CONTEXT.search(text):
            for om in _DUR_ODS.finditer(text):
                cand = _duration_from(ctx, FieldName.DURATION, s, e, 0, om, om.start(), conf)
                if cand:
                    out.append(cand)
    return out


_WAR_KW = re.compile(
    r"\b(?:d[ée]lai|p[ée]riode|dur[ée]e)\s+de\s+(?:la\s+)?garantie"
    r"(?:\s+(?:contractuelle|de\s+parfait\s+ach[èe]vement))?"
    r"|\bgarantie\s+(?:de\s+parfait\s+ach[èe]vement\s+)?"
    r"(?:(?:est|sera)\s+(?:de|fix[ée]e?\s+[àa])\s*|(?:de|d['’])\s*)",
    _I,
)
_WAR_TITLE = re.compile(r"garantie|reception")


def _extract_warranty(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    conf = ctx.conf(_WAR_TITLE)
    for s, e, text in ctx.texts():
        for kw in _WAR_KW.finditer(text):
            rest = text[kw.end() :]
            val = _QTY_UNIT.search(rest)
            if val is None:
                continue
            gap = rest[: val.start()]
            if len(gap) > 60 or re.search(r"[\d;.]|retenue|caution", gap, _I):
                continue
            if _fold(kw.group()).startswith("garantie") and gap.strip():
                continue  # « garantie de … » : la durée doit suivre immédiatement
            cand = _duration_from(
                ctx, FieldName.WARRANTY_PERIOD, s, e, kw.end(), val, kw.start(), conf
            )
            if cand:
                out.append(cand)
    return out


_PAY_TITLE = re.compile(r"paiement|reglement|facturation")
_PAY_WORDS = re.compile(
    r"\bd[ée]lai|\bsituations?\b|\bacomptes?\b|\bd[ée]comptes?\b|\bfactures?\b|\bvirements?\b",
    _I,
)
_PAY_ANY = re.compile(
    r"paiements?|r[èe]glements?|pay[ée]e?s?|r[ée]gl[ée]e?s?|factur|acomptes?|situations?", _I
)
_PAY_DAYS = (
    re.compile(rf"\bd[ée]lai\b[^.;\d]{{0,50}}?{_QTY}\s*{_UNIT}", _I),
    re.compile(rf"\b(?:sous|dans\s+les)\s+{_QTY}\s*{_UNIT}", _I),
)
_HEADING_LINE = re.compile(r"^\s*(?:article|art\.?)\s+\d", _I)


def _extract_payment(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    in_title = bool(_PAY_TITLE.search(ctx.title))
    for s, e, text in ctx.texts():
        if _HEADING_LINE.match(text) and "\n" not in text.strip():
            continue
        days: re.Match[str] | None = None
        for rx in _PAY_DAYS:
            for dm in rx.finditer(text):
                if _fold(dm.group("u")).startswith("jour"):
                    days = dm
                    break
            if days is not None:
                break
        if in_title:
            if not _PAY_WORDS.search(text) or len(text) < 20:
                continue
            conf = _CONF_STRONG
        else:
            if days is None or not _PAY_ANY.search(text) or not re.search(r"d[ée]lai", text, _I):
                continue
            conf = _CONF_WEAK
        value: Decimal | None = None
        prov: Provenance = "explicit"
        unit: str | None = None
        if days is not None:
            parsed = _qty_value(days)
            if parsed is not None:
                value, prov = parsed
                unit = "jours"
        quote = _quote(ctx.content, s, e, s, e)
        out.append(
            ctx.make(
                FieldName.PAYMENT_TERMS,
                re.sub(r"\s+", " ", quote),
                prov,
                conf,
                quote,
                num=value,
                unit=unit,
            )
        )
    return out


# --------------------------------------------------------------------------- #
# Pénalité journalière
# --------------------------------------------------------------------------- #
_FRAC = r"(?P<fa>\d{1,3})\s*/\s*(?P<fb>\d{1,3}(?:[\s.]\d{3})*|\d+)(?![\d/])"
_ORD = r"(?P<ord>mill?i[eè]mes?|centi[eè]mes?)"
_RATE_RE = re.compile(
    rf"(?:(?P<wo1>{_WORDS})\s*mill?i[eè]mes?\s*\(\s*)?(?<![\d/]){_FRAC}"
    rf"|(?P<pn>{_NUM}|{_WORDS})\s+pour\s+mille\b"
    rf"|(?P<wo2>{_WORDS})\s+{_ORD}"
    rf"|(?P<pc>{_NUM})\s*(?:%|pour\s*cent\b)",
    _I,
)
_PER_DAY = re.compile(
    r"\bpar\s+jour|\bchaque\s+jour|\bpar\s+journ[ée]e|\bjournali|\bquotidien|/\s*jour\b", _I
)
_CAP_NEAR = re.compile(r"plafon|maximum|exc[ée]d|d[ée]pass|limit|cumul", _I)
_PEN_TITLE = re.compile(r"penalit|retard")


def _rate_of(m: re.Match[str]) -> tuple[Decimal, str, Provenance] | None:
    """(fraction par jour, forme écrite, provenance) pour un match de ``_RATE_RE``."""
    if m.group("fa") is not None:
        a = _dec(m.group("fa"))
        b = _dec(re.sub(r"[\s.]", "", m.group("fb")))
        if a is None or b is None or b == 0:
            return None
        text = f"{m.group('fa')}/{re.sub(r'[^0-9]', '', m.group('fb'))}"
        return a / b, text, "explicit"
    if m.group("pn") is not None:
        raw = m.group("pn")
        val = _dec(raw) if re.fullmatch(_NUM, raw) else None
        prov: Provenance = "deduced"
        if val is None:
            n = _words_to_int(raw)
            val = Decimal(n) if n is not None else None
        if val is None:
            return None
        return val / Decimal(1000), f"{_fmt(val)}/1000", prov
    if m.group("wo2") is not None:
        n = _words_to_int(m.group("wo2"))
        if n is None:
            return None
        denom = 1000 if _fold(m.group("ord")).startswith("mill") else 100
        return Decimal(n) / Decimal(denom), f"{n}/{denom}", "deduced"
    if m.group("pc") is not None:
        val = _dec(m.group("pc"))
        if val is None or not 0 < val <= 5:
            return None
        return val / Decimal(100), f"{m.group('pc')} %", "explicit"
    return None


def _extract_penalty_rate(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    for s, e, text in ctx.texts():
        if not re.search(r"p[ée]nalit|retard", text, _I):
            continue
        days = list(_PER_DAY.finditer(text))
        if not days:
            continue
        best: tuple[int, re.Match[str], tuple[Decimal, str, Provenance]] | None = None
        for rm in _RATE_RE.finditer(text):
            parsed = _rate_of(rm)
            if parsed is None or not 0 < parsed[0] <= Decimal("0.05"):
                continue
            if rm.group("pc") is not None and _CAP_NEAR.search(
                text[max(0, rm.start() - 45) : rm.start()]
            ):
                continue
            dist = min(
                abs(rm.start() - d.end()) if rm.start() >= d.end() else d.start() - rm.end()
                for d in days
            )
            if best is None or dist < best[0]:
                best = (dist, rm, parsed)
        if best is None or best[0] > 160:
            continue
        _, rm, (rate, written, prov) = best
        nearest = min(days, key=lambda d: abs(d.start() - rm.start()))
        a, b = min(rm.start(), nearest.start()), max(rm.end(), nearest.end())
        out.append(
            ctx.make(
                FieldName.PENALTY_RATE,
                written,
                prov,
                ctx.conf(_PEN_TITLE),
                _quote(ctx.content, s, e, s + a, s + b),
                num=rate,
            )
        )
    return out


# --------------------------------------------------------------------------- #
# Numéro du marché
# --------------------------------------------------------------------------- #
_NUMSIGN = r"(?:n\s*[°º˚]|\bn[o°]\b\.?|\bnum[ée]ro\b|\bnum\b\.?)\s*:?\s*"
_ID = r"(?P<id>(?=[\w/.\-]*\d)\w(?:[\w/.\-]*\w)?)"
_CN_RE = re.compile(
    rf"\b(?:march[ée]s?|contrats?|conventions?)\b(?P<gap>(?:\s+[A-Za-zÀ-ÿ'’\-]{{1,20}}){{0,4}}?)"
    rf"\s*{_NUMSIGN}{_ID}",
    _I,
)
_CN_REF = re.compile(
    r"\b(?:r[ée]f(?:[ée]rence)?(?:\s+du\s+(?:march[ée]|contrat))?"
    r"|num[ée]ro\s+du\s+(?:march[ée]|contrat)|identifiant\s+du\s+(?:march[ée]|contrat))"
    rf"\s*(?::|n\s*[°º˚])\s*{_ID}",
    _I,
)
_CN_BAD_GAP = re.compile(r"initial|base|avenant|pr[ée]c[ée]dent|ant[ée]rieur", _I)


def _extract_contract_number(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    if ctx.avenant:
        return out  # le n° visible est celui du marché de base
    content = ctx.content
    for s, e, text in ctx.texts():
        if re.search(r"avenant", text, _I):
            continue
        for m in _CN_RE.finditer(text):
            if _CN_BAD_GAP.search(m.group("gap")):
                continue
            conf = _CONF_STRONG if ctx.preamble else _CONF_WEAK
            out.append(
                ctx.make(
                    FieldName.CONTRACT_NUMBER,
                    m.group("id"),
                    "explicit",
                    conf,
                    _line_quote(content, s, e, s + m.start(), s + m.end()),
                )
            )
        for m in _CN_REF.finditer(text):
            out.append(
                ctx.make(
                    FieldName.CONTRACT_NUMBER,
                    m.group("id"),
                    "explicit",
                    _CONF_WEAK,
                    _line_quote(content, s, e, s + m.start(), s + m.end()),
                )
            )
    return out


# --------------------------------------------------------------------------- #
# Entreprise titulaire
# --------------------------------------------------------------------------- #
_LABEL = (
    r"(?:entrepreneur|entreprise|titulaire|co-?contractant|prestataire|attributaire"
    r"|soci[ée]t[ée]|fournisseur|contractant)"
)
_DENOM = re.compile(
    r"ci[\s-]apr[èe]s\s+(?:(?:d[ée]nomm|d[ée]sign|appel)[ée]e?s?\s*)?:?\s*[«\"“']?\s*"
    rf"(?:(?:le|la|l['’])\s*)?{_LABEL}\b",
    _I,
)
_LEAD = re.compile(
    r"\s*(?:d['’]\s*une\s+part|d['’]\s*autre\s+part|et|ou|entre\s+les\s+soussign[ée]s|entre"
    r"|ensuite|l['’]\s*entreprise|l['’]\s*entrepreneur|la\s+soci[ée]t[ée]|le\s+titulaire"
    r"|titulaire)\b\s*[,:]?\s*",
    _I,
)
_NAME_END = re.compile(
    r"[,;(«\"“]|\s+(?:au\s+capital|immatricul\w*|dont\s+le\s+si[èe]ge|sis(?:e|es)?\b"
    r"|situ[ée]e?s?\b|repr[ée]sent[ée]e?s?\b|inscrit\w*|domicili\w*|ayant\s+son|agissant"
    r"|NIF\b|RC\b|n\s*°|ci[\s-]apr[èe]s)",
    _I,
)
_TITULAIRE = re.compile(
    r"\b(?:titulaire(?:\s+du\s+(?:pr[ée]sent\s+)?(?:march[ée]|contrat))?\s*(?::|est|sera)"
    r"|attribu[ée]e?\s+[àa]|adjug[ée]e?\s+[àa]|conclu\s+avec|pass[ée]\s+avec)\s*",
    _I,
)
_ENTREPRISE = re.compile(r"(?i:\bl['’]\s*entreprise\b|\bla\s+soci[ée]t[ée]\b)\s+(?=[A-ZÀ-Ý0-9])")
_NOT_COMPANY = re.compile(r"ma[iî]tre\s+d['’]ouvrage|\bl['’]iap\b|^(?:le|la|les|l['’])\s", _I)


def _clean_name(seg: str, start: int = 0) -> tuple[int, int, str] | None:
    """Raison sociale au début de ``seg[start:]`` : (début, fin, nom normalisé) ou None."""
    pos = start
    while True:
        m = _LEAD.match(seg, pos)
        if not m or m.end() == pos:
            break
        pos = m.end()
    while pos < len(seg) and seg[pos].isspace():
        pos += 1
    end_m = _NAME_END.search(seg, pos)
    end = end_m.start() if end_m else len(seg)
    raw = seg[pos:end].rstrip(" \t\r\n,;:-–")
    name = re.sub(r"\s+", " ", raw).strip()
    if not 3 <= len(name) <= 120 or not (
        name[0].isalnum() and (name[0].isupper() or name[0].isdigit())
    ):
        return None
    if _NOT_COMPANY.search(name):
        return None
    return pos, pos + len(raw), name


def _extract_contractor(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    content = ctx.content
    conf_pre = _CONF_STRONG if ctx.preamble else _CONF_WEAK
    for s, e, text in ctx.texts():
        found: list[tuple[int, int, str, float]] = []
        for dm in _DENOM.finditer(text):
            seg = text[: dm.start()]
            cut = max(seg.rfind("»"), seg.rfind("”"))
            nm = _clean_name(seg, cut + 1 if cut >= 0 else 0)
            if nm:
                found.append((nm[0], nm[1], nm[2], conf_pre))
        for tm in _TITULAIRE.finditer(text):
            nm = _clean_name(text, tm.end())
            if nm:
                found.append((nm[0], nm[1], nm[2], conf_pre))
        if ctx.preamble:
            for em in _ENTREPRISE.finditer(text):
                nm = _clean_name(text, em.end())
                if nm:
                    found.append((nm[0], nm[1], nm[2], _CONF_WEAK))
        for a, b, name, conf in found:
            out.append(
                ctx.make(
                    FieldName.CONTRACTOR,
                    name,
                    "explicit",
                    conf,
                    _quote(content, s, e, s + a, s + b),
                )
            )
    return out


# --------------------------------------------------------------------------- #
# Date de signature
# --------------------------------------------------------------------------- #
_MONTHS = (
    "janvier|f[ée]vrier|mars|avril|mai|juin|juillet|ao[ûu]t|septembre|octobre|novembre|d[ée]cembre"
)
_MONTH_INDEX = {
    m: i
    for i, m in enumerate(
        (
            "janvier",
            "fevrier",
            "mars",
            "avril",
            "mai",
            "juin",
            "juillet",
            "aout",
            "septembre",
            "octobre",
            "novembre",
            "decembre",
        ),  # fmt: skip
        start=1,
    )
}
_DATE = (
    r"(?:(?P<dd>\d{1,2})[/.\-](?P<dm>\d{1,2})[/.\-](?P<dy>\d{4})"
    rf"|(?P<ld>\d{{1,2}}(?:er)?|premier)\s+(?P<lm>{_MONTHS})\s+(?P<ly>\d{{4}}))"
)
_SIGN_FAIT = re.compile(
    rf"\bfait\s+(?:[àa]|en)\s+[^,\n.;]{{1,60}}?\s*,?\s*(?:le|en\s+date\s+du|ce)\s+{_DATE}", _I
)
_SIGN_LE = re.compile(
    rf"\bsign[ée]e?s?\s+(?:[àa]\s+[^,\n.;]{{1,40}}?\s*,?\s*)?(?:le|en\s+date\s+du)\s+{_DATE}", _I
)
_SIGN_LABEL = re.compile(rf"\bdate\s+de\s+(?:la\s+)?signature\s*:?\s*(?:le\s+)?{_DATE}", _I)
_SIGN_TITLE = re.compile(r"vigueur|signature|dispositions finales|entree")
_AFTER_NUMBER = re.compile(
    rf"(?P<pre>\S+\s+)?(?:march[ée]|contrat)\s+(?:\S+\s+){{0,2}}?{_NUMSIGN}{_ID}\s*,?\s*$", _I
)


def _parse_date(m: re.Match[str]) -> date | None:
    try:
        if m.group("dd"):
            return date(int(m.group("dy")), int(m.group("dm")), int(m.group("dd")))
        day_raw = _fold(m.group("ld"))
        day = 1 if day_raw in ("1er", "premier") else int(day_raw)
        return date(int(m.group("ly")), _MONTH_INDEX[_fold(m.group("lm"))], day)
    except (ValueError, KeyError):
        return None


def _date_text(m: re.Match[str]) -> str:
    start = m.start("dd") if m.group("dd") else m.start("ld")
    end = m.end("dy") if m.group("dd") else m.end("ly")
    return m.string[start:end]


def _extract_signed_date(ctx: _Ctx) -> list[Candidate]:
    out: list[Candidate] = []
    content = ctx.content
    for s, e, text in ctx.texts():
        for rx, strong in ((_SIGN_FAIT, True), (_SIGN_LE, False), (_SIGN_LABEL, True)):
            for m in rx.finditer(text):
                if rx is _SIGN_LE:
                    after = _AFTER_NUMBER.search(text[: m.start()])
                    if after and _fold(after.group("pre") or "").strip() != "present":
                        continue  # « Vu le marché n° X signé le … » : date du marché visé
                when = _parse_date(m)
                if when is None:
                    continue
                conf = _CONF_STRONG if strong or _SIGN_TITLE.search(ctx.title) else _CONF_WEAK
                out.append(
                    ctx.make(
                        FieldName.SIGNED_DATE,
                        _date_text(m),
                        "explicit",
                        conf,
                        _quote(content, s, e, s + m.start(), s + m.end()),
                        when=when,
                    )
                )
    return out


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
_EXTRACTORS: tuple[Callable[[_Ctx], list[Candidate]], ...] = (
    _extract_contract_number,
    _extract_contractor,
    _extract_signed_date,
    _extract_amounts,
    _extract_percents,
    _extract_duration,
    _extract_payment,
    _extract_penalty_rate,
    _extract_warranty,
)
_AVENANT_SUPPRESSED = frozenset(
    {FieldName.CONTRACT_NUMBER, FieldName.AMOUNT_HT, FieldName.AMOUNT_TTC, FieldName.DURATION}
)


def extract_rules(chunks: list[ChunkInput]) -> list[Candidate]:
    """Extrait les candidats de tous les champs à partir des passages, par règles.

    Les doublons exacts (même champ, même valeur, même passage) sont fusionnés en gardant la
    plus haute confiance ; plusieurs candidats par champ restent possibles (fusion en aval).
    Pour un avenant, le n° de contrat, les montants et le délai (qui concernent le marché de
    base ou une variation) ne sont pas proposés.
    """
    avenants = _avenant_titles(chunks)
    best: dict[tuple[object, ...], Candidate] = {}
    for chunk in chunks:
        ctx = _Ctx(
            chunk=chunk,
            sentences=tuple(_sentence_spans(chunk.content)),
            title=_title_of(chunk),
            avenant=chunk.document_title in avenants,
        )
        for extractor in _EXTRACTORS:
            for cand in extractor(ctx):
                if ctx.avenant and cand.field in _AVENANT_SUPPRESSED:
                    continue
                key = (
                    cand.field,
                    cand.value_text,
                    cand.value_num,
                    cand.value_date,
                    cand.unit,
                    cand.chunk_id,
                )
                if key not in best or cand.confidence > best[key].confidence:
                    best[key] = cand
    return list(best.values())

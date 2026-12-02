"""Analyse (sans base de données ni LLM) d'un avenant : en-tête et modifications proposées.

L'analyse repose sur des règles lexicales sur du français juridique. Principes :

- le texte est « replié » (minuscules, sans accents) par un repli qui **conserve les positions** :
  les extraits (``quote``) sont donc toujours des sous-chaînes exactes du texte d'origine ;
- une modification est détectée **par article** de l'avenant : on ignore l'objet de l'avenant,
  l'entrée en vigueur, les clauses inchangées et les signatures ;
- seules les phrases qui portent un verbe de modification (« est modifié », « est porté »,
  « est supprimé », « il est ajouté »…) fournissent des valeurs : le montant initial (« fixé à X »)
  et les simples renvois (« Conformément à l'article 3 du marché initial, … ») sont écartés ;
- les montants sont des ``Decimal`` ; les durées sont ramenées en jours (1 mois = 30 j,
  1 an = 365 j, 1 semaine = 7 j ; ``duration_approx=True`` pour mois et années).
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from contract_rag.amendments.types import AmendmentInfo, ChangeCandidate, ChangeType, Topic
from contract_rag.extraction.llm import parse_duration, parse_fr_date, parse_number_words
from contract_rag.extraction.schema import ChunkInput
from contract_rag.parsing.bordereau import detect_currency, parse_french_number

QUOTE_MAX = 400
CONF_EXPLICIT = 0.9
CONF_WEAK = 0.7
_DAYS_PER_UNIT = {"jours": 1, "semaines": 7, "mois": 30, "ans": 365}
_MAX_HEADING = 150

# --------------------------------------------------------------------------- repli de texte


def _fold(text: str) -> str:
    """Minuscules sans accents, apostrophes et espaces normalisés, **longueur conservée**."""
    out: list[str] = []
    for ch in text:
        if ch in "’‘`´":
            out.append("'")
        elif ch in "    ":
            out.append(" ")
        else:
            base = "".join(
                c for c in unicodedata.normalize("NFD", ch) if unicodedata.category(c) != "Mn"
            ).lower()
            out.append(base if len(base) == 1 else ch)
    return "".join(out)


# --------------------------------------------------------------------------- motifs


def _amt(p: str) -> str:
    """Motif d'un montant (groupes ``{p}n`` pour le nombre, ``{p}c`` pour la devise)."""
    return (
        rf"(?P<{p}n>\d{{1,3}}(?:[\s.]\d{{3}})+(?:,\d+)?|\d+(?:[.,]\d+)?)"
        rf"(?:\s*(?P<{p}c>da\b|dzd\b|dinars?\b|euros?\b|€))?"
    )


_OBJ = r"(?:\s+(?:le|la|l')\s*(?:montant|prix|delai|duree|marche)(?:\s+[a-z']+){0,3}?)?"
_SUM = r"(?:la\s+somme\s+de\s+|un\s+montant\s+de\s+|un\s+total\s+de\s+)?"
_UP = r"(?P<inc>augment\w*|major\w*|accru\w*|rehauss\w*|plus-value|supplement\w*)"
_DN = r"(?P<dec>diminu\w*|reduit\w*|reduction|minor\w*|moins-value|baiss\w*|abaiss\w*)"
_DELTA_RE = re.compile(rf"(?:{_UP}|{_DN}){_OBJ}\s*(?:ainsi\s+)?(?:de\b|d')\s*{_SUM}{_amt('d')}")
_NEW_RE = re.compile(
    r"(?:port|ramen|reduit|revis|passe)\w*\s*(?:ainsi\s+)?"
    rf"(?:de\s+{_amt('a')}\s+)?a\s+{_SUM}{_amt('b')}"
)
_AFTER_AMOUNT = re.compile(
    r"^\s*(?:%|/\s*\d|pour\s*cent|jours?\b|mois\b|ans?\b|annees?\b|semaines?\b)"
)
_BASIS = re.compile(
    r"\b(?:(?P<ht>hors\s+taxes?|h\.?t)|(?P<ttc>toutes\s+taxes\s+comprises?|t\.?t\.?c))\b"
)
_DINAR = re.compile(r"\bdinars?\b")

_UNIT_RE = re.compile(r"\b(?:jours?|mois|ans?|annees?|semaines?)\b")
_NOT_DURATION = re.compile(r"\b(?:da|dzd|dinars?|euros?)\b|%|€")
_DUR_UP = r"(?P<up>(?:prolong|prorog|allong|augment|major|etend|report|rallong|supplement)\w*)"
_DUR_DN = r"(?P<dn>(?:reduit|reduis|diminu|raccourc|abreg|minor)\w*)"
_DUR_DELTA_RE = re.compile(
    rf"(?:{_DUR_UP}|{_DUR_DN})\s*(?:ainsi\s+)?"
    r"(?:(?:le|la|l')\s*(?:delai|duree)(?:\s+[a-z']+){0,4}?\s+)?(?:de\b|d')\s*"
    r"(?P<seg>[^;\x00]{1,45})"
)
_DUR_NEW_RE = re.compile(
    r"(?:port|ramen|reduit|revis|passe)\w*\s*(?:ainsi\s+)?"
    r"(?:de\s+[^;\x00]{1,40}?\s+)?a\s+(?P<seg>[^;\x00]{1,45})"
)

_DELETE_RE = re.compile(
    r"\b(?:est|sont|sera|seront)\s+(?:ainsi\s+|donc\s+|purement\s+et\s+simplement\s+"
    r"|definitivement\s+)?(?:supprim|abrog|annul|retir|elimin|radi)\w*"
    r"|\b(?:supprime|abroge)\s+(?:les?\s+|la\s+|l')"
    r"|\bsuppression\s+(?:de\s+l'|des?\s+|du\s+)"
)
_ADD_RE = re.compile(
    r"\b(?:est|sont|sera|seront)\s+(?:ainsi\s+|donc\s+|egalement\s+)?"
    r"(?:ajoute|insere|cree|introduit|adjoint)\w*"
    r"|\b(?:ajout|insertion|creation)\s+d'(?:un|une)\b"
)
_MOD_RE = re.compile(
    r"\b(?:est|sont|sera|seront)\s+(?:ainsi\s+|donc\s+|desormais\s+|egalement\s+"
    r"|en\s+consequence\s+)?(?!portee?s?\s+a\s+la\s+connaissance)"
    r"(?:modifi|remplac|complet|prolong|prorog|augment|major|accru|diminu|reduit|minor|port"
    r"|ramen|rectifi|revis|report|etend|redig|actualis|allong)\w*"
    r"|\bpasse(?:nt)?\s+de\b"
    r"|\bconvien\w+\s+(?:de|d')\s*(?:modifier|remplacer|completer|prolonger|proroger|augmenter"
    r"|majorer|diminuer|reduire|porter|ramener|rectifier|reviser)\b"
)
_NEG = re.compile(
    r"\bne\s+(?:\w+\s+){0,3}pas\b|\bn'(?:est|a|ont|ete)\s+pas\b|\baucune?\s+modification"
    r"|\binchange|\bsans\s+modification|\bnon\s+modifie"
)
_ARTICLE_WORD = re.compile(r"\barticle\b")

_ART_REF = re.compile(r"\barticle\s+(?P<n>\d+(?:\.\d+)*(?:\s*(?:bis|ter|quater)\b)?)")
_NEW_ART_REF = re.compile(
    r"\b(?:un|une|nouvel|nouvelle)\s+(?:nouvel\s+|nouvelle\s+)?article\s+"
    r"(?P<n>\d+(?:\.\d+)*(?:\s*(?:bis|ter|quater)\b)?)"
)
_OWN_REF = re.compile(r"^\s*(?:du\s+)?(?:present\s+avenant|de\s+l'avenant|ci-)")
_SUBORDINATE = re.compile(
    r"conforme|en\s+application|\bselon\b|aux\s+termes|\bvu\b|en\s+vertu|par\s+derogation"
    r"|sous\s+reserve|\bprevu|tel\s+que|\bvisee?s?\b|au\s+sens|\bcf\b|\bapres\s+l'"
)

_HEADING = re.compile(
    r"^\s*(?:article|art\b\.?)\s+"
    r"(?P<num>premier|\d+(?:\.\d+)*(?:\s*(?:bis|ter|quater))?)(?![\w])"
    r"\s*(?P<sep>[:.\-–—]*)\s*(?P<rest>.*)$"
)
_CUT = re.compile(
    r"(?im)^[ \t]*(?:fait\s+[aà]\b|le\s+ma[iî]tre\s+d.ouvrage\b|pour\s+(?:le|l.)\s*"
    r"(?:ma[iî]tre|entrepreneur)|(?:chapitre|titre|section|partie)\s+(?:\d+|[ivxlc]+|premier)\b)"
)
_IGNORED_TITLE = re.compile(
    r"^(?:objet(?:\s+de\s+l'?avenant|\s+du\s+present\s+avenant)?\s*$"
    r"|(?:entree\s+en\s+vigueur|prise\s+d'effet|date\s+d'effet|effet\b|signatures?\b"
    r"|clauses?\s+(?:inchangees|non\s+modifiees|restant\s+inchangees)"
    r"|autres?\s+(?:clauses|dispositions)|dispositions?\s+(?:finales|diverses|inchangees"
    r"|generales|restant\s+applicables)|maintien\s+des\s+(?:autres\s+)?(?:clauses|dispositions)"
    r"|notification|election\s+de\s+domicile))"
)

_TOPIC_RULES: tuple[tuple[Topic, re.Pattern[str]], ...] = (
    ("penalty", re.compile(r"penalit")),
    ("advance", re.compile(r"\bavances?\b")),
    ("retention", re.compile(r"retenue")),
    ("bond", re.compile(r"caution|garantie\s+de\s+bonne")),
    ("warranty", re.compile(r"garantie|reception")),
    ("payment", re.compile(r"paiement|reglement|acompte|decompte|facturation")),
    ("duration", re.compile(r"delai|duree|prolongation|calendrier")),
    (
        "amount",
        re.compile(
            r"montant|\bprix\b|incidence\s+financiere|financier|plus-value|moins-value|cout"
        ),
    ),
    (
        "scope",
        re.compile(r"\bobjet\b|consistance|supplementaires|complementaires|prestations|perimetre"),
    ),
)

_MONTHS = (
    r"(?:janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre)"
)
_DATE = (
    rf"(?:\d{{1,2}}(?:er)?\s+{_MONTHS}\s+\d{{4}}|\d{{1,2}}\s*[/.\-]\s*\d{{1,2}}\s*[/.\-]\s*\d{{4}})"
)
_NUM_MARK = r"(?:n\s*[°º]|numero|num\.?|no\b\.?)\s*:?\s*"
_REF = r"(?P<ref>[a-z0-9][a-z0-9/_.\-]*)"
_KIND_WORDS = (
    r"(?:\s+(?:public|initial|de\s+base|principal|de\s+travaux|de\s+fournitures"
    r"|de\s+services|d'etudes?))*"
)
_BASE_PRIMARY = re.compile(
    r"(?:\bau|\bdu|\bmodifier\s+le|\bmodifie\s+le|\bvu\s+le|\bvu\s+la|\bapplicable\s+au)\s+"
    rf"(?:marche|contrat|convention){_KIND_WORDS}\s+{_NUM_MARK}{_REF}"
)
_BASE_GENERIC = re.compile(rf"\b(?:marche|contrat|convention){_KIND_WORDS}\s+{_NUM_MARK}{_REF}")
_NUMBER_RE = re.compile(
    r"\bavenant\s+(?:(?:numero|num|no|n)\s*[°º]?\.?\s*:?\s*)?"
    r"(?:(?P<digits>\d{1,3})\b(?![/-]\d)|(?P<words>[a-z]+(?:[\s-]+[a-z]+){0,2}))"
)
_SIGNED_AVENANT = re.compile(
    rf"present\s+avenant[^.;]{{0,60}}?sign\w*\s+"
    rf"(?:le|en\s+date\s+du)\s+(?P<d>{_DATE})"
)
_SIGNED_FAIT = re.compile(rf"\bfait\s+a\s+[^,\n]{{1,60}},?\s*le\s+(?P<d>{_DATE})")
_SIGNED_GENERIC = re.compile(rf"\bsign\w*\s+(?:le|en\s+date\s+du)\s+(?P<d>{_DATE})")
_EFFECT_DATE = re.compile(
    r"(?:prend\s+effet|prendra\s+effet|produit\s+(?:ses\s+)?effets?|entre\s+en\s+vigueur"
    r"|entrera\s+en\s+vigueur|est\s+applicable|sera\s+applicable|effet)\s*(?:immediat\w*\s+)?"
    r"(?:a\s+compter\s+(?:du|de)|a\s+partir\s+(?:du|de)|des\s+le|au|le|du|en\s+date\s+du)\s+"
    rf"(?P<d>{_DATE})"
)
_EFFECT_RULE = re.compile(
    r"a\s+compter\s+(?:de|du)\s+(?:sa|la|l'|son)\s*(?:date\s+de\s+)?"
    r"(?:notification|signature|approbation|visa|ordre\s+de\s+service)"
)
_PRIOR_CONTRACT = re.compile(r"march|contrat|convention")


# --------------------------------------------------------------------------- structure


@dataclass(frozen=True, slots=True)
class _Article:
    title: str
    body: str  # texte de l'article sans son titre (sous-chaîne exacte du passage)
    chunk_id: uuid.UUID


def _heading(line: str) -> tuple[str, str] | None:
    """(numéro normalisé, titre) si la ligne est un titre d'article, sinon None."""
    if len(line) > _MAX_HEADING:
        return None
    folded = _fold(line)
    m = _HEADING.match(folded)
    if m is None:
        return None
    rest = line[m.start("rest") : m.end("rest")].strip()
    keyword = line.lstrip()[:3]
    if not (
        m.group("sep") or not rest or rest[0].isupper() or rest[0] in '(«"“' or keyword.isupper()
    ):
        return None
    num = re.sub(r"\s+", " ", m.group("num"))
    return ("1" if num == "premier" else num), rest


def _make_article(chunk: ChunkInput, title: str, start: int, end: int) -> _Article | None:
    segment = chunk.content[start:end]
    cut = _CUT.search(segment)
    if cut is not None:
        segment = segment[: cut.start()]
    body = segment.strip()
    return _Article(title, body, chunk.chunk_id) if body else None


def _path_title(chunk: ChunkInput) -> str:
    last = chunk.section_path.rsplit(">", 1)[-1].strip()
    parsed = _heading(last)
    return parsed[1] if parsed else last


def _segment(chunks: list[ChunkInput]) -> list[_Article]:
    """Découpe les passages en articles (un passage peut en contenir plusieurs ou aucun)."""
    out: list[_Article] = []
    for chunk in chunks:
        content = chunk.content
        heads: list[tuple[int, int, str]] = []
        pos = 0
        for line in content.split("\n"):
            parsed = _heading(line)
            if parsed is not None:
                heads.append((pos, pos + len(line), parsed[1]))
            pos += len(line) + 1
        if not heads:
            if chunk.article_ref is not None:
                art = _make_article(chunk, _path_title(chunk), 0, len(content))
                if art is not None:
                    out.append(art)
            continue
        for i, (_start, end, title) in enumerate(heads):
            nxt = heads[i + 1][0] if i + 1 < len(heads) else len(content)
            art = _make_article(chunk, title, end, nxt)
            if art is not None:
                out.append(art)
    return out


def _sentences(text: str) -> list[tuple[int, int]]:
    """Bornes (début, fin) des phrases ; une phrase peut s'étendre sur plusieurs lignes."""
    spans: list[tuple[int, int]] = []
    pos = 0
    splitter = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-ÖØ-Ý«\"“(])|\n\s*\n")
    for m in splitter.finditer(text):
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    return [(s, e) for s, e in spans if text[s:e].strip()]


# --------------------------------------------------------------------------- valeurs


def _norm_ref(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip())


def _amount(m: re.Match[str], p: str, folded: str) -> Decimal | None:
    """Montant du groupe ``p`` (None si suivi d'une unité de durée ou d'un pourcentage)."""
    end = m.end(f"{p}c") if m.group(f"{p}c") else m.end(f"{p}n")
    if _AFTER_AMOUNT.match(folded[end : end + 14]):
        return None
    return parse_french_number(m.group(f"{p}n"))


@dataclass(frozen=True, slots=True)
class _Money:
    delta: Decimal | None
    new: Decimal | None
    basis: Literal["HT", "TTC"] | None
    currency: str | None


def _money(scope_f: str, scope_o: str) -> _Money:
    delta: Decimal | None = None
    new: Decimal | None = None
    anchor: int | None = None
    for m in _DELTA_RE.finditer(scope_f):
        value = _amount(m, "d", scope_f)
        if value is not None:
            delta = value if m.group("inc") else -value
            anchor = m.end("dc") if m.group("dc") else m.end("dn")
            break
    new_anchor: int | None = None
    for m in _NEW_RE.finditer(scope_f):
        value = _amount(m, "b", scope_f)
        if value is not None:
            new = value
            new_anchor = m.end("bc") if m.group("bc") else m.end("bn")
            break
    if delta is None and new is None:
        return _Money(None, None, None, None)
    pos = anchor if anchor is not None else new_anchor
    assert pos is not None  # noqa: S101
    basis = _basis(scope_f, pos)
    lo = max(pos - 30, 0)
    currency = detect_currency(scope_o[lo : pos + 30]) or (
        "DZD" if _DINAR.search(scope_f[lo : pos + 30]) else None
    )
    if currency is None:
        currency = detect_currency(scope_o) or ("DZD" if _DINAR.search(scope_f) else None)
    return _Money(delta, new, basis, currency)


def _basis(scope_f: str, pos: int) -> Literal["HT", "TTC"] | None:
    near = _BASIS.search(scope_f[pos : pos + 35])
    found = (
        near
        if near is not None and re.match(r"^[\s(,]*$", scope_f[pos : pos + near.start()])
        else None
    )
    found = found or _BASIS.search(scope_f)
    if found is None:
        return None
    return "HT" if found.group("ht") else "TTC"


@dataclass(frozen=True, slots=True)
class _Delay:
    delta: Decimal | None
    new: Decimal | None
    approx: bool
    deduced: bool


def _duration_segment(seg: str) -> tuple[Decimal, bool, bool] | None:
    """(jours, approximatif, nombre en lettres) pour un segment « 45 jours », « trois mois »."""
    unit = _UNIT_RE.search(seg)
    if unit is None:
        return None
    cut = seg[: unit.end()]
    if _NOT_DURATION.search(cut):
        return None
    parsed = parse_duration(cut)
    if parsed is None:
        return None
    number, name = parsed
    days = number * _DAYS_PER_UNIT[name]
    return days, name in ("mois", "ans"), re.search(r"\d", cut) is None


def _delay(scope_f: str) -> _Delay:
    delta: Decimal | None = None
    new: Decimal | None = None
    approx = False
    deduced = False
    for m in _DUR_DELTA_RE.finditer(scope_f):
        parsed = _duration_segment(m.group("seg"))
        if parsed is not None:
            days, approx_d, words = parsed
            delta = days if m.group("up") else -days
            approx, deduced = approx or approx_d, deduced or words
            break
    for m in _DUR_NEW_RE.finditer(scope_f):
        parsed = _duration_segment(m.group("seg"))
        if parsed is not None:
            days, approx_d, words = parsed
            new = days
            approx, deduced = approx or approx_d, deduced or words
            break
    return _Delay(delta, new, approx, deduced)


# --------------------------------------------------------------------------- article


_CHANGE_TYPES: dict[str, ChangeType] = {
    "delete": "deleted",
    "add": "added",
    "modify": "modified",
}


def _classify_sentence(fs: str) -> tuple[str, re.Match[str]] | None:
    best: tuple[str, re.Match[str]] | None = None
    for kind, rx in (("delete", _DELETE_RE), ("add", _ADD_RE), ("modify", _MOD_RE)):
        m = rx.search(fs)
        if m is not None and (best is None or m.start() < best[1].start()):
            best = (kind, m)
    if best is not None and best[0] == "add" and not _ARTICLE_WORD.search(fs):
        best = ("modify", best[1])
    return best


def _topic(title_f: str, sentence_f: str, *, has_amount: bool, has_delay: bool) -> Topic:
    for text in (title_f, sentence_f):
        for topic, rx in _TOPIC_RULES:
            if rx.search(text):
                return topic
    if has_amount:
        return "amount"
    if has_delay:
        return "duration"
    return "other"


def _target(kind: str, title_f: str, hits: list[tuple[str, re.Match[str]]]) -> str | None:
    """N° d'article du marché visé par la modification (et non un simple renvoi)."""
    if kind == "add":
        for text in [fs for fs, _vm in hits] + [title_f]:
            m = _NEW_ART_REF.search(text)
            if m is not None:
                return _norm_ref(m.group("n"))
    for m in _ART_REF.finditer(title_f):
        if not _OWN_REF.match(title_f[m.end() : m.end() + 40]):
            return _norm_ref(m.group("n"))
    for fs, vm in hits:
        for r in _ART_REF.finditer(fs):
            if _OWN_REF.match(fs[r.end() : r.end() + 40]) or _SUBORDINATE.search(fs[: r.start()]):
                continue
            before = r.end() <= vm.start() and vm.start() - r.end() <= 200
            after = (
                r.start() >= vm.end()
                and r.start() - vm.end() <= 40
                and "," not in fs[vm.end() : r.start()]
            )
            if before or after:
                return _norm_ref(r.group("n"))
    return None


def _analyse(art: _Article) -> ChangeCandidate | None:
    title_f = _fold(art.title)
    if _IGNORED_TITLE.match(title_f.strip()):
        return None
    body = art.body
    folded = _fold(body)
    sents = _sentences(body)
    hit_idx: list[int] = []
    hits: list[tuple[str, re.Match[str]]] = []
    kind = ""
    for i, (s, e) in enumerate(sents):
        fs = folded[s:e]
        if _NEG.search(fs):
            continue
        found = _classify_sentence(fs)
        if found is not None:
            hit_idx.append(i)
            hits.append((fs, found[1]))
            if len(hits) == 1:
                kind = found[0]
    if not hits:
        return None
    change_type = _CHANGE_TYPES[kind]

    # Extrait : la phrase portant la modification (+ phrases de modification contiguës).
    first = hit_idx[0]
    last = first
    while last + 1 in hit_idx:
        last += 1
    start, end = sents[first][0], sents[last][1]
    if end - start > QUOTE_MAX:
        end = start + QUOTE_MAX
        space = body.rfind(" ", start, end)
        end = space if space > start + QUOTE_MAX // 2 else end
    quote = body[start:end].strip()

    scope_f = "\x00".join(folded[sents[i][0] : sents[i][1]] for i in hit_idx)
    scope_o = "\x00".join(body[sents[i][0] : sents[i][1]] for i in hit_idx)
    money = _money(scope_f, scope_o)
    delay = _delay(scope_f)
    target = _target(kind, title_f, hits)
    topic = _topic(
        title_f,
        hits[0][0],
        has_amount=money.delta is not None or money.new is not None,
        has_delay=delay.delta is not None or delay.new is not None,
    )
    has_value = (
        money.delta is not None
        or money.new is not None
        or delay.delta is not None
        or delay.new is not None
        or (change_type != "modified" and target is not None)
    )
    provenance: Literal["explicit", "deduced"] = "deduced" if delay.deduced else "explicit"
    confidence = CONF_EXPLICIT if has_value and provenance == "explicit" else CONF_WEAK
    return ChangeCandidate(
        change_type=change_type,
        topic=topic,
        target_article_ref=target,
        clause_title=art.title,
        after_text=body,
        quote=quote,
        chunk_id=art.chunk_id,
        confidence=confidence,
        provenance=provenance,
        amount_delta=money.delta,
        new_amount=money.new,
        amount_basis=money.basis,
        currency=money.currency,
        duration_delta_days=delay.delta,
        new_duration_days=delay.new,
        duration_approx=delay.approx,
    )


# --------------------------------------------------------------------------- en-tête


def _extract_number(chunks: list[ChunkInput], joined: str) -> str | None:
    texts = [chunks[0].document_title] if chunks else []
    texts += [joined[:3000], joined]
    for text in texts:
        folded = _fold(text)
        for m in _NUMBER_RE.finditer(folded):
            if m.group("digits"):
                return str(int(m.group("digits")))
            tokens = m.group("words").split()
            if re.match(r"(?:premier|unique)", tokens[0]):
                return "1"
            for size in range(len(tokens), 0, -1):
                number = parse_number_words(" ".join(tokens[:size]))
                if number is not None:
                    return str(number)
    for text in texts:
        suffix = re.search(r"-av(\d+)\b", _fold(text))
        if suffix is not None:
            return str(int(suffix.group(1)))
    return None


def _find_base(chunks: list[ChunkInput]) -> tuple[str | None, str | None, uuid.UUID | None]:
    """(référence, extrait exact, passage) du marché modifié : 1re mention en position de cible."""
    for rx in (_BASE_PRIMARY, _BASE_GENERIC):
        for chunk in chunks:
            folded = _fold(chunk.content)
            for m in rx.finditer(folded):
                ref = chunk.content[m.start("ref") : m.end("ref")].rstrip(".-/_")
                if not any(ch.isdigit() for ch in ref):
                    continue
                quote = chunk.content[m.start() : m.start("ref") + len(ref)]
                return ref, quote, chunk.chunk_id
    return None, None, None


def _first_date(text: str) -> date | None:
    return parse_fr_date(text)


def _signed_date(joined_f: str) -> date | None:
    m = _SIGNED_AVENANT.search(joined_f)
    if m is not None:
        return _first_date(m.group("d"))
    fait = list(_SIGNED_FAIT.finditer(joined_f))
    if fait:
        return _first_date(fait[-1].group("d"))
    for g in _SIGNED_GENERIC.finditer(joined_f):
        if not _PRIOR_CONTRACT.search(joined_f[max(g.start() - 80, 0) : g.start()]):
            return _first_date(g.group("d"))
    return None


def _effective(joined_o: str, joined_f: str) -> tuple[date | None, str | None]:
    m = _EFFECT_DATE.search(joined_f)
    if m is not None:
        parsed = _first_date(m.group("d"))
        if parsed is not None:
            return parsed, None
    rule = _EFFECT_RULE.search(joined_f)
    if rule is not None:
        return None, re.sub(r"\s+", " ", joined_o[rule.start() : rule.end()])
    return None, None


def parse_amendment(chunks: list[ChunkInput]) -> AmendmentInfo:
    """Analyse un avenant : numéro, marché modifié, dates et modifications proposées.

    Les modifications sont des *candidats* : rien n'est appliqué sans validation humaine.
    Chaque ``quote`` est une sous-chaîne exacte du passage ``chunk_id`` correspondant.
    """
    joined = "\n".join(c.content for c in chunks)
    joined_f = _fold(joined)
    base_ref, base_quote, base_chunk = _find_base(chunks)
    effective_date, effective_rule = _effective(joined, joined_f)
    changes: list[ChangeCandidate] = []
    seen: set[str] = set()
    for art in _segment(chunks):
        change = _analyse(art)
        if change is not None and change.quote not in seen:
            seen.add(change.quote)
            changes.append(change)
    return AmendmentInfo(
        number=_extract_number(chunks, joined),
        base_reference=base_ref,
        base_reference_quote=base_quote,
        base_reference_chunk_id=base_chunk,
        signed_date=_signed_date(joined_f),
        effective_date=effective_date,
        effective_rule=effective_rule,
        changes=changes,
    )

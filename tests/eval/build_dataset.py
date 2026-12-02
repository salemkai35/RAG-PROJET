"""Construction déterministe du jeu de questions d'évaluation à partir de la vérité terrain."""

from __future__ import annotations

import re
import unicodedata

from contract_rag.evaluation.dataset import EvalDataset, EvalQuestion
from tests.fixtures.fake_contracts import ArticleSpec, ContractSpec, fr_amount

MAX_DOCS = 15

# titre d'article -> (modèles de question, motif de la valeur attendue)
_TOPICS: dict[str, tuple[tuple[str, ...], str | None]] = {
    "Pénalités de retard": (
        (
            "À quel pourcentage du montant les pénalités de retard sont-elles plafonnées "
            "dans le marché {n} ?",
            "Quel est le plafond cumulé des pénalités en cas de retard sur le marché {n} ?",
        ),
        r"\d+ %",
    ),
    "Retenue de garantie": (
        (
            "Quel taux de retenue de garantie est opéré sur les acomptes du marché {n} ?",
            "Quelle part de chaque acompte est retenue en garantie dans le marché {n} ?",
        ),
        r"\d+ %",
    ),
    "Caution de bonne exécution": (
        (
            "Quel pourcentage du montant l'entrepreneur doit-il fournir en caution de bonne "
            "exécution pour le marché {n} ?",
            "Quelle est la valeur de la garantie bancaire de bonne exécution exigée par le "
            "marché {n} ?",
        ),
        r"\d+ %",
    ),
    "Modalités de paiement": (
        (
            "Sous quel délai les situations de travaux sont-elles réglées dans le marché {n} ?",
            "Combien de jours après réception de la facture le paiement est-il dû au titre "
            "du marché {n} ?",
        ),
        r"\((\d+)\) jours",
    ),
    "Révision des prix": (
        (
            "Les prix du marché {n} sont-ils révisables, et selon quelle formule ?",
            "Comment s'effectue la révision des prix pour le marché {n} ?",
        ),
        None,
    ),
    "Avance forfaitaire": (
        (
            "Quel est le taux de l'avance forfaitaire accordée dans le marché {n} ?",
            "De quel pourcentage du marché {n} l'entrepreneur peut-il bénéficier en avance ?",
        ),
        r"\d+ %",
    ),
    "Réception provisoire et définitive": (
        (
            "Dans quel délai la commission de réception se rend-elle sur le chantier pour le "
            "marché {n} ?",
            "Combien de jours la commission de réception met-elle à intervenir après "
            "l'avis d'achèvement du marché {n} ?",
        ),
        r"\((\d+)\) jours",
    ),
    "Résiliation": (
        (
            "Après combien de jours de mise en demeure le marché {n} peut-il être résilié ?",
            "Dans quels cas le maître d'ouvrage peut-il résilier le marché {n} ?",
        ),
        r"\((\d+)\) jours",
    ),
    "Assurances": (
        (
            "Quelles assurances l'entrepreneur doit-il justifier avant le démarrage du "
            "marché {n} ?",
            "Quelles garanties d'assurance sont exigées de l'entrepreneur pour le marché {n} ?",
        ),
        None,
    ),
    "Décompte général et définitif": (
        (
            "Dans quel délai le décompte général et définitif est-il établi pour le marché {n} ?",
            "Combien de jours l'entrepreneur a-t-il pour produire le décompte final du "
            "marché {n} ?",
        ),
        r"\((\d+)\) jours",
    ),
}

_DELAI = (
    "Quel est le délai d'exécution des travaux du marché {n} ?",
    "En combien de jours calendaires les travaux du marché {n} doivent-ils être achevés ?",
    "Dans quel délai l'entrepreneur doit-il réaliser le marché {n} ?",
)
_MONTANT = (
    "Quel est le montant hors taxes du marché {n} ?",
    "À quelle somme HT s'élève le marché {n} ?",
    "Quel prix a été convenu, hors taxes, pour le marché {n} ?",
)

_MISSING_NUMBERS = (
    "IAP-EP-2019-901",
    "IAP-EP-2021-455",
    "IAP-EP-2026-777",
    "IAP-EP-2022-318",
)
_MISSING_TEMPLATES = (
    "Quel est le délai d'exécution du marché {n} ?",
    "Quel est le montant hors taxes du marché {n} ?",
    "Quelles pénalités de retard sont prévues par le marché {n} ?",
    "Quelle entreprise a signé le marché {n} ?",
)

# clause absente : (formulation, mots-clés dont aucun ne doit figurer dans le corpus)
_ABSENT_CLAUSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Que prévoit la clause de confidentialité des données personnelles du marché {n} ?",
        ("confidentialit", "donnees personnelles"),
    ),
    (
        "Le marché {n} contient-il une clause d'arbitrage international auprès de la CCI ?",
        ("arbitrage", "cci"),
    ),
    (
        "Quelle est la durée de la clause de non-concurrence imposée à l'entrepreneur du "
        "marché {n} ?",
        ("non-concurrence", "non concurrence"),
    ),
    (
        "Une prime d'achèvement anticipé est-elle prévue dans le marché {n} ?",
        ("prime", "bonus"),
    ),
    (
        "Quelles sont les exigences de performance énergétique fixées par le marché {n} ?",
        ("energetique",),
    ),
    (
        "À qui appartient la propriété intellectuelle des plans dans le marché {n} ?",
        ("propriete intellectuelle",),
    ),
    (
        "Quel taux de change s'applique aux paiements en devises du marché {n} ?",
        ("taux de change", "devises"),
    ),
)

_OUT_OF_CORPUS = (
    "Quel est le cours du dollar américain face au dinar aujourd'hui ?",
    "Qui est l'actuel directeur général de l'IAP ?",
    "Quelle est la météo prévue demain sur le chantier de Sidi Merouane ?",
    "Quel est le chiffre d'affaires de l'IAP pour l'exercice 2025 ?",
    "Quelle est la procédure de recrutement des ingénieurs au sein de l'IAP ?",
)


def _fold(text: str) -> str:
    """Minuscules sans accents (pour la recherche de mots-clés)."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _corpus_text(specs: list[ContractSpec]) -> str:
    parts: list[str] = []
    for s in specs:
        parts += [s.title, *s.preamble, *s.closing]
        for a in s.articles:
            parts += [a.heading_line, *a.paragraphs]
    return _fold("\n".join(parts))


def _find_article(spec: ContractSpec, title: str) -> ArticleSpec | None:
    """Article de ce titre, hors articles scannés (leur texte n'est pas natif)."""
    for art in spec.articles:
        if art.title == title and art.number not in spec.scanned_article_numbers:
            return art
    return None


def _extract(art: ArticleSpec, pattern: str | None) -> list[str]:
    if pattern is None:
        return []
    found = re.search(pattern, " ".join(art.paragraphs))
    if found is None:
        return []
    return [found.group(1) if found.groups() else found.group(0)]


def _selected_docs(specs: list[ContractSpec]) -> list[ContractSpec]:
    """Documents retenus : avenants d'abord, puis contrats dans l'ordre du corpus."""
    eligible = [s for s in specs if s.duplicate_of is None]
    ordered = [s for s in eligible if s.kind == "avenant"] + [
        s for s in eligible if s.kind != "avenant"
    ]
    return ordered[:MAX_DOCS]


class _Builder:
    def __init__(self) -> None:
        self.questions: list[EvalQuestion] = []

    def add(
        self,
        question: str,
        *,
        category: str,
        spec: ContractSpec | None = None,
        articles: list[str] | None = None,
        values: list[str] | None = None,
    ) -> None:
        self.questions.append(
            EvalQuestion(
                id=f"q{len(self.questions) + 1:03d}",
                question=question,
                answerable=spec is not None,
                expected_filename=spec.filename if spec else None,
                expected_articles=articles or [],
                expected_values=values or [],
                category=category,
            )
        )


def _answerable_questions(b: _Builder, spec: ContractSpec, idx: int) -> None:
    n = spec.number
    if spec.kind == "avenant":
        _avenant_questions(b, spec, idx)
        return
    art = _find_article(spec, "Délai d'exécution")
    if art is not None:
        b.add(
            _DELAI[idx % len(_DELAI)].format(n=n),
            category="delai",
            spec=spec,
            articles=[art.number],
            values=[str(spec.duration_days)],
        )
    art = _find_article(spec, "Montant du marché")
    if art is not None:
        b.add(
            _MONTANT[idx % len(_MONTANT)].format(n=n),
            category="montant",
            spec=spec,
            articles=[art.number],
            values=[fr_amount(spec.amount_ht, "")],
        )
    titles = list(_TOPICS)
    for offset in range(len(titles)):
        title = titles[(idx + offset) % len(titles)]
        art = _find_article(spec, title)
        if art is None:
            continue
        templates, pattern = _TOPICS[title]
        b.add(
            templates[idx % len(templates)].format(n=n),
            category="clause",
            spec=spec,
            articles=[art.number],
            values=_extract(art, pattern),
        )
        break


def _avenant_questions(b: _Builder, spec: ContractSpec, idx: int) -> None:
    n = spec.number
    art = _find_article(spec, "Délai d'exécution")
    if art is not None:
        b.add(
            f"De combien de jours le délai d'exécution est-il prolongé par l'avenant {n} ?",
            category="delai",
            spec=spec,
            articles=[art.number],
            values=[str(spec.duration_days)],
        )
    art = _find_article(spec, "Incidence financière")
    if art is not None:
        b.add(
            f"Quel est le montant de la plus-value hors taxes apportée par l'avenant {n} ?",
            category="montant",
            spec=spec,
            articles=[art.number],
            values=[fr_amount(spec.amount_ht, "")],
        )
    art = _find_article(spec, "Objet de l'avenant")
    if art is not None and spec.base_contract_number:
        b.add(
            f"Quel marché est modifié par l'avenant {n} ?",
            category="clause",
            spec=spec,
            articles=[art.number],
            values=[spec.base_contract_number],
        )


def _unanswerable_questions(b: _Builder, specs: list[ContractSpec]) -> None:
    existing = {s.number for s in specs}
    text = _corpus_text(specs)
    missing = [m for m in _MISSING_NUMBERS if m not in existing]
    for i, number in enumerate(missing):
        b.add(
            _MISSING_TEMPLATES[i % len(_MISSING_TEMPLATES)].format(n=number),
            category="marche_inexistant",
        )
    bases = [s for s in specs if s.kind != "avenant" and s.duplicate_of is None]
    absent = [
        (q, kw)
        for q, kw in _ABSENT_CLAUSES
        if not any(re.search(r"\b" + re.escape(k), text) for k in kw)
    ]
    for i, (template, _kw) in enumerate(absent):
        b.add(template.format(n=bases[(2 * i) % len(bases)].number), category="clause_absente")
    for question in _OUT_OF_CORPUS:
        b.add(question, category="hors_corpus")


def build_dataset(specs: list[ContractSpec]) -> EvalDataset:
    """Construit le jeu de questions (déterministe) depuis la vérité terrain du corpus."""
    b = _Builder()
    for idx, spec in enumerate(_selected_docs(specs)):
        _answerable_questions(b, spec, idx)
    _unanswerable_questions(b, specs)
    return EvalDataset(version="1", questions=b.questions)

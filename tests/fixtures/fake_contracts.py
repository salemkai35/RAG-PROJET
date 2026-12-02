"""Générateur de contrats de construction FICTIFS (en français) pour les tests.

Toutes les données (entreprises, personnes, lieux, numéros) sont inventées.
La génération est déterministe : même ``seed`` et même ``n`` donnent des fichiers
identiques octet pour octet (métadonnées PDF/DOCX figées).

Le corpus produit (pour ``n = 20``) contient :

* 11 PDF numériques (dont 1 doublon exact d'un autre fichier) ;
* 6 DOCX (dont 1 avec un tableau « bordereau des prix ») ;
* 2 avenants (1 PDF, 1 DOCX) rattachés à des contrats du corpus ;
* 1 PDF dont une page est une image sans texte natif (« page scannée »).
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import random
import shutil
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph as DocxParagraph
from PIL import Image as PilImage
from PIL import ImageDraw, ImageFont
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas
from reportlab.platypus import Flowable, PageBreak, SimpleDocTemplate, Spacer
from reportlab.platypus import Image as RlImage
from reportlab.platypus import Paragraph as RlParagraph

Format = Literal["pdf", "docx"]
Kind = Literal["contrat", "avenant", "bordereau"]

_CENT = Decimal("0.01")
_FIXED_DT = datetime(2025, 1, 1, 0, 0, 0)
_ZIP_DT = (2025, 1, 1, 0, 0, 0)
_OWNER = "l'IAP, Département Études et Projets"
_MONTHS = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)


# --------------------------------------------------------------------------- #
# Vérité terrain
# --------------------------------------------------------------------------- #
@dataclass
class ArticleSpec:
    """Un article tel qu'écrit dans le document (vérité terrain).

    ``number`` est normalisé (« 1 », « 12 », « 12.3 ») ; ``heading_line`` est la
    ligne de titre exacte ; ``chapter`` est la ligne de chapitre qui précède
    éventuellement l'article.
    """

    number: str
    heading_line: str
    title: str
    paragraphs: list[str]
    chapter: str | None = None


@dataclass
class BordereauRow:
    """Ligne du bordereau des prix (``amount`` = ``quantity`` × ``unit_price``)."""

    number: str
    designation: str
    unit: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


@dataclass
class ContractSpec:
    """Vérité terrain d'un document généré (écrite dans ``manifest.json``)."""

    filename: str
    format: Format
    kind: Kind
    number: str
    title: str
    company: str
    amount_ht: Decimal
    currency: str
    duration_days: int
    articles: list[ArticleSpec]
    scanned_pages: list[int] = field(default_factory=list)
    base_contract_number: str | None = None
    sha256: str = ""
    preamble: list[str] = field(default_factory=list)
    closing: list[str] = field(default_factory=list)
    date_signed: str = ""
    page_count: int | None = None
    duplicate_of: str | None = None
    scanned_article_numbers: list[str] = field(default_factory=list)
    bordereau: list[BordereauRow] = field(default_factory=list)
    bordereau_after: str | None = None


# --------------------------------------------------------------------------- #
# Formatage français
# --------------------------------------------------------------------------- #
def fr_amount(value: Decimal, unit: str = "DA") -> str:
    """Formate un montant à la française : ``12 345 678,90 DA``."""
    q = value.quantize(_CENT, ROUND_HALF_UP)
    text = f"{q:,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} {unit}" if unit else text


def fr_date(d: date) -> str:
    """Formate une date : ``1er mars 2025`` / ``12 mars 2025``."""
    day = "1er" if d.day == 1 else str(d.day)
    return f"{day} {_MONTHS[d.month - 1]} {d.year}"


def _money(value: Decimal) -> Decimal:
    return value.quantize(_CENT, ROUND_HALF_UP)


def _pct(value: Decimal, ratio: str) -> Decimal:
    return _money(value * Decimal(ratio))


# --------------------------------------------------------------------------- #
# Données inventées
# --------------------------------------------------------------------------- #
_SITES = (
    "Oued Zerrane",
    "Tamda Haute",
    "Ouled Khedir-Nord",
    "Sidi Merouane",
    "Aïn Tamsalt",
    "Bordj Ighil",
    "Djebel Ouarda",
    "Tala Nour",
    "El Mansoura-Sud",
    "Haouch Belkadra",
)
_PROJECTS = (
    "Construction d'un bloc administratif R+2 à {site}",
    "Aménagement des voiries et réseaux divers du lotissement de {site}",
    "Réhabilitation du centre de formation de {site}",
    "Réalisation d'un réservoir semi-enterré de 2 000 m³ à {site}",
    "Extension de l'unité de stockage de {site}",
    "Construction de quarante logements de fonction à {site}",
    "Réalisation d'un atelier de maintenance à {site}",
)
_COMPANY_NAMES = (
    "Tamsalt",
    "Zerrane",
    "Ouarsis",
    "Belkadra",
    "Mansour-Nord",
    "Hadjar Nour",
    "El Bayyada",
    "Tizi Ouarda",
    "Amalou",
    "Ighil Nour",
)
_ACTIVITIES = (
    "Bâtiment",
    "Travaux Publics",
    "Génie Civil",
    "Constructions",
    "Hydraulique",
    "Réalisations et Études",
)
_FIRST_M = ("Karim", "Samir", "Nadir", "Yacine", "Lyes", "Rachid", "Amine", "Farid")
_FIRST_F = ("Leïla", "Nadia", "Samia", "Meriem", "Yasmine", "Salima", "Hakima")
_LAST = (
    "Benzerroug",
    "Haddadj",
    "Mekkaoui",
    "Ouerdane",
    "Belhassane",
    "Tamziri",
    "Zeroual",
    "Chaabane",
    "Boukhelifa",
    "Rahmouni",
)
_BORDEREAU_ITEMS: tuple[tuple[str, str], ...] = (
    ("Installation et repli de chantier", "Fft"),
    ("Terrassements généraux en déblai", "m³"),
    ("Béton de propreté dosé à 150 kg/m³", "m³"),
    ("Béton armé en fondations", "m³"),
    ("Béton armé en élévation", "m³"),
    ("Maçonnerie de remplissage en briques creuses", "m²"),
    ("Enduit extérieur au mortier de ciment", "m²"),
    ("Carrelage en grès cérame 40 x 40", "m²"),
    ("Étanchéité multicouche des toitures-terrasses", "m²"),
    ("Fourniture et pose de menuiseries en aluminium", "m²"),
    ("Peinture vinylique sur murs intérieurs", "m²"),
    ("Canalisation PEHD DN 200 en tranchée", "ml"),
    ("Armatures HA pour béton armé", "kg"),
    ("Regard de visite préfabriqué", "u"),
)
# unité -> (quantité min, max, prix unitaire min, max) en DA
_UNIT_RANGES: dict[str, tuple[int, int, int, int]] = {
    "Fft": (1, 1, 1_500_000, 9_000_000),
    "m³": (20, 900, 9_000, 38_000),
    "m²": (100, 4_000, 800, 9_000),
    "ml": (50, 1_500, 2_500, 12_000),
    "kg": (5_000, 80_000, 180, 320),
    "u": (4, 40, 40_000, 250_000),
}


def _person(rng: random.Random) -> str:
    if rng.random() < 0.5:
        return f"M. {rng.choice(_FIRST_M)} {rng.choice(_LAST)}"
    return f"Mme {rng.choice(_FIRST_F)} {rng.choice(_LAST)}"


def _company(rng: random.Random) -> str:
    form = rng.choice(("SARL", "EURL", "SPA"))
    return f"{form} {rng.choice(_COMPANY_NAMES)} {rng.choice(_ACTIVITIES)}"


def _rand_date(rng: random.Random, year: int) -> date:
    return date(year, rng.randint(1, 12), rng.randint(1, 28))


# --------------------------------------------------------------------------- #
# Contexte de rédaction et rédaction des articles
# --------------------------------------------------------------------------- #
@dataclass
class _Ctx:
    """Contexte partagé par les rédacteurs d'articles."""

    rng: random.Random
    number: str
    company: str
    project: str
    site: str
    amount: Decimal
    duration: int
    start: date
    signed: date
    refs: dict[str, str] = field(default_factory=dict)

    def art(self, key: str, what: str) -> str:
        """Renvoi interne : « l'article 7 » ou, à défaut, une clause décrite par ``what``."""
        n = self.refs.get(key)
        return f"l'article {n}" if n else f"la clause relative {what}"

    def trap(self) -> list[str]:
        """Paragraphe débutant par « Article N » mais qui n'est PAS un titre."""
        a, b = self.refs.get("montant"), self.refs.get("delai")
        if a is None or b is None or self.rng.random() < 0.4:
            return []
        return [
            f"Article {a} du présent contrat demeure applicable, sans préjudice des "
            f"stipulations de l'article {b}, pendant toute la durée du marché."
        ]


Builder = Callable[[_Ctx, bool], list[str]]


def _tech_clauses(c: _Ctx) -> list[str]:
    """Seize clauses génériques d'exécution (servent à produire des articles longs)."""
    pen = c.art("penalites", "aux pénalités de retard")
    delai = c.art("delai", "au délai d'exécution")
    return [
        "L'entrepreneur exécute les travaux conformément aux règles de l'art, aux plans "
        "d'exécution visés par le bureau de contrôle technique et aux prescriptions du cahier "
        "des clauses techniques. Il demeure seul responsable de ses méthodes d'exécution, des "
        "moyens mis en place et de la qualité des matériaux, même après leur agrément par le "
        "maître d'ouvrage ou par son représentant sur le chantier.",
        f"L'entrepreneur établit, dans les quinze (15) jours suivant la notification de l'ordre "
        f"de service de démarrage, un planning détaillé des travaux compatible avec {delai}. "
        f"Ce planning est actualisé chaque mois et présenté en réunion de chantier ; tout "
        f"décalage prévisible est signalé sans délai, faute de quoi {pen} s'applique de plein "
        f"droit.",
        "L'entrepreneur affecte au chantier un conducteur de travaux permanent, titulaire d'un "
        "diplôme d'ingénieur ou d'une qualification équivalente et justifiant d'au moins cinq "
        "(5) années d'expérience sur des ouvrages comparables. Tout remplacement de ce "
        "personnel d'encadrement est soumis à l'accord préalable du maître d'ouvrage.",
        "Les matériaux et fournitures sont de premier choix et conformes aux normes en vigueur. "
        "Avant tout approvisionnement, l'entrepreneur soumet à l'agrément du maître d'ouvrage "
        "les fiches techniques, les échantillons et les certificats de conformité. Les "
        "matériaux refusés sont évacués du chantier dans un délai de huit (8) jours.",
        "Les essais et contrôles prévus au cahier des prescriptions spéciales (résistance du "
        "béton, compactage des remblais, étanchéité des réseaux) sont réalisés par un "
        "laboratoire agréé, aux frais de l'entrepreneur. Les procès-verbaux d'essais sont "
        "remis au maître d'ouvrage dans les cinq (5) jours qui suivent leur établissement.",
        "L'entrepreneur prend toutes les mesures d'hygiène et de sécurité nécessaires à la "
        "protection du personnel, des tiers et des ouvrages voisins. Il établit un plan "
        "particulier de sécurité et de protection de la santé avant l'ouverture du chantier, "
        "assure l'affichage des consignes et déclare sans délai tout accident survenu.",
        "Le chantier est clôturé et signalé aux frais de l'entrepreneur. Celui-ci maintient en "
        "permanence les accès, les voies de circulation et les abords en état de propreté, "
        "évacue les déblais et les déchets vers des sites autorisés et remet les lieux en état "
        "à l'achèvement des travaux, y compris les installations provisoires.",
        "Un journal de chantier, coté et paraphé, est tenu quotidiennement par l'entrepreneur. "
        "Il mentionne les effectifs présents, le matériel utilisé, les conditions "
        "météorologiques, les travaux réalisés, les incidents et les instructions reçues. Le "
        "maître d'ouvrage peut le consulter à tout moment et y porter ses observations.",
        "Des réunions de chantier hebdomadaires réunissent le maître d'ouvrage, le bureau de "
        "contrôle, l'entrepreneur et, le cas échéant, ses sous-traitants. Un compte rendu est "
        "établi par le maître d'ouvrage et diffusé dans les quarante-huit (48) heures ; faute "
        "de contestation écrite dans les trois (3) jours, il est réputé accepté.",
        "L'entrepreneur ne peut sous-traiter une partie du marché sans l'agrément préalable et "
        "écrit du maître d'ouvrage, portant sur la nature des prestations et sur l'identité du "
        "sous-traitant. Il reste personnellement responsable de l'exécution de l'ensemble des "
        "prestations et garantit le maître d'ouvrage contre toute réclamation.",
        "Les plans d'exécution sont fournis par l'entrepreneur au moins dix (10) jours avant "
        "le début des travaux concernés. Le maître d'ouvrage dispose de sept (7) jours pour "
        "les viser ou les renvoyer avec observations. Aucun ouvrage ne peut être entrepris "
        "avant l'obtention du visa correspondant.",
        "L'entrepreneur coordonne ses interventions avec celles des autres entreprises "
        "présentes sur le site et avec les concessionnaires de réseaux. Les sujétions "
        "résultant de cette coordination (phasages, accès partagés, interruptions "
        "ponctuelles) sont réputées incluses dans les prix du marché.",
        "Avant la réception, l'entrepreneur remet le dossier des ouvrages exécutés (plans de "
        "récolement, notices de fonctionnement et d'entretien, garanties des équipements, "
        "attestations de conformité) en trois (3) exemplaires papier et un exemplaire "
        "numérique. Cette remise conditionne l'établissement du procès-verbal de réception.",
        "Les ouvrages et les matériaux stockés sur le chantier demeurent sous la garde de "
        "l'entrepreneur jusqu'à la réception provisoire. Les vols, dégradations et "
        "intempéries exceptionnelles sont couverts par l'assurance tous risques chantier, à "
        "l'exclusion de tout recours contre le maître d'ouvrage.",
        "L'entrepreneur respecte la législation sociale en vigueur : déclaration de tous les "
        "salariés, paiement régulier des salaires et des cotisations, respect de la durée du "
        "travail. Il produit sur demande les attestations de mise à jour de ses obligations "
        "fiscales et parafiscales, au plus tard le dernier jour de chaque trimestre.",
        "Toute modification des quantités ou de la consistance des travaux fait l'objet d'un "
        "ordre de service écrit du maître d'ouvrage. Aucun travail supplémentaire n'est "
        "exécuté ni payé sans cet ordre ; au-delà de dix pour cent (10 %) de variation du "
        "montant initial, un avenant est obligatoirement conclu.",
        "L'entrepreneur garantit le maître d'ouvrage contre les vices de conception de ses "
        "propres études, les défauts de fabrication des matériaux et les malfaçons. Il "
        "reprend à ses frais, dans le délai fixé par ordre de service, tout ouvrage jugé "
        "défectueux ou non conforme aux spécifications du marché.",
    ]


def _long_paragraphs(c: _Ctx, minimum: int = 4300) -> list[str]:
    """Tire des clauses au hasard jusqu'à dépasser ``minimum`` caractères."""
    pool = _tech_clauses(c)
    c.rng.shuffle(pool)
    out: list[str] = []
    total = 0
    for clause in pool:
        out.append(clause)
        total += len(clause)
        if total > minimum:
            break
    return out


def _b_objet(c: _Ctx, long: bool) -> list[str]:
    form = c.rng.choice(("à prix forfaitaire", "à prix unitaires", "à prix mixtes"))
    paras = [
        f"Le présent marché a pour objet la réalisation des travaux relatifs au projet "
        f"« {c.project} », conformément aux plans, aux spécifications techniques et au cahier "
        f"des prescriptions spéciales annexés au présent contrat.",
        f"L'entrepreneur s'engage à exécuter l'ensemble des prestations décrites dans les "
        f"pièces visées par {c.art('pieces', 'aux pièces contractuelles')}, ainsi que tous les "
        f"travaux accessoires nécessaires à la parfaite achèvement de l'ouvrage, même s'ils "
        f"ne sont pas expressément mentionnés.",
        f"Le marché est passé {form}. Les travaux sont réalisés sur le site de {c.site}, mis "
        f"à la disposition de l'entrepreneur à la date de l'ordre de service de démarrage.",
    ]
    if long:
        paras.append(
            "La consistance détaillée des travaux et les obligations associées figurent ci-après."
        )
        paras += _long_paragraphs(c)
    return paras


def _b_pieces(c: _Ctx, long: bool) -> list[str]:
    return [
        "Le marché est constitué des pièces contractuelles suivantes, énumérées par ordre de "
        "priorité décroissante : le présent contrat et ses éventuels avenants ; le cahier des "
        "prescriptions spéciales ; le bordereau des prix unitaires et le devis quantitatif et "
        "estimatif ; les plans d'exécution approuvés ; le calendrier d'exécution des "
        "travaux ; le cahier des clauses techniques générales applicables aux travaux de "
        "bâtiment.",
        f"En cas de contradiction entre ces documents, l'ordre de priorité ci-dessus prévaut, "
        f"sans préjudice de {c.art('litiges', 'au règlement des litiges')}. L'entrepreneur "
        f"reconnaît avoir pris connaissance de toutes ces pièces avant la signature du "
        f"contrat, le {fr_date(c.signed)}.",
    ]


def _b_obligations(c: _Ctx, long: bool) -> list[str]:
    if long:
        return [
            f"L'entrepreneur est tenu, pour l'exécution du marché n° {c.number}, aux "
            f"obligations générales et particulières suivantes."
        ] + _long_paragraphs(c)
    pool = _tech_clauses(c)
    c.rng.shuffle(pool)
    return pool[:3]


def _b_montant(c: _Ctx, long: bool) -> list[str]:
    tva = _pct(c.amount, "0.19")
    return [
        f"Le montant du marché est fixé, hors taxes, à la somme de {fr_amount(c.amount)}.",
        f"La taxe sur la valeur ajoutée, au taux de 19 %, s'ajoute à ce montant à hauteur de "
        f"{fr_amount(tva)}, ce qui porte le montant toutes taxes comprises à "
        f"{fr_amount(c.amount + tva)}.",
        f"Ce montant est ferme et non actualisable, sous réserve des dispositions de "
        f"{c.art('revision', 'à la révision des prix')}. Les prix sont réputés établis sur la "
        f"base des conditions économiques du mois de {_MONTHS[c.signed.month - 1]} "
        f"{c.signed.year}.",
    ]


def _b_delai(c: _Ctx, long: bool) -> list[str]:
    months = round(c.duration / 30)
    return [
        f"Le délai d'exécution des travaux est fixé à {c.duration} jours calendaires "
        f"(soit environ {months} mois), à compter de la date de notification de l'ordre de "
        f"service de démarrage, prévue le {fr_date(c.start)}.",
        "Ce délai comprend les jours fériés, les congés légaux et les intempéries "
        "normalement prévisibles. Il ne peut être prolongé que par avenant, à la suite d'un "
        "événement de force majeure dûment constaté ou d'une modification de la consistance "
        "des travaux ordonnée par le maître d'ouvrage.",
        f"Le dépassement du délai donne lieu à l'application des pénalités prévues par "
        f"{c.art('penalites', 'aux pénalités de retard')}.",
    ]


def _b_penalites(c: _Ctx, long: bool) -> list[str]:
    per_day = _money(c.amount / Decimal(1000))
    cap = _pct(c.amount, "0.10")
    return [
        f"En cas de dépassement du délai contractuel fixé par "
        f"{c.art('delai', 'au délai d’exécution')}, l'entrepreneur encourt, sans mise en "
        f"demeure préalable, une pénalité de un millième (1/1000) du montant du marché par "
        f"jour calendaire de retard, soit {fr_amount(per_day)} par jour.",
        f"Le cumul des pénalités est plafonné à dix pour cent (10 %) du montant du marché, "
        f"soit {fr_amount(cap)}. Lorsque ce plafond est atteint, le maître d'ouvrage peut "
        f"résilier le marché conformément à "
        f"{c.art('resiliation', 'à la résiliation du marché')}.",
        "Les pénalités sont déduites d'office des sommes dues à l'entrepreneur, sur le "
        "premier décompte suivant la constatation du retard.",
        *c.trap(),
    ]


def _b_avance(c: _Ctx, long: bool) -> list[str]:
    adv = _pct(c.amount, "0.15")
    return [
        f"Une avance forfaitaire de quinze pour cent (15 %) du montant du marché, soit "
        f"{fr_amount(adv)}, est accordée à l'entrepreneur dans un délai de trente (30) jours "
        f"après la notification de l'ordre de service de démarrage, contre remise d'une "
        f"caution de restitution d'avance d'un montant équivalent.",
        f"L'avance est remboursée par précompte sur chaque situation de travaux, "
        f"proportionnellement à l'avancement, jusqu'à l'atteinte de quatre-vingts pour cent "
        f"(80 %) du montant du marché. La caution est libérée à due concurrence, "
        f"indépendamment de {c.art('caution', 'à la caution de bonne exécution')}.",
    ]


def _b_paiement(c: _Ctx, long: bool) -> list[str]:
    return [
        "Les paiements sont effectués par virement bancaire, sur présentation de situations "
        "mensuelles de travaux établies contradictoirement et visées par le maître d'ouvrage "
        "et le bureau de contrôle.",
        f"Chaque situation est réglée dans un délai de quarante-cinq (45) jours à compter de "
        f"la réception de la facture correspondante, dans la limite du montant fixé par "
        f"{c.art('montant', 'au montant du marché')}, diminué des retenues et pénalités "
        f"éventuelles.",
    ]


def _paiement_subs(c: _Ctx) -> list[tuple[str, list[str]]]:
    return [
        (
            "Acomptes mensuels",
            [
                "Un acompte est versé chaque mois sur la base de la situation de travaux "
                "approuvée. Il correspond à la valeur des travaux exécutés depuis la "
                "situation précédente, calculée aux prix du bordereau.",
            ],
        ),
        (
            "Décompte général et définitif",
            [
                f"Le décompte général et définitif est établi par l'entrepreneur dans les "
                f"soixante (60) jours suivant la réception définitive prévue par "
                f"{c.art('reception', 'à la réception des travaux')}, et arrêté par le "
                f"maître d'ouvrage dans un délai équivalent.",
            ],
        ),
    ]


def _b_revision(c: _Ctx, long: bool) -> list[str]:
    return [
        "Les prix du marché sont révisables, à partir du treizième mois suivant la date de "
        "notification de l'ordre de service de démarrage, selon la formule "
        "P = P0 × (0,15 + 0,85 × I / I0), dans laquelle P0 est le prix initial, I l'indice "
        "du mois de la situation et I0 l'indice du mois de référence.",
        f"Le coefficient de révision est arrondi à trois décimales. Il s'applique aux seuls "
        f"travaux exécutés dans le délai contractuel prévu par "
        f"{c.art('delai', 'au délai d’exécution')}.",
    ]


def _b_retenue(c: _Ctx, long: bool) -> list[str]:
    ret = _pct(c.amount, "0.05")
    return [
        f"Il est opéré sur chaque acompte une retenue de garantie de cinq pour cent (5 %), "
        f"dont le cumul ne peut excéder {fr_amount(ret)}.",
        "La retenue est restituée dans le mois qui suit la réception définitive, après "
        "levée de toutes les réserves. Elle peut être remplacée, à la demande de "
        "l'entrepreneur, par une caution bancaire de même montant.",
    ]


def _b_caution(c: _Ctx, long: bool) -> list[str]:
    pct = c.rng.choice(("0.05", "0.10"))
    label = "cinq pour cent (5 %)" if pct == "0.05" else "dix pour cent (10 %)"
    return [
        f"L'entrepreneur remet au maître d'ouvrage, au plus tard le "
        f"{fr_date(c.signed + timedelta(days=30))}, une caution de bonne exécution égale à "
        f"{label} du montant du marché, soit {fr_amount(_pct(c.amount, pct))}, délivrée par "
        f"un établissement bancaire agréé.",
        "Cette caution est libérée dans le mois suivant la réception provisoire, sous "
        "réserve de la levée des réserves éventuelles.",
    ]


def _b_assurances(c: _Ctx, long: bool) -> list[str]:
    return [
        "Avant le démarrage des travaux, l'entrepreneur justifie auprès du maître d'ouvrage "
        "de la souscription d'une assurance tous risques chantier, d'une assurance de "
        "responsabilité civile professionnelle et de la garantie décennale prévue par la "
        "réglementation. Les attestations en cours de validité sont jointes au dossier "
        "d'exécution.",
    ]


def _b_reception(c: _Ctx, long: bool) -> list[str]:
    return [
        "À l'achèvement des travaux, l'entrepreneur en avise le maître d'ouvrage par écrit. "
        "Une commission de réception se rend sur le chantier dans un délai de quinze (15) "
        "jours et dresse un procès-verbal de réception provisoire, assorti le cas échéant "
        "de réserves.",
        f"La réception définitive est prononcée à l'expiration d'un délai de garantie d'un "
        f"(1) an à compter de la réception provisoire, après levée des réserves et "
        f"restitution de la retenue visée par "
        f"{c.art('retenue', 'à la retenue de garantie')}.",
    ]


def _b_resiliation(c: _Ctx, long: bool) -> list[str]:
    return [
        "Le maître d'ouvrage peut résilier de plein droit le marché, après une mise en "
        "demeure restée sans effet pendant quinze (15) jours, notamment en cas d'abandon du "
        "chantier, de cession ou de sous-traitance non autorisée, de faute grave ou de "
        "dépassement du plafond des pénalités.",
        f"La résiliation intervient aux torts de l'entrepreneur, sans préjudice de "
        f"l'application de {c.art('penalites', 'aux pénalités de retard')} et de la saisie "
        f"des cautions. Elle ne donne lieu à aucune indemnité au profit de l'entrepreneur.",
        *c.trap(),
    ]


def _b_litiges(c: _Ctx, long: bool) -> list[str]:
    return [
        "Les parties s'efforcent de régler à l'amiable tout différend né de l'interprétation "
        "ou de l'exécution du marché. À cette fin, la partie la plus diligente saisit "
        "l'autre par lettre recommandée ; un procès-verbal de conciliation est dressé dans "
        "un délai de trente (30) jours.",
        "À défaut d'accord amiable, le litige est porté devant la juridiction compétente du "
        "siège du maître d'ouvrage, selon la réglementation applicable aux marchés de "
        "travaux en vigueur.",
    ]


def _b_vigueur(c: _Ctx, long: bool) -> list[str]:
    return [
        f"Le présent contrat, signé le {fr_date(c.signed)} en trois (3) exemplaires "
        f"originaux, entre en vigueur à compter de sa notification à l'entrepreneur. Les "
        f"délais courent à partir de l'ordre de service de démarrage prévu le "
        f"{fr_date(c.start)}.",
    ]


_CATALOGUE: dict[str, tuple[str, Builder]] = {
    "objet": ("Objet du marché", _b_objet),
    "pieces": ("Pièces contractuelles", _b_pieces),
    "obligations": ("Obligations de l'entrepreneur", _b_obligations),
    "montant": ("Montant du marché", _b_montant),
    "delai": ("Délai d'exécution", _b_delai),
    "penalites": ("Pénalités de retard", _b_penalites),
    "avance": ("Avance forfaitaire", _b_avance),
    "paiement": ("Modalités de paiement", _b_paiement),
    "revision": ("Révision des prix", _b_revision),
    "retenue": ("Retenue de garantie", _b_retenue),
    "caution": ("Caution de bonne exécution", _b_caution),
    "assurances": ("Assurances", _b_assurances),
    "reception": ("Réception provisoire et définitive", _b_reception),
    "resiliation": ("Résiliation", _b_resiliation),
    "litiges": ("Litiges", _b_litiges),
    "vigueur": ("Entrée en vigueur", _b_vigueur),
}
_REQUIRED = ("objet", "pieces", "montant", "delai", "penalites", "paiement", "litiges", "vigueur")
_ROMAN = ("I", "II", "III")
_CHAPTER_NAMES = ("DISPOSITIONS GÉNÉRALES", "CONDITIONS FINANCIÈRES", "EXÉCUTION ET RÉCEPTION")
_STYLES = ("dash", "colon", "premier", "art")


def _heading(style: str, number: str, title: str) -> str:
    """Ligne de titre d'article selon le style du document."""
    if style == "colon":
        return f"Article {number} : {title}"
    if style == "premier":
        label = "PREMIER" if number == "1" else number
        return f"ARTICLE {label} – {title.upper()}"
    if style == "art":
        return f"Art. {number} - {title}"
    return f"ARTICLE {number} – {title}"


def _assemble(
    c: _Ctx,
    entries: list[tuple[str, str, Builder]],
    *,
    style: str,
    chapters: bool,
    subarticles: bool,
    long_keys: set[str],
) -> list[ArticleSpec]:
    """Numérote les articles, résout les renvois internes puis rédige chaque article."""
    c.refs = {key: str(i + 1) for i, (key, _t, _b) in enumerate(entries)}
    chap_at: dict[str, str] = {}
    if chapters:
        keys = [k for k, _t, _b in entries]
        marks = [keys[0]]
        marks.append("montant" if "montant" in keys and keys[0] != "montant" else keys[1])
        if "reception" in keys and c.rng.random() < 0.5:
            marks.append("reception")
        sep = c.rng.choice((" – ", " : "))
        for i, key in enumerate(marks):
            chap_at[key] = f"CHAPITRE {_ROMAN[i]}{sep}{_CHAPTER_NAMES[i]}"
    out: list[ArticleSpec] = []
    for i, (key, title, builder) in enumerate(entries):
        num = str(i + 1)
        out.append(
            ArticleSpec(
                number=num,
                heading_line=_heading(style, num, title),
                title=title,
                paragraphs=builder(c, key in long_keys),
                chapter=chap_at.get(key),
            )
        )
        if subarticles and key == "paiement":
            for j, (sub_title, sub_paras) in enumerate(_paiement_subs(c), start=1):
                sub_num = f"{num}.{j}"
                out.append(
                    ArticleSpec(sub_num, _heading(style, sub_num, sub_title), sub_title, sub_paras)
                )
    return out


# --------------------------------------------------------------------------- #
# Construction des spécifications
# --------------------------------------------------------------------------- #
def _parties(rng: random.Random, company: str) -> list[str]:
    yy = rng.randint(10, 24)
    rc = f"{yy}/00-{rng.randint(1_000_000, 9_999_999)} B {yy}"
    nif = f"{rng.randint(10**14, 10**15 - 1)}"
    capital = fr_amount(Decimal(rng.choice((1, 5, 10, 20, 50)) * 1_000_000))
    return [
        "Entre les soussignés :",
        f"{_OWNER.capitalize()}, établissement fictif dont le siège est situé au lotissement "
        f"{rng.choice(_SITES)}, n° {rng.randint(2, 90)}, représenté par {_person(rng)}, en "
        f"qualité de Directeur du Département Études et Projets, ci-après dénommé « le "
        f"Maître d'ouvrage » ;",
        "D'une part,",
        "Et :",
        f"{company}, au capital de {capital}, immatriculée au registre du commerce sous le "
        f"n° {rc}, numéro d'identification fiscale {nif}, dont le siège est situé à "
        f"{rng.choice(_SITES)}, représentée par {_person(rng)}, en qualité de gérant, "
        f"ci-après dénommée « l'Entrepreneur » ;",
        "D'autre part,",
    ]


def _bordereau_rows(rng: random.Random) -> list[BordereauRow]:
    items = rng.sample(_BORDEREAU_ITEMS, rng.randint(8, 12))
    rows: list[BordereauRow] = []
    for i, (designation, unit) in enumerate(items, start=1):
        qmin, qmax, pmin, pmax = _UNIT_RANGES[unit]
        qty = Decimal(rng.randint(qmin, qmax)).quantize(_CENT)
        price = (Decimal(rng.randint(pmin * 100, pmax * 100)) / 100).quantize(_CENT)
        rows.append(BordereauRow(str(i), designation, unit, qty, price, _money(qty * price)))
    return rows


def _make_contract(
    rng: random.Random,
    *,
    role: str,
    seq: int,
    idx: int,
    subarticles: bool,
) -> ContractSpec:
    """Construit un contrat (rôle : pdf, docx, bordereau ou scan)."""
    year = rng.choice((2023, 2024, 2025))
    number = f"IAP-EP-{year}-{seq:03d}"
    site = rng.choice(_SITES)
    project = rng.choice(_PROJECTS).format(site=site)
    company = _company(rng)
    duration = rng.choice((90, 120, 150, 180, 210, 240, 300, 360, 450, 540, 720))
    signed = _rand_date(rng, year)
    start = signed + timedelta(days=rng.randint(10, 45))
    rows = _bordereau_rows(rng) if role == "bordereau" else []
    amount = (
        sum((r.amount for r in rows), Decimal("0.00"))
        if rows
        else _money(Decimal(rng.randint(8_000_000_00, 900_000_000_00)) / 100)
    )
    ctx = _Ctx(rng, number, company, project, site, amount, duration, start, signed)
    k = rng.randint(8, 15)
    keys = list(_REQUIRED)
    if k > 8:
        keys.append("obligations")
    rest = [x for x in _CATALOGUE if x not in keys]
    keys += rng.sample(rest, k - len(keys))
    order = list(_CATALOGUE)
    keys.sort(key=order.index)
    long_keys: set[str] = set()
    if role != "scan":
        if rng.random() < 0.7:
            long_keys.add("obligations")
        if rng.random() < 0.25:
            long_keys.add("objet")
    entries = [(key, _CATALOGUE[key][0], _CATALOGUE[key][1]) for key in keys]
    articles = _assemble(
        ctx,
        entries,
        style="dash" if subarticles else _STYLES[idx % len(_STYLES)],
        chapters=idx % 3 == 1 and role != "scan",
        subarticles=subarticles,
        long_keys=long_keys,
    )
    preamble = [
        *_parties(rng, company),
        f"Vu la décision d'attribution n° {rng.randint(100, 999)}/DEP/{year} du "
        f"{fr_date(signed - timedelta(days=rng.randint(10, 40)))} ;",
        "Il a été convenu et arrêté ce qui suit :",
    ]
    closing = [
        f"Fait à {rng.choice(_SITES)}, le {fr_date(signed)}, en trois (3) exemplaires originaux.",
        "Le Maître d'ouvrage                                           L'Entrepreneur",
    ]
    ext = "docx" if role in ("docx", "bordereau") else "pdf"
    prefix = "bordereau" if role == "bordereau" else "marche"
    spec = ContractSpec(
        filename=f"{prefix}_{number}.{ext}",
        format="docx" if ext == "docx" else "pdf",
        kind="bordereau" if role == "bordereau" else "contrat",
        number=number,
        title=f"Marché de travaux – {project}",
        company=company,
        amount_ht=amount,
        currency="DZD",
        duration_days=duration,
        articles=articles,
        preamble=preamble,
        closing=closing,
        date_signed=signed.isoformat(),
        bordereau=rows,
        bordereau_after=ctx.refs["montant"] if rows else None,
    )
    if role == "scan":
        spec.scanned_article_numbers = [articles[max(3, len(articles) // 2)].number]
    return spec


def _make_avenant(
    rng: random.Random, base: ContractSpec, *, fmt: Format, seq: int, idx: int
) -> ContractSpec:
    """Construit un avenant rattaché à ``base``."""
    number = f"{base.number}-AV{seq}"
    signed_base = date.fromisoformat(base.date_signed)
    signed = signed_base + timedelta(days=rng.randint(60, 300))
    delta = _money(base.amount_ht * Decimal(rng.randint(3, 18)) / 100)
    new_total = base.amount_ht + delta
    extra = rng.choice((15, 30, 45, 60, 90))
    style = _STYLES[idx % len(_STYLES)]
    heads = [
        (
            "Objet de l'avenant",
            [
                f"Le présent avenant n° {seq} a pour objet de modifier le marché n° "
                f"{base.number} conclu le {fr_date(signed_base)} avec {base.company}, afin de "
                f"tenir compte de travaux complémentaires reconnus nécessaires en cours "
                f"d'exécution.",
            ],
        ),
        (
            "Incidence financière",
            [
                f"Le montant du marché initial, fixé à {fr_amount(base.amount_ht)} hors taxes, "
                f"est augmenté de {fr_amount(delta)} hors taxes, soit une variation de "
                f"{(delta / base.amount_ht * 100).quantize(_CENT)} %. Il est ainsi porté à "
                f"{fr_amount(new_total)} hors taxes.",
                "Conformément à l'article 3 du marché initial, ce montant demeure ferme et "
                "non actualisable.",
            ],
        ),
        (
            "Délai d'exécution",
            [
                f"Le délai d'exécution est prolongé de {extra} jours calendaires. Il est "
                f"ainsi porté de {base.duration_days} à {base.duration_days + extra} jours "
                f"calendaires, sans que cette prolongation ouvre droit à une indemnité.",
            ],
        ),
        (
            "Clauses inchangées",
            [
                "Toutes les clauses du marché initial qui ne sont pas contraires au présent "
                "avenant demeurent applicables, notamment celles relatives aux pénalités de "
                "retard et à la caution de bonne exécution.",
            ],
        ),
        (
            "Entrée en vigueur",
            [
                f"Le présent avenant, signé le {fr_date(signed)} en trois (3) exemplaires "
                f"originaux, prend effet à compter de sa notification à l'entrepreneur.",
            ],
        ),
    ]
    articles = [
        ArticleSpec(str(i), _heading(style, str(i), t), t, paras)
        for i, (t, paras) in enumerate(heads, start=1)
    ]
    preamble = [
        *_parties(rng, base.company),
        f"Vu le marché n° {base.number} signé le {fr_date(signed_base)} ;",
        "Il a été convenu et arrêté ce qui suit :",
    ]
    return ContractSpec(
        filename=f"avenant_{number}.{fmt}",
        format=fmt,
        kind="avenant",
        number=number,
        title=f"Avenant n° {seq} au marché n° {base.number}",
        company=base.company,
        amount_ht=delta,
        currency="DZD",
        duration_days=extra,
        articles=articles,
        base_contract_number=base.number,
        preamble=preamble,
        closing=[
            f"Fait à {rng.choice(_SITES)}, le {fr_date(signed)}, en trois (3) exemplaires "
            f"originaux.",
            "Le Maître d'ouvrage                                           L'Entrepreneur",
        ],
        date_signed=signed.isoformat(),
    )


# --------------------------------------------------------------------------- #
# Rendu PDF
# --------------------------------------------------------------------------- #
@dataclass
class _PdfSink:
    """Informations recueillies pendant la mise en page PDF."""

    pages: int = 0
    scanned: list[int] = field(default_factory=list)


class _ScanMarker(Flowable):  # type: ignore[misc]
    """Flowable de taille nulle : marque la page courante comme « scannée »."""

    def __init__(self, sink: _PdfSink) -> None:
        super().__init__()
        self._sink = sink

    def wrap(self, avail_width: float, avail_height: float) -> tuple[float, float]:
        """Occupe un espace nul."""
        return (0, 0)

    def draw(self) -> None:
        """Enregistre le numéro de page et supprime l'en-tête/pied de cette page."""
        self.canv._is_scan = True
        self._sink.scanned.append(self.canv.getPageNumber())


def _make_canvas_class(header: str, sink: _PdfSink) -> type[Any]:
    """Fabrique un canvas qui dessine en-tête et « Page X sur Y » (sauf pages scannées)."""

    class _DecoratedCanvas(canvas.Canvas):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._saved_states: list[dict[str, Any]] = []
            self._is_scan = False

        def showPage(self) -> None:  # noqa: N802
            self._saved_states.append(dict(self.__dict__))
            self._startPage()
            self._is_scan = False

        def save(self) -> None:
            total = len(self._saved_states)
            sink.pages = total
            for state in self._saved_states:
                self.__dict__.update(state)
                if not self._is_scan:
                    self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int) -> None:
            width, height = A4
            self.setFont("Helvetica", 8)
            self.drawString(2 * cm, height - 1.3 * cm, header)
            self.line(2 * cm, height - 1.5 * cm, width - 2 * cm, height - 1.5 * cm)
            self.drawRightString(
                width - 2 * cm, 1.1 * cm, f"Page {self.getPageNumber()} sur {total}"
            )

    return _DecoratedCanvas


def _render_scan_png(spec: ContractSpec, article: ArticleSpec) -> bytes:
    """Dessine avec PIL un article en image (aucun texte natif) et renvoie un PNG."""
    rng = random.Random(f"scan:{spec.number}")  # noqa: S311
    width, height = 1240, 1754
    margin = 110
    lines_src = [article.heading_line, "", *article.paragraphs]
    for size in (30, 26, 22, 18, 14):
        font = ImageFont.load_default(size=size)
        img = PilImage.new("L", (width, height), 255)
        draw = ImageDraw.Draw(img)
        y = margin
        for text in lines_src:
            words = text.split(" ")
            line = ""
            for w in words:
                trial = f"{line} {w}".strip()
                if draw.textlength(trial, font=font) > width - 2 * margin and line:
                    draw.text((margin, y), line, fill=20, font=font)
                    y += int(size * 1.4)
                    line = w
                else:
                    line = trial
            draw.text((margin, y), line, fill=20, font=font)
            y += int(size * 1.4) + (size // 2)
        if y < height - margin:
            break
    for _ in range(600):  # petit bruit de numérisation
        x, yy = rng.randint(0, width - 1), rng.randint(0, height - 1)
        draw.point((x, yy), fill=rng.randint(150, 220))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _display_title(spec: ContractSpec) -> tuple[str, str]:
    if spec.kind == "avenant":
        return (spec.title.upper(), "")
    return (f"MARCHÉ DE TRAVAUX N° {spec.number}", spec.title.split(" – ", 1)[-1])


def _header_text(spec: ContractSpec) -> str:
    label = "Avenant" if spec.kind == "avenant" else "Marché"
    return f"{label} n° {spec.number} — Document fictif"


def _write_pdf(spec: ContractSpec, path: Path) -> None:
    """Écrit le PDF du contrat (A4, Helvetica, texte justifié, en-tête et pied de page)."""
    body = ParagraphStyle(
        "body", fontName="Helvetica", fontSize=10, leading=14, alignment=TA_JUSTIFY, spaceAfter=6
    )
    head = ParagraphStyle(
        "head",
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        spaceBefore=10,
        spaceAfter=4,
        keepWithNext=1,
    )
    chap = ParagraphStyle(
        "chap",
        fontName="Helvetica-Bold",
        fontSize=13,
        leading=16,
        alignment=TA_CENTER,
        spaceBefore=14,
        spaceAfter=8,
        keepWithNext=1,
    )
    title_style = ParagraphStyle(
        "title", fontName="Helvetica-Bold", fontSize=16, leading=20, alignment=TA_CENTER
    )
    sub_style = ParagraphStyle(
        "sub", fontName="Helvetica", fontSize=11, leading=14, alignment=TA_CENTER, spaceAfter=10
    )
    sink = _PdfSink()
    story: list[Flowable] = []
    line1, line2 = _display_title(spec)
    story.append(RlParagraph(escape(line1), title_style))
    if line2:
        story.append(RlParagraph(escape(line2), sub_style))
    story.append(Spacer(1, 12))
    story += [RlParagraph(escape(p), body) for p in spec.preamble]
    for art in spec.articles:
        if art.number in spec.scanned_article_numbers:
            png = _render_scan_png(spec, art)
            story += [
                PageBreak(),
                _ScanMarker(sink),
                RlImage(io.BytesIO(png), width=16.2 * cm, height=16.2 * cm * 1754 / 1240),
                PageBreak(),
            ]
            continue
        if art.chapter:
            story.append(RlParagraph(escape(art.chapter), chap))
        story.append(RlParagraph(escape(art.heading_line), head))
        story += [RlParagraph(escape(p), body) for p in art.paragraphs]
    story.append(Spacer(1, 14))
    story += [RlParagraph(escape(p), body) for p in spec.closing]
    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2.4 * cm,
        bottomMargin=2 * cm,
        title=spec.title,
        author="Document fictif",
        invariant=1,
    )
    doc.build(story, canvasmaker=_make_canvas_class(_header_text(spec), sink))
    spec.page_count = sink.pages
    spec.scanned_pages = sorted(sink.scanned)


# --------------------------------------------------------------------------- #
# Rendu DOCX
# --------------------------------------------------------------------------- #
def _add_field(paragraph: DocxParagraph, instr: str) -> None:
    """Ajoute un champ simple (PAGE, NUMPAGES) à un paragraphe."""
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), instr)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "1"
    run.append(text)
    fld.append(run)
    paragraph._p.append(fld)


def _add_bordereau_table(doc: Any, spec: ContractSpec) -> None:
    """Insère le tableau « bordereau des prix » (style Table Grid)."""
    intro = doc.add_paragraph(
        "Le bordereau des prix unitaires ci-après fait partie intégrante du marché :"
    )
    intro.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    headers = ["N°", "Désignation", "Unité", "Quantité", "PU HT", "Montant HT"]
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for cell, text in zip(table.rows[0].cells, headers, strict=True):
        cell.text = ""
        cell.paragraphs[0].add_run(text).bold = True
    for row in spec.bordereau:
        values = [
            row.number,
            row.designation,
            row.unit,
            fr_amount(row.quantity, ""),
            fr_amount(row.unit_price, ""),
            fr_amount(row.amount, ""),
        ]
        cells = table.add_row().cells
        for i, (cell, text) in enumerate(zip(cells, values, strict=True)):
            cell.text = text
            if i >= 3:
                cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    total = table.add_row().cells
    for cell, text in zip(
        total, ["", "TOTAL HT", "", "", "", fr_amount(spec.amount_ht, "")], strict=True
    ):
        cell.text = ""
        cell.paragraphs[0].add_run(text).bold = True
    total[5].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    doc.add_paragraph("")


def _zip_deterministic(data: bytes) -> bytes:
    """Réécrit l'archive DOCX avec des horodatages fixes (génération reproductible)."""
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as zin,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout,
    ):
        for info in zin.infolist():
            zi = zipfile.ZipInfo(info.filename, date_time=_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            zout.writestr(zi, zin.read(info.filename))
    return out.getvalue()


def _write_docx(spec: ContractSpec, path: Path) -> None:
    """Écrit le DOCX (Heading 1 = chapitres, Heading 2 = articles, Table Grid)."""
    doc = Document()
    props = doc.core_properties
    props.author = "Document fictif"
    props.last_modified_by = "Document fictif"
    props.title = spec.title
    props.created = _FIXED_DT
    props.modified = _FIXED_DT
    props.revision = 1
    section = doc.sections[0]
    section.header.paragraphs[0].text = _header_text(spec)
    footer = section.footer.paragraphs[0]
    footer.add_run("Page ")
    _add_field(footer, "PAGE")
    footer.add_run(" sur ")
    _add_field(footer, "NUMPAGES")
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    line1, line2 = _display_title(spec)
    doc.add_paragraph(line1, style="Title")
    if line2:
        sub = doc.add_paragraph(line2)
        sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for text in spec.preamble:
        doc.add_paragraph(text).alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    for art in spec.articles:
        if art.chapter:
            doc.add_heading(art.chapter, level=1)
        doc.add_heading(art.heading_line, level=2)
        for text in art.paragraphs:
            doc.add_paragraph(text).alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        if spec.bordereau and art.number == spec.bordereau_after:
            _add_bordereau_table(doc, spec)
    for text in spec.closing:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    path.write_bytes(_zip_deterministic(buf.getvalue()))


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plan_roles(n: int, rng: random.Random) -> tuple[list[str], int, int]:
    """Répartit ``n`` documents : (rôles des contrats, nb de doublons, nb d'avenants)."""
    n_av = 2 if n >= 8 else (1 if n >= 5 else 0)
    n_scan = 1 if n >= 4 else 0
    n_dup = 1 if n >= 3 else 0
    n_bord = 1 if n >= 3 else 0
    base = max(n - n_av - n_scan - n_dup - n_bord, 0)
    n_docx = round(base / 3)
    roles = ["pdf"] * (base - n_docx) + ["docx"] * n_docx + ["bordereau"] * n_bord
    roles += ["scan"] * n_scan
    if not roles:
        roles = ["pdf"] * n
        n_dup = 0
    rng.shuffle(roles)
    return roles, n_dup, n_av


def _write_spec(spec: ContractSpec, out_dir: Path) -> None:
    path = out_dir / spec.filename
    if spec.format == "pdf":
        _write_pdf(spec, path)
    else:
        _write_docx(spec, path)
    spec.sha256 = _sha256(path)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Type non sérialisable : {type(value)!r}")


def generate_corpus(out_dir: Path, *, n: int = 20, seed: int = 42) -> list[ContractSpec]:
    """Génère ``n`` documents fictifs dans ``out_dir`` plus ``manifest.json``.

    La génération est déterministe pour ``(n, seed)``. Renvoie la vérité terrain
    (une :class:`ContractSpec` par fichier, dans l'ordre du manifeste).
    """
    rng = random.Random(seed)  # noqa: S311
    out_dir.mkdir(parents=True, exist_ok=True)
    roles, n_dup, n_av = _plan_roles(n, rng)
    plain = [i for i, r in enumerate(roles) if r in ("pdf", "docx")]
    sub_idx = next((i for i in plain if i >= 3), plain[0] if plain else None)
    seq = rng.randint(1, 20)
    specs: list[ContractSpec] = []
    for idx, role in enumerate(roles):
        seq += rng.randint(1, 6)
        spec = _make_contract(rng, role=role, seq=seq, idx=idx, subarticles=idx == sub_idx)
        _write_spec(spec, out_dir)
        specs.append(spec)
    contracts = list(specs)
    if n_dup:
        origin = next((s for s in contracts if s.format == "pdf" and not s.scanned_pages), None)
        if origin is not None:
            dup = replace(
                copy.deepcopy(origin),
                filename=f"copie_{origin.filename}",
                duplicate_of=origin.filename,
            )
            shutil.copyfile(out_dir / origin.filename, out_dir / dup.filename)
            dup.sha256 = _sha256(out_dir / dup.filename)
            specs.append(dup)
    bases = [s for s in contracts if s.kind != "avenant"]
    rng.shuffle(bases)
    for k in range(n_av):
        fmt: Format = "pdf" if k == 0 else "docx"
        base = bases[k % len(bases)]
        av_seq = 1 + sum(1 for s in specs if s.base_contract_number == base.number)
        spec = _make_avenant(rng, base, fmt=fmt, seq=av_seq, idx=k + 1)
        _write_spec(spec, out_dir)
        specs.append(spec)
    manifest = {
        "seed": seed,
        "n": len(specs),
        "contracts": [asdict(s) for s in specs],
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=_jsonable) + "\n",
        encoding="utf-8",
    )
    return specs

"""Génère un corpus FICTIF de pages « scannées » en français pour le banc d'essai OCR.

Chaque page est rendue en PDF (reportlab), rastérisée à 300 dpi (pypdfium2), puis dégradée de
façon déterministe (Pillow + ``random.Random``) selon un niveau : ``clean``, ``light``,
``medium`` ou ``heavy``. Écrit ``pages/NNN.png``, ``ground_truth/NNN.txt`` et ``manifest.json``.

Usage : ``uv run python bench/ocr/make_pages.py --out bench/ocr/data --count 30 --seed 42``
"""

from __future__ import annotations

import argparse
import io
import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageEnhance, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

try:  # exécution comme script ou import depuis les tests (dossier ajouté à sys.path)
    from metrics import amounts
except ImportError:  # pragma: no cover
    from bench.ocr.metrics import amounts

PAGE_W, PAGE_H = A4
MARGIN = 56.0
FONT = "Helvetica"
FONT_BOLD = "Helvetica-Bold"
FONT_SIZE = 11.0
LEADING = 15.0


@dataclass(frozen=True, slots=True)
class Degradation:
    """Paramètres d'une dégradation (appliquée sur l'image rendue à ``render_dpi``)."""

    rotation_max_deg: float = 0.0  # rotation tirée dans [-max, +max]
    blur_radius: float = 0.0  # flou gaussien (px à la résolution de rendu)
    noise_amplitude: int = 0  # bruit de poussière : retrait de 0..amplitude niveaux de gris
    contrast: float = 1.0  # < 1 : contraste réduit
    jpeg_quality: int | None = None  # compression JPEG intermédiaire (None : aucune)
    target_dpi: int = 300  # sous-échantillonnage final


LEVELS: dict[str, Degradation] = {
    "clean": Degradation(),
    "light": Degradation(0.5, 0.4, 20, 0.9, 85, 300),
    "medium": Degradation(1.0, 0.9, 40, 0.75, 70, 200),
    "heavy": Degradation(1.5, 1.4, 70, 0.6, 50, 150),
}


# --------------------------------------------------------------------------- contenu fictif
_TITRES = [
    "Objet du marché",
    "Montant et révision des prix",
    "Délai d'exécution",
    "Modalités de paiement",
    "Retenue de garantie",
    "Pénalités de retard",
    "Cautionnement de bonne exécution",
    "Réception provisoire",
    "Réception définitive",
    "Résiliation du contrat",
    "Règlement des litiges",
    "Assurances",
]
_MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre"]
_TRAVAUX = [
    "Béton armé de fondations",
    "Terrassement en pleine masse",
    "Maçonnerie de briques creuses",
    "Étanchéité multicouche de toiture",
    "Enduit de ciment sur façades",
    "Carrelage grès cérame",
    "Menuiserie aluminium",
    "Canalisation PVC diamètre 200",
]


def _money(rng: random.Random, low: int = 100_000, high: int = 999_999_999) -> str:
    value = rng.randint(low, high)
    return _format_cents(value * 100 + rng.randint(0, 99))


def _format_cents(cents: int) -> str:
    units, rest = divmod(cents, 100)
    return f"{units:,}".replace(",", " ") + f",{rest:02d}"


def _pct(rng: random.Random) -> str:
    return f"{rng.randint(1, 20) / 2:.1f}".replace(".", ",")


def _date(rng: random.Random) -> str:
    if rng.random() < 0.5:
        return f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}/{rng.randint(2021, 2025)}"
    return f"{rng.randint(1, 28)} {rng.choice(_MOIS)} {rng.randint(2021, 2025)}"


def _sentences(rng: random.Random) -> list[str]:
    """Phrases de contrat fictives (montants, dates, pourcentages tirés au hasard)."""
    templates = [
        lambda: (
            f"Le présent marché est conclu pour un montant de {_money(rng)} DA toutes "
            f"taxes comprises, soit {_money(rng)} DA hors taxes."
        ),
        lambda: (
            f"Le délai d'exécution des travaux est fixé à {rng.randint(3, 36)} mois à "
            f"compter de la date de l'ordre de service du {_date(rng)}."
        ),
        lambda: (
            f"Une retenue de garantie de {_pct(rng)} % est opérée sur chaque situation de "
            "travaux et libérée à la réception définitive."
        ),
        lambda: (
            f"En cas de retard, le Maître de l'ouvrage applique une pénalité de "
            f"{_pct(rng)} % du montant du marché par jour calendaire, plafonnée à {_pct(rng)} %."
        ),
        lambda: (
            f"L'Entrepreneur fournit une caution de bonne exécution d'un montant de "
            f"{_money(rng)} DA avant le {_date(rng)}."
        ),
        lambda: (
            f"Le paiement intervient dans un délai de {rng.randint(20, 90)} jours à "
            "compter de la réception de la facture, après visa du Maître d'œuvre."
        ),
        lambda: (
            f"L'avance de démarrage, d'un montant de {_money(rng)} DA, est remboursée par "
            "retenues proportionnelles sur les situations mensuelles."
        ),
        lambda: (
            f"La réception provisoire est prononcée le {_date(rng)} après constat de "
            "l'achèvement des travaux et levée des réserves éventuelles."
        ),
        lambda: (
            "Tout litige relatif à l'exécution du présent contrat est soumis, à défaut "
            "d'accord amiable, à la juridiction compétente du siège du Maître de l'ouvrage."
        ),
    ]
    rng.shuffle(templates)
    return [t() for t in templates[: rng.randint(3, 5)]]


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Coupe ``text`` en lignes tenant dans ``width`` points."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if stringWidth(candidate, font, size) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def _table_rows(rng: random.Random) -> tuple[list[list[str]], list[str]]:
    """Lignes d'un bordereau (hors en-tête) et ligne de total."""
    rows: list[list[str]] = []
    total_cents = 0
    for k, label in enumerate(rng.sample(_TRAVAUX, 5), start=1):
        qty = rng.randint(2, 500)
        unit_cents = rng.randint(1_000, 99_999) * 100  # PU de 1 000,00 à 99 999,00 DA
        total_cents += qty * unit_cents
        rows.append(
            [
                str(k),
                label,
                rng.choice(["m2", "m3", "ml", "u"]),
                str(qty),
                _format_cents(unit_cents),
                _format_cents(qty * unit_cents),
            ]
        )
    return rows, ["", "Total HT", "", "", "", _format_cents(total_cents)]


_TABLE_HEADER = ["N°", "Désignation", "U", "Qté", "P.U. (DA)", "Montant (DA)"]
_TABLE_COLS = [0.0, 30.0, 215.0, 250.0, 290.0, 390.0, 483.0]  # bords de colonnes (pt)


def render_page_pdf(index: int, seed: int, with_table: bool) -> tuple[bytes, str]:
    """Rend une page en PDF ; renvoie ``(octets du PDF, texte de vérité terrain)``."""
    rng = random.Random(f"{seed}/content/{index}")  # noqa: S311
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4, invariant=1)
    truth: list[str] = []
    y = PAGE_H - MARGIN
    width = PAGE_W - 2 * MARGIN
    bottom = 340.0 if with_table else MARGIN + LEADING

    title = f"CONTRAT DE MARCHÉ N° {rng.randint(2020, 2025)}/{rng.randint(1, 999):03d}"
    pdf.setFont(FONT_BOLD, 14)
    pdf.drawString(MARGIN, y, title)
    truth.append(title)
    y -= 2 * LEADING

    article = rng.randint(1, 8)
    titles = rng.sample(_TITRES, len(_TITRES))
    while True:
        heading = f"Article {article} : {titles[article % len(titles)]}"
        body = [line for s in _sentences(rng) for line in _wrap(s, FONT, FONT_SIZE, width)]
        needed = (len(body) + 2) * LEADING
        if y - needed < bottom:
            break
        pdf.setFont(FONT_BOLD, FONT_SIZE)
        pdf.drawString(MARGIN, y, heading)
        truth.extend(["", heading])
        y -= LEADING
        pdf.setFont(FONT, FONT_SIZE)
        for line in body:
            pdf.drawString(MARGIN, y, line)
            truth.append(line)
            y -= LEADING
        y -= LEADING / 2
        article += 1

    if with_table:
        rows, total = _table_rows(rng)
        y = min(y, 330.0) - LEADING
        left = MARGIN
        row_h = 22.0
        all_rows = [_TABLE_HEADER, *rows, total]
        top = y + row_h - 6
        truth.append("")
        for r, cells in enumerate(all_rows):
            pdf.setFont(FONT_BOLD if r in (0, len(all_rows) - 1) else FONT, 10)
            for c, cell in enumerate(cells):
                if not cell:
                    continue
                if c >= 3:  # colonnes numériques alignées à droite
                    pdf.drawRightString(left + _TABLE_COLS[c + 1] - 6, y, cell)
                else:
                    pdf.drawString(left + _TABLE_COLS[c] + 5, y, cell)
            truth.append(" ".join(cell for cell in cells if cell))
            y -= row_h
        bottom_y = y + row_h - 6
        for k in range(len(all_rows) + 1):
            line_y = top - k * row_h
            pdf.line(left, line_y, left + _TABLE_COLS[-1], line_y)
        for edge in _TABLE_COLS:
            pdf.line(left + edge, top, left + edge, bottom_y)

    pdf.showPage()
    pdf.save()
    return buf.getvalue(), "\n".join(truth).strip("\n") + "\n"


def rasterize(pdf_bytes: bytes, dpi: int) -> Image.Image:
    """Rastérise la première page du PDF à ``dpi`` (niveaux de gris)."""
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        bitmap = doc[0].render(scale=dpi / 72)
        return bitmap.to_pil().convert("L")
    finally:
        doc.close()


def degrade(
    img: Image.Image, params: Degradation, rng: random.Random, render_dpi: int = 300
) -> tuple[Image.Image, dict[str, float | int]]:
    """Applique les dégradations ; renvoie l'image et les valeurs réellement tirées."""
    out = img.convert("L")
    if params.contrast != 1.0:
        out = ImageEnhance.Contrast(out).enhance(params.contrast)
    angle = rng.uniform(-params.rotation_max_deg, params.rotation_max_deg)
    if angle:
        out = out.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=255)
    if params.blur_radius > 0:
        out = out.filter(ImageFilter.GaussianBlur(params.blur_radius))
    if params.noise_amplitude > 0:
        w, h = out.size
        raw = Image.frombytes("L", (w, h), rng.randbytes(w * h))
        amp = params.noise_amplitude
        noise = raw.point(lambda v: v * amp // 255)  # 0..amp
        out = ImageChops.subtract(out, noise)
    if params.target_dpi != render_dpi:
        ratio = params.target_dpi / render_dpi
        size = (max(1, round(out.width * ratio)), max(1, round(out.height * ratio)))
        out = out.resize(size, Image.Resampling.LANCZOS)
    if params.jpeg_quality is not None:
        jbuf = io.BytesIO()
        out.save(jbuf, format="JPEG", quality=params.jpeg_quality)
        out = Image.open(io.BytesIO(jbuf.getvalue())).convert("L")
    return out, {"rotation_deg": round(angle, 3), "dpi": params.target_dpi}


def generate(
    out_dir: Path,
    count: int,
    *,
    seed: int = 42,
    levels: list[str] | None = None,
    render_dpi: int = 300,
) -> dict[str, object]:
    """Génère ``count`` pages dans ``out_dir`` et renvoie le manifeste écrit."""
    names = levels or list(LEVELS)
    unknown = [n for n in names if n not in LEVELS]
    if unknown:
        raise ValueError(f"Niveau(x) inconnu(s) : {', '.join(unknown)}")
    pages_dir = out_dir / "pages"
    truth_dir = out_dir / "ground_truth"
    pages_dir.mkdir(parents=True, exist_ok=True)
    truth_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, object]] = []
    for i in range(count):
        page_id = f"{i + 1:03d}"
        level = names[i % len(names)]
        with_table = i % 3 == 2  # 1 page sur 3
        pdf_bytes, truth = render_page_pdf(i, seed, with_table)
        image = rasterize(pdf_bytes, render_dpi)
        rng = random.Random(f"{seed}/degrade/{i}")  # noqa: S311
        degraded, applied = degrade(image, LEVELS[level], rng, render_dpi)
        degraded.save(pages_dir / f"{page_id}.png", dpi=(applied["dpi"], applied["dpi"]))
        (truth_dir / f"{page_id}.txt").write_text(truth, encoding="utf-8", newline="\n")
        entries.append(
            {
                "id": page_id,
                "image": f"pages/{page_id}.png",
                "ground_truth": f"ground_truth/{page_id}.txt",
                "level": level,
                "has_table": with_table,
                "expected_amounts": amounts(truth),
                **applied,
            }
        )
    manifest: dict[str, object] = {
        "seed": seed,
        "render_dpi": render_dpi,
        "levels": {n: asdict(LEVELS[n]) for n in names},
        "pages": entries,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée en ligne de commande."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("bench/ocr/data"))
    parser.add_argument("--count", "-n", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--levels",
        default=",".join(LEVELS),
        help=f"niveaux de dégradation utilisés en rotation ({', '.join(LEVELS)})",
    )
    parser.add_argument("--render-dpi", type=int, default=300)
    args = parser.parse_args(argv)
    manifest = generate(
        args.out,
        args.count,
        seed=args.seed,
        levels=[s.strip() for s in args.levels.split(",") if s.strip()],
        render_dpi=args.render_dpi,
    )
    print(f"{len(manifest['pages'])} pages écrites dans {args.out}")  # type: ignore[arg-type]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

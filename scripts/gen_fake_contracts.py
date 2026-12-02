"""Génère un corpus de contrats de construction FICTIFS (PDF/DOCX) pour les tests.

Usage : ``uv run python scripts/gen_fake_contracts.py --out data/fake --n 20 --seed 42``
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.fixtures.fake_contracts import generate_corpus  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée : refuse d'écrire dans un dossier non vide sauf ``--force``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("data/fake"), help="dossier de sortie")
    parser.add_argument("--n", type=int, default=20, help="nombre de documents")
    parser.add_argument("--seed", type=int, default=42, help="graine du générateur")
    parser.add_argument("--force", action="store_true", help="écrire même si le dossier existe")
    args = parser.parse_args(argv)

    out: Path = args.out
    if out.exists() and any(out.iterdir()) and not args.force:
        print(f"Refus : {out} n'est pas vide (utiliser --force).", file=sys.stderr)
        return 2
    specs = generate_corpus(out, n=args.n, seed=args.seed)
    print(f"{len(specs)} documents fictifs écrits dans {out} (manifest.json inclus).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

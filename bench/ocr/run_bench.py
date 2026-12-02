"""Banc d'essai OCR : exécute un moteur sur le corpus et compare les résultats.

Moteurs : ``tesseract_http`` (service ``services/ocr_tesseract``), ``openai_vlm`` (vLLM ou API
compatible OpenAI) et ``fake`` (vérité terrain avec erreurs injectées, pour tester la chaîne).

Exemples :
    uv run python bench/ocr/run_bench.py --pages bench/ocr/data --engine fake
    uv run python bench/ocr/run_bench.py --pages bench/ocr/data --engine tesseract_http \\
        --url http://localhost:8080
    uv run python bench/ocr/run_bench.py --pages bench/ocr/data --engine openai_vlm \\
        --url http://gpu:8000/v1 --model Qwen/Qwen3-VL-8B-Instruct --api-key-file key.txt \\
        --label qwen3-vl
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

from metrics import amount_recall, amounts, cer, wer  # noqa: E402

DEFAULT_RESULTS = Path(__file__).resolve().parent / "results"
TARGET_CER_CLEAN = 0.03
TARGET_AMOUNTS = 0.98
VRAM_PLACEHOLDER = "à renseigner"
ENGINES = ("tesseract_http", "openai_vlm", "fake")


class Engine(Protocol):
    """Moteur OCR du banc : renvoie le texte reconnu d'une page."""

    async def recognize(self, page_id: str, image_png: bytes) -> str: ...

    async def aclose(self) -> None: ...


class FakeEngine:
    """Renvoie la vérité terrain avec des erreurs de caractères injectées (déterministe)."""

    def __init__(self, truths: dict[str, str], error_rate: float = 0.02, seed: int = 0) -> None:
        self._truths = truths
        self._rate = error_rate
        self._seed = seed

    async def recognize(self, page_id: str, image_png: bytes) -> str:
        rng = random.Random(f"{self._seed}/{page_id}")  # noqa: S311
        out: list[str] = []
        for ch in self._truths[page_id]:
            if ch.isspace() or rng.random() >= self._rate:
                out.append(ch)
                continue
            action = rng.random()
            if action < 0.5:  # substitution
                out.append(rng.choice("abcdeilnoOrstu0123456789"))
            elif action < 0.75:  # suppression
                continue
            else:  # insertion
                out.extend((ch, rng.choice("il.,")))
        return "".join(out)

    async def aclose(self) -> None:
        return None


class _ProviderEngine:
    """Adaptateur d'un ``OCRProvider`` de ``contract_rag.ai`` vers l'interface du banc."""

    def __init__(self, client: httpx.AsyncClient, provider: Any) -> None:
        self._client = client
        self._provider = provider

    async def recognize(self, page_id: str, image_png: bytes) -> str:
        result = await self._provider.ocr_page(image_png)
        return str(result.text)

    async def aclose(self) -> None:
        await self._client.aclose()


def build_engine(args: argparse.Namespace, truths: dict[str, str]) -> Engine:
    """Construit le moteur demandé par la ligne de commande."""
    if args.engine == "fake":
        return FakeEngine(truths, args.error_rate, args.seed)
    if not args.url:
        raise SystemExit("--url est obligatoire pour ce moteur")
    client = httpx.AsyncClient(timeout=args.timeout)
    # Imports tardifs : le moteur « fake » ne dépend pas du paquet de l'application.
    if args.engine == "tesseract_http":
        from contract_rag.ai.tesseract_http import TesseractHTTPOCR

        return _ProviderEngine(client, TesseractHTTPOCR(client, args.url, lang=args.lang))
    if not args.model:
        raise SystemExit("--model est obligatoire pour openai_vlm")
    from contract_rag.ai.openai_compat import OpenAICompatLLM, OpenAICompatVLMOCR

    key = None
    if args.api_key_file:
        key = Path(args.api_key_file).read_text(encoding="utf-8").strip() or None
    llm = OpenAICompatLLM(client, args.url, args.model, api_key=key, max_retries=1)
    return _ProviderEngine(client, OpenAICompatVLMOCR(llm, args.model))


# --------------------------------------------------------------------------- agrégation
def percentile(values: list[float], q: float) -> float | None:
    """Percentile ``q`` (0..1) par interpolation linéaire ; ``None`` si liste vide."""
    if not values:
        return None
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def aggregate(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Agrégats d'un groupe de pages (CER moyen/p90, WER, montants exacts, pages/min)."""
    cers = [p["cer"] for p in pages]
    expected = sum(p["n_amounts"] for p in pages)
    found = sum(p["n_amounts_found"] for p in pages)
    duration = sum(p["duration_s"] for p in pages)
    return {
        "pages": len(pages),
        "errors": sum(1 for p in pages if p.get("error")),
        "cer_mean": _mean(cers),
        "cer_p90": percentile(cers, 0.9),
        "wer_mean": _mean([p["wer"] for p in pages]),
        "amounts_exact": found / expected if expected else None,
        "pages_per_min": len(pages) / duration * 60 if duration > 0 else None,
    }


def group_by(pages: list[dict[str, Any]], key: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
    """Agrégats par valeur de ``key``."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for page in pages:
        groups[key(page)].append(page)
    return {name: aggregate(items) for name, items in sorted(groups.items())}


# --------------------------------------------------------------------------- exécution
async def run_engine(
    engine: Engine, pages_dir: Path, *, limit: int | None = None
) -> list[dict[str, Any]]:
    """Fait passer chaque page du manifeste dans le moteur et mesure les métriques."""
    manifest = json.loads((pages_dir / "manifest.json").read_text(encoding="utf-8"))
    entries = manifest["pages"][:limit] if limit else manifest["pages"]
    results: list[dict[str, Any]] = []
    for entry in entries:
        image = (pages_dir / entry["image"]).read_bytes()
        truth = (pages_dir / entry["ground_truth"]).read_text(encoding="utf-8")
        error: str | None = None
        start = time.perf_counter()
        try:
            hyp = await engine.recognize(entry["id"], image)
        except Exception as exc:  # noqa: BLE001 - une page en échec ne doit pas arrêter le banc
            hyp, error = "", type(exc).__name__
        duration = time.perf_counter() - start
        expected = amounts(truth)
        recall = amount_recall(truth, hyp)
        results.append(
            {
                "id": entry["id"],
                "level": entry["level"],
                "has_table": bool(entry["has_table"]),
                "cer": cer(truth, hyp),
                "wer": wer(truth, hyp),
                "amount_recall": recall,
                "n_amounts": len(expected),
                "n_amounts_found": round((recall or 0.0) * len(expected)),
                "duration_s": duration,
                "error": error,
            }
        )
    return results


def build_result(name: str, pages: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
    """Document JSON d'un moteur : pages, agrégats globaux, par niveau, avec/sans tableau."""
    return {
        "engine": name,
        "params": params,
        "pages": pages,
        "overall": aggregate(pages),
        "by_level": group_by(pages, lambda p: p["level"]),
        "by_table": group_by(pages, lambda p: "avec_tableau" if p["has_table"] else "sans_tableau"),
    }


# --------------------------------------------------------------------------- rapport
def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f} %"


def _check(ok: bool | None) -> str:
    return "n/a" if ok is None else ("oui" if ok else "non")


def build_report(results_dir: Path) -> str:
    """Rapport Markdown comparant tous les ``results/*.json``."""
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(results_dir.glob("*.json"))]
    lines = [
        "# Banc d'essai OCR : comparatif",
        "",
        f"Cibles du lot 4 : CER <= {TARGET_CER_CLEAN * 100:.0f} % sur scans propres, "
        f"montants exacts >= {TARGET_AMOUNTS * 100:.0f} %.",
        "",
        "| Moteur | Pages | CER moyen | CER p90 | WER moyen | Montants exacts | Pages/min | VRAM |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for d in docs:
        o = d["overall"]
        ppm = o["pages_per_min"]
        lines.append(
            f"| {d['engine']} | {o['pages']} | {_pct(o['cer_mean'])} | {_pct(o['cer_p90'])} "
            f"| {_pct(o['wer_mean'])} | {_pct(o['amounts_exact'])} "
            f"| {'n/a' if ppm is None else f'{ppm:.1f}'} | {VRAM_PLACEHOLDER} |"
        )
    lines += [
        "",
        "## Cibles du lot 4",
        "",
        "| Moteur | CER scans propres | CER <= 3 % | Montants exacts >= 98 % |",
        "|---|---|---|---|",
    ]
    for d in docs:
        clean = d["by_level"].get("clean")
        clean_cer = clean["cer_mean"] if clean else None
        amt = d["overall"]["amounts_exact"]
        lines.append(
            f"| {d['engine']} | {_pct(clean_cer)} "
            f"| {_check(None if clean_cer is None else clean_cer <= TARGET_CER_CLEAN)} "
            f"| {_check(None if amt is None else amt >= TARGET_AMOUNTS)} |"
        )
    for d in docs:
        lines += [
            "",
            f"## {d['engine']}",
            "",
            "| Groupe | Pages | CER moyen | CER p90 | WER moyen | Montants exacts |",
            "|---|---|---|---|---|---|",
        ]
        groups = {**{f"niveau {k}": v for k, v in d["by_level"].items()}}
        groups.update({k.replace("_", " "): v for k, v in d["by_table"].items()})
        for name, g in groups.items():
            lines.append(
                f"| {name} | {g['pages']} | {_pct(g['cer_mean'])} | {_pct(g['cer_p90'])} "
                f"| {_pct(g['wer_mean'])} | {_pct(g['amounts_exact'])} |"
            )
        failed = d["overall"]["errors"]
        if failed:
            lines += ["", f"Pages en erreur (comptées comme CER 100 %) : {failed}."]
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée en ligne de commande."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--pages", type=Path, default=Path("bench/ocr/data"))
    p.add_argument("--engine", choices=ENGINES, help="moteur à exécuter")
    p.add_argument("--label", help="nom du fichier de résultats (défaut : nom du moteur)")
    p.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS)
    p.add_argument("--url", help="URL de base du service (tesseract_http, openai_vlm)")
    p.add_argument("--model", help="modèle (openai_vlm)")
    p.add_argument("--api-key-file", help="fichier contenant la clé d'API (openai_vlm)")
    p.add_argument("--lang", default="fra", help="langue Tesseract")
    p.add_argument("--timeout", type=float, default=300.0, help="délai HTTP par page (s)")
    p.add_argument("--limit", type=int, help="ne traiter que les N premières pages")
    p.add_argument("--error-rate", type=float, default=0.02, help="taux d'erreurs du moteur fake")
    p.add_argument("--seed", type=int, default=0, help="graine du moteur fake")
    p.add_argument("--report-only", action="store_true", help="régénérer le rapport seulement")
    args = p.parse_args(argv)

    args.results_dir.mkdir(parents=True, exist_ok=True)
    if not args.report_only:
        if not args.engine:
            p.error("--engine est obligatoire (sauf avec --report-only)")
        manifest = json.loads((args.pages / "manifest.json").read_text(encoding="utf-8"))
        truths = {
            e["id"]: (args.pages / e["ground_truth"]).read_text(encoding="utf-8")
            for e in manifest["pages"]
        }

        async def _go() -> list[dict[str, Any]]:
            engine = build_engine(args, truths)
            try:
                return await run_engine(engine, args.pages, limit=args.limit)
            finally:
                await engine.aclose()

        pages = asyncio.run(_go())
        name = args.label or args.engine
        params = {
            "engine": args.engine,
            "url": args.url,
            "model": args.model,
            "lang": args.lang,
            "error_rate": args.error_rate if args.engine == "fake" else None,
        }
        result = build_result(name, pages, params)
        out = args.results_dir / f"{name}.json"
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Résultats : {out}")
    report = args.results_dir / "report.md"
    report.write_text(build_report(args.results_dir), encoding="utf-8")
    print(f"Rapport : {report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

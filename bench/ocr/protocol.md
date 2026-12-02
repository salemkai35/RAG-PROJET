# Protocole du banc d'essai OCR (lot 4)

## Objectif

Comparer des moteurs OCR sur des pages de contrats en français : qualité du texte (CER, WER),
exactitude des montants, vitesse. Cibles du lot 4 : CER <= 3 % sur scans propres, montants
exacts >= 98 %.

## Corpus

Corpus **fictif et synthétique** (aucune donnée confidentielle) généré par `make_pages.py` :
articles de contrat, montants (`12 345 678,90 DA`), dates, pourcentages ; une page sur trois
contient un bordereau (tableau). Chaque page est rendue en PDF, rastérisée à 300 dpi, puis
dégradée de façon déterministe (graine `--seed`).

| Niveau | Rotation | Flou | Bruit | Contraste | JPEG | Résolution |
|---|---|---|---|---|---|---|
| clean | 0 | 0 | 0 | 1,0 | non | 300 dpi |
| light | ±0,5° | 0,4 | 20 | 0,9 | q85 | 300 dpi |
| medium | ±1,0° | 0,9 | 40 | 0,75 | q70 | 200 dpi |
| heavy | ±1,5° | 1,4 | 70 | 0,6 | q50 | 150 dpi |

```
uv run python bench/ocr/make_pages.py --out bench/ocr/data --count 30 --seed 42
```

Sorties : `data/pages/NNN.png`, `data/ground_truth/NNN.txt`, `data/manifest.json` (niveau, tableau,
montants attendus). Les dossiers `data/` et `results/` ne sont pas versionnés.

## Métriques

- **CER / WER** : distance de Levenshtein sur les caractères / mots, divisée par la longueur de la
  référence. Normalisation : espaces réduits, apostrophes typographiques ramenées à `'`, casse
  conservée.
- **Montants exacts** : part des montants de la vérité terrain (format FR, normalisés
  `12345678.90`) retrouvés à l'identique dans la sortie (multi-ensemble, micro-moyenne).
- **Durée** par page et **pages/min** (somme des durées, moteurs exécutés en séquence).
- **VRAM** : non mesurée par le banc ; à relever sur le serveur GPU (`nvidia-smi`) et à noter à
  la main dans le rapport (colonne « à renseigner »).
- Agrégats : global, par niveau de dégradation, avec/sans tableau. Une page en erreur compte
  pour un CER de 100 %.

## Moteurs prévus

Tesseract 5 `fra`, PaddleOCR-VL, dots.ocr, Granite-Docling, Qwen3-VL (via vLLM sur le serveur
GPU). OCRia est exclu pour des raisons de licence.

## Lancer un moteur

```
# Chaîne de test (aucun service) : vérité terrain avec 2 % d'erreurs injectées
uv run python bench/ocr/run_bench.py --pages bench/ocr/data --engine fake

# Tesseract (service services/ocr_tesseract)
uv run python bench/ocr/run_bench.py --pages bench/ocr/data --engine tesseract_http \
    --url http://localhost:8080

# Modèle vision-langage via vLLM / API compatible OpenAI (un --label par modèle)
uv run python bench/ocr/run_bench.py --pages bench/ocr/data --engine openai_vlm \
    --url http://serveur-gpu:8000/v1 --model Qwen/Qwen3-VL-8B-Instruct \
    --api-key-file secrets/vlm_key --label qwen3-vl-8b
```

PaddleOCR-VL, dots.ocr et Granite-Docling se lancent derrière un serveur compatible OpenAI
(vLLM) et s'évaluent avec `openai_vlm` ; vérifier pour chacun la prise en charge de vLLM.

## Lire les résultats

`results/<moteur>.json` : détail par page et agrégats. `results/report.md` : tableau comparatif
de tous les moteurs (CER moyen/p90, WER, montants exacts, pages/min, VRAM), tableau des cibles
du lot 4 et détail par niveau et par présence de tableau. Régénérer le rapport seul :
`run_bench.py --report-only`.

## Limites

- Corpus synthétique : polices propres, mise en page simple, pas de tampons, manuscrits ni
  signatures ; les dégradations simulent un scan mais ne le remplacent pas.
- Les temps dépendent de la machine et de la charge ; comparer les moteurs sur le même poste.
- À compléter par environ 20 vraies pages non confidentielles, annotées à la main, avant toute
  décision de choix de moteur.

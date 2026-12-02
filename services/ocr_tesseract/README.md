# Service OCR Tesseract

Petit service HTTP autonome qui exécute Tesseract 5 (CPU) pour le lot 4. Il tourne dans son
propre conteneur afin de garder l'OCR, gourmand en CPU et en mémoire, hors des conteneurs
applicatifs (`api`, `worker`). Il n'importe rien de `contract_rag`.

## API

- `GET /health` : `{"status": "ok", "tesseract": true|false}`.
- `POST /ocr` : multipart, champ `file` (PNG, JPEG ou TIFF, une seule page) et champ `lang`
  (`fra` par défaut ; liste blanche : `fra`, `eng`, `fra+eng`).
  Réponse : `{"text": str, "confidence": float | null}` (confiance 0..1, moyenne des mots
  pondérée par leur longueur, mots de confiance -1 ignorés).

Erreurs JSON `{"detail": ...}` sans trace : 400 (image illisible, langue refusée, TIFF
multi-pages), 413 (plus de 20 Mo ou plus de 10 000 px), 415 (type réel non pris en charge),
503 (moteur absent ou file d'attente saturée), 504 (délai de 60 s dépassé), 500 (autre).

## Exécution

Tesseract est lancé avec `subprocess.run` sans shell, image sur stdin, sortie `tsv` ; un seul OCR
à la fois par worker uvicorn (sémaphore). Pour augmenter le débit, ajouter des réplicas.

```
docker compose --profile ocr up --build ocr
```

Le service `ocr` (profil `ocr` de `compose.yaml`) est sur le réseau `ai_egress`, avec le même
durcissement que les autres (lecture seule, `cap_drop: ALL`, `no-new-privileges`, tmpfs `/tmp`).

## Configuration côté application

```
CRAG_OCR_PROVIDER=tesseract_http
CRAG_OCR_BASE_URL=http://ocr:8080
CRAG_AI_ALLOWED_HOSTS=ocr   # ajouter l'hôte à la liste autorisée
```

## Limites

- Une page par requête ; pas de TIFF multi-pages ; pas de PDF (le worker rasterise avant).
- Aucune authentification : ne jamais exposer le port hors du réseau Docker interne.
- Qualité limitée sur scans dégradés, tableaux et manuscrits (voir `bench/ocr/protocol.md`).
- Options Tesseract `--psm 3`, `--oem 1`, `stdin`/`stdout` et `OMP_THREAD_LIMIT` marquées
  « à vérifier » dans `app.py` tant qu'elles n'ont pas été confirmées sur une installation réelle.
- Taille de requête : placer aussi une limite en amont si le service est derrière un proxy.

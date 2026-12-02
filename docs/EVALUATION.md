# Évaluation du RAG — Contract RAG

> Rédigé le 2026-12-03. Sources : `scripts/run_eval.py`, `src/contract_rag/evaluation/` (`dataset.py`, `metrics.py`,
> `runner.py`), `tests/eval/build_dataset.py`, `tests/fixtures/fake_contracts.py`, `configs/dev-mistral.env`.
> Les effectifs ci-dessous ont été **recalculés** en exécutant le générateur et `build_dataset` à cette date.

## 1. Objet

Ce guide décrit comment mesurer la qualité du RAG (recherche, réponses citées, refus, valeurs, latences), avec quel
jeu de questions, quelles métriques et quelles cibles, et ce qui reste à mesurer. Il ne mesure ni l'extraction
structurée du lot 5 ni les comparaisons du lot 6 : aucune de ces métriques n'est implémentée dans `run_eval`.

## 2. Jeu d'évaluation synthétique

### 2.1 Corpus

Généré de façon déterministe par `generate_corpus(corpus, n=20, seed=42)` (`tests/fixtures/fake_contracts.py`).
Toutes les données sont **fictives**.

| Élément | Effectif |
|---|---|
| Documents générés | 20 |
| dont contrats | 17 |
| dont avenants | 2 (rattachés à des contrats du corpus) |
| dont bordereau | 1 |
| Doublon exact | 1 (exclu des questions) |

Le corpus contient aussi des PDF numériques, des DOCX, un bordereau des prix en tableau et une page scannée
(image sans texte natif).

### 2.2 Construction des questions

`build_dataset(specs)` (`tests/eval/build_dataset.py`) est déterministe, à partir de la vérité terrain du générateur.

**Questions répondables.** Au plus 15 documents sont retenus (`MAX_DOCS = 15`), avenants en premier. Pour chacun :

- une question sur le délai d'exécution (catégorie `delai`) ;
- une question sur le montant hors taxes (`montant`) ;
- une question sur une clause, choisie parmi les rubriques de `_TOPICS` (`clause`) : pénalités, retenue de garantie,
  caution, paiement, révision des prix, avance, réception, résiliation, assurances, décompte.

Chaque question renvoie au fichier attendu (`expected_filename`), à l'article attendu (`expected_articles`) et,
si possible, à une valeur attendue (`expected_values`).

**Questions non répondables** (`answerable = false`, aucun fichier attendu) :

- `marche_inexistant` (4) : numéros de marché absents du corpus ;
- `clause_absente` (7) : clauses dont aucun mot-clé ne figure dans le texte du corpus ;
- `hors_corpus` (5) : questions sans rapport avec les contrats (cours, météo, personnel…).

### 2.3 Effectifs mesurés

Exécution de `build_dataset` à la date de rédaction :

| Catégorie | Effectif | Répondable |
|---|---|---|
| delai | 15 | oui |
| montant | 15 | oui |
| clause | 15 | oui |
| clause_absente | 7 | non |
| hors_corpus | 5 | non |
| marche_inexistant | 4 | non |
| **Total** | **61** | 45 répondables, **16** non répondables |

**Écart à trancher.** L'énoncé de référence annonce 60 questions dont 15 non répondables. Le code produit 61 questions dont
16 non répondables (4 marchés inexistants + 7 clauses absentes + 5 hors corpus). Le document retient les chiffres du
code ; l'énoncé de référence ou le code doit être aligné.

### 2.4 Format

`src/contract_rag/evaluation/dataset.py` : fichier JSON UTF-8, champ `version` (actuellement `"1"`) et liste
`questions` (`id`, `question`, `answerable`, `expected_filename`, `expected_articles`, `expected_values`, `category`).
Le fichier produit est écrit dans `<out>/dataset.json` par `run_eval`.

## 3. Métriques et cibles

Définitions d'après `src/contract_rag/evaluation/metrics.py` :

| Métrique | Calcul | Périmètre |
|---|---|---|
| Recall@k (k = 1, 5, 10) | part des questions où l'un des k premiers passages provient du bon fichier et, si un article est attendu, du bon article | répondables |
| MRR | moyenne de 1/rang du premier bon passage dans le top-10 (0 si absent) | répondables |
| Exactitude des citations | toutes les citations proviennent du bon fichier, et au moins une du bon article | répondables, réponse évaluée |
| Exactitude des valeurs | toutes les valeurs attendues (normalisées : sans espaces, sans accents, virgule → point) figurent dans la réponse | répondables ayant une valeur attendue |
| Refus correct | `found` faux pour les non répondables, vrai pour les répondables | non répondables |
| Faux refus | part des répondables pour lesquelles `found` est faux | répondables |
| Latences | p50 et p95 de la recherche et de la réponse, par question | toutes |

Cibles codées dans `runner.py` (lot 3) :

| Métrique | Cible |
|---|---|
| Recall@10 | ≥ 85 % |
| Exactitude des citations | ≥ 90 % |
| Refus correct | ≥ 90 % |

Les autres métriques (recall@1 et @5, MRR, exactitude des valeurs, faux refus, latences) n'ont **pas de cible
codée** : les seuils sont **à définir**.

Une question en exception est consignée comme échec (`n_errors`) sans interrompre l'évaluation.

## 4. Commandes

Depuis la racine du dépôt, sur le poste Windows de développement (uv et `pgserver` sont requis) :

**Recherche plein texte seule** (aucun fournisseur d'IA configuré, aucun appel réseau) :

```
uv run --with pgserver python scripts/run_eval.py
```

**Avec un LLM et des embeddings Mistral** (documents fictifs uniquement) :

```
uv run --with pgserver python scripts/run_eval.py --llm --env-file configs/dev-mistral.env
```

Comportement du script :

- Base : `CRAG_DATABASE_URL` si défini, sinon un serveur `pgserver` jetable (supprimé à la fin).
- Corpus généré dans un dossier temporaire, importé sans file d'attente, puis ingéré document par document
  (sans worker).
- Sorties : `data/eval/dataset.json`, `data/eval/report.json`, `data/eval/report.md` (option `--out`).
- Sans `--env-file`, aucun embedding n'est configuré : la recherche est **lexicale seule** (message sur la sortie
  d'erreur).
- **Attention** : `configs/dev-mistral.env` configure aussi les embeddings (`mistral-embed`, dimension 1024). Le passage
  `--env-file` évalue donc la recherche **hybride** avec un vrai modèle d'embeddings, même sans `--llm`. Les chiffres
  plein texte seul s'obtiennent sans `--env-file`.
- La clé Mistral doit être dans `secrets/ai_api_key` (une ligne, jamais commitée). Les noms de modèles sont à vérifier
  sur le compte Mistral. Cette configuration n'est jamais utilisée sur des documents réels.
- Le script doit être lancé depuis la racine du dépôt : les chemins `secrets/...` sont relatifs.

## 5. Résultats déjà mesurés

Recherche **plein texte seule** (corpus fictif, 45 questions répondables) :

| Métrique | Valeur |
|---|---|
| Recall@10 | 100 % |
| Recall@5 | ≈ 91 % |
| MRR | ≈ 0,55 |

Ces chiffres sont ceux communiqués par l'équipe. Le rapport généré (`data/eval/report.md`) n'est pas versionné : à
archiver avec la date, le commit, le contenu de `dataset.json` et la commande exacte utilisée.

## 6. Ce qui reste à mesurer

| Mesure | Pourquoi elle manque | Commande ou condition |
|---|---|---|
| Citations et refus avec un vrai LLM | aucune exécution avec `--llm` n'a été consignée dans le dépôt | `run_eval.py --llm --env-file configs/dev-mistral.env` (dev) ; sur le serveur IA interne en production |
| Recherche hybride avec un vrai modèle d'embeddings | nécessite le fournisseur d'embeddings (Mistral en dev, serveur IA en production) | `run_eval.py --env-file configs/dev-mistral.env` |
| Extraction réelle (15 champs, lot 5) | `run_eval` n'évalue ni l'extraction ni la validation humaine | (à venir) : métriques d'extraction à implémenter |
| OCR réel | le banc `bench/ocr` demande un service et des pages réelles | voir `bench/ocr/protocol.md` ; le service `ocr` doit tourner |
| Latences en conditions réelles | les temps dépendent de la machine et de la charge | à mesurer sur le serveur de production, avec la même charge que les usagers |

## 7. Biais du corpus synthétique

- **Lexique aligné sur les questions.** Les questions reprennent les mêmes gabarits que le générateur (même
  vocabulaire : « délai », « retenue de garantie », « avance forfaitaire »). La recherche lexicale est donc avantagée ;
  le recall mesuré est vraisemblablement optimiste.
- **Vérité terrain produite par le générateur.** Aucune annotation humaine : la question, le fichier et l'article
  attendus viennent des mêmes données.
- **Questions non répondables faciles.** Les « clauses absentes » sont choisies parce que leurs mots-clés sont absents du
  corpus, et les « hors corpus » sont manifestement étrangères : le taux de refus correct est peu représentatif.
- **Documents propres.** Polices et mises en page régulières ; pas de manuscrits, de signatures, de scans dégradés
  ni de tableaux complexes ; une seule page scannée dans tout le corpus.
- **Taille.** 20 documents, 61 questions, une seule graine (`seed=42`) : un écart de quelques points ne signifie rien.
  Les intervalles de confiance ne sont pas calculés.
- **Utilisateur d'évaluation administrateur.** `run_eval` agit avec l'utilisateur `eval-admin@iap.test` (rôle `admin`,
  sans groupe) : le filtrage par ACL n'est **pas** évalué.
- **Un seul fichier attendu par question** : les questions à cheval sur plusieurs documents ne sont pas représentées.

## 8. Constituer un jeu d'évaluation à partir de vrais contrats

Objectif : environ 20 vrais contrats **non confidentiels**, pour remplacer ou compléter le jeu synthétique avant toute
décision de mise en production.

### 8.1 Périmètre et sélection

- Seuls les documents que l'IAP déclare **non confidentiels** sont retenus. La décision revient au propriétaire du
  document, et non à l'équipe technique. En cas de doute, le document est exclu.
- Sélection équilibrée : types (contrat, avenant, bordereau, cahier des charges), formats (PDF numérique, DOCX,
  XLSX, scan), périodes différentes, au moins quelques avenants pour tester les modifications.
- Tenir un inventaire (identifiant interne, type, format, date, justification de la sélection) **hors du dépôt**.

### 8.2 Anonymisation

- Retirer ou remplacer : noms de personnes physiques, coordonnées (téléphones, courriels, adresses personnelles),
  numéros d'identité, relevés d'identité bancaire, signatures, numéros de sécurité sociale.
- Procédure : détection automatique (expressions régulières : courriel, téléphone, RIB/IBAN) puis relecture
  humaine de chaque document. Le contrôle échoue si une seule donnée personnelle subsiste dans l'échantillon relu.
- La table de correspondance éventuelle entre valeurs réelles et valeurs anonymisées est conservée séparément,
  sans copie dans le dépôt.
- Les montants et les dates **ne sont pas** anonymisés : ce sont les valeurs évaluées. Un montant fictif
  changerait la vérité terrain sans bénéfice.

### 8.3 Traitement des données

- Ces documents ne sont **jamais** envoyés à une API externe (y compris Mistral) : l'évaluation sur données réelles
  se fait sur le serveur de production ou un environnement équivalent, avec les fournisseurs internes.
- Le jeu annoté et les fichiers réels restent hors du dépôt (`data/` n'est pas versionné). Seuls le schéma et les
  scripts sont versionnés.

### 8.4 Annotation

Par question :

- `question` : formulation réaliste, de préférence reprise d'une demande de gestionnaire ;
- `answerable` ;
- `expected_filename` et `expected_articles` : numéro d'article tel qu'il est imprimé ;
- `expected_values` : valeur telle qu'elle est imprimée (la normalisation est faite par le code) ;
- `category` : catégorie de la question.

Pour les questions non répondables : formulation proche d'une question répondable (cas difficile), car une question
manifestement hors sujet ne teste rien.

Méthode :

1. Deux annotateurs indépendants, avec un guide écrit (à rédiger).
2. Accord mesuré sur un sous-ensemble commun ; les désaccords sont arbitrés par une troisième personne.
3. Le guide et l'arbitrage sont versionnés avec le jeu.
4. Cibles d'accord et seuil d'acceptation : **à définir**.

### 8.5 Découpage

- Séparer un jeu de **développement** (réglages : `CRAG_RERANK_MIN_SCORE`, poids, nombre de candidats) et un jeu de
  **test** (mesure finale).
- Figer le jeu de test avant tout réglage. Ne jamais régler un paramètre sur le jeu de test.

### 8.6 Critères d'acceptation

Le jeu réel est accepté lorsque :

- au moins 20 documents non confidentiels, couvrant les types et formats de la section 8.1 ;
- chaque question est annotée par deux personnes et les désaccords sont arbitrés ;
- l'échantillon relu ne contient aucune donnée personnelle (section 8.2) ;
- le jeu est versionné (`version` différente de `"1"`) avec son guide et son inventaire, hors du dépôt ;
- les métriques du lot 3 sont mesurées sur le jeu de test, sur le serveur cible, avec le même modèle que
  la production, et le rapport est archivé.

Les cibles de la section 3 ont été fixées pour le jeu synthétique. Elles doivent être **reconfirmées** sur le jeu
réel avant d'être considérées comme des critères de mise en production.

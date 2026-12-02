# Intégration Open WebUI (v0.13.4)

Open WebUI n'est pas modifié : on colle deux fichiers dans son interface d'administration.

> La documentation officielle (docs.openwebui.com) n'était pas accessible lors de l'écriture :
> la structure Pipe/Tools suit les conventions connues et reste **à vérifier** sur v0.13.4.

## Installation

1. Admin → Functions → « + » → coller `functions/contract_pipe.py` → enregistrer, activer.
2. Admin → Tools → « + » → coller `tools/contract_tools.py` → enregistrer.
3. Renseigner les Valves de chacun : `API_BASE_URL` (défaut `http://api:8000`),
   `IDENTITY_SECRET`, `TOKEN_ISSUER` (`open-webui`), `TOKEN_AUDIENCE` (`contract-rag`),
   `TIMEOUT_SECONDS` (120).
4. Le modèle « Assistant Contrats » apparaît dans la liste des modèles ; activer le Tool sur
   le modèle voulu pour la recherche, la liste et l'import.

## Sécurité

- `IDENTITY_SECRET` = contenu du fichier `secrets/identity_token_secret`. Les Valves sont
  modifiables par les administrateurs seulement.
- **Interdire aux utilisateurs la création de Tools/Functions** (Admin → Users → Permissions) :
  un Tool écrit par un utilisateur pourrait lire le secret ou forger une identité.
- `ENABLE_SIGNUP=false`.
- Chaque appel porte un JWT HS256 de 60 s (iss, aud, sub, email, name, owui_role). Les droits
  sont décidés par le backend, jamais par Open WebUI.
- Le jeton et les traces ne sont jamais affichés ; les erreurs 5xx/délai donnent un message générique.

## RAG natif

Désactiver le RAG natif d'Open WebUI pour ces modèles (pas de base de connaissances, pas
d'injection de fichiers en contexte) : la recherche passe uniquement par le backend, qui applique les ACL.

## Limites et points à vérifier

- Signature de `pipe()` et format de l'événement de statut `__event_emitter__` : à vérifier.
- `__files__` : le Tool cherche `file.path` (ou `path`) ; si le chemin local n'est pas présent
  ou lisible depuis le processus Open WebUI, l'import échoue avec un message explicite. À vérifier.
- Open WebUI peut traiter lui-même les fichiers joints (extraction) avant l'appel du Tool.
- Le Markdown renvoyé est affiché tel quel, sans interprétation.

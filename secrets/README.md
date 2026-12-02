# Secrets

Ce dossier contient les secrets lus par Docker Compose (`file:`). **Rien ici n'est versionné**, sauf ce fichier
(voir `.gitignore`).

## Fichiers

| Fichier                  | Usage                                              |
|--------------------------|----------------------------------------------------|
| `db_superuser_password`  | Superuser PostgreSQL `postgres` (init uniquement)  |
| `db_owner_password`      | Rôle `rag_owner` (migrations)                      |
| `db_app_password`        | Rôle `rag_app` (API et worker)                     |
| `identity_token_secret`  | Signature des jetons d'identité                    |
| `download_url_secret`    | Signature des URL de téléchargement                |
| `openwebui_secret_key`   | Clé secrète Open WebUI (valeur source)             |
| `openwebui.env`          | `WEBUI_SECRET_KEY=...` (lu par `env_file`)         |

## Génération

```
uv run python scripts/gen_secrets.py
```

Le script ne crée que les fichiers manquants, n'écrase jamais un fichier existant et n'affiche aucune valeur.
Chaque secret est généré avec `secrets.token_urlsafe(48)`.

Attention : `db_superuser_password`, `db_owner_password` et `db_app_password` ne sont appliqués par le script
d'init qu'au **premier** démarrage de PostgreSQL. Changer le fichier ensuite ne change pas le mot de passe en base.

## Droits

- Sous Linux : `chmod 0600` et propriétaire = l'utilisateur qui lance Compose (le script applique 0600).
- Sous Windows : les droits POSIX ne s'appliquent pas ; s'assurer que le dossier est réservé à l'utilisateur.
- Les secrets `file:` de Compose (hors Swarm) sont montés avec le propriétaire et les droits de l'hôte. Les
  conteneurs tournent en uid 10001 (application) et uid 999 (PostgreSQL) : en prod, il faut donc rendre chaque fichier
  lisible par l'uid concerné, par exemple avec des ACL :
  `setfacl -m u:10001:r secrets/identity_token_secret secrets/download_url_secret`
  `setfacl -m u:10001:r,u:999:r secrets/db_owner_password secrets/db_app_password`
  `setfacl -m u:999:r secrets/db_superuser_password`
  (uid 999 pour l'image pgvector : à vérifier). Éviter 0644 / 0444.
- SELinux enforcing : le montage des secrets peut nécessiter un étiquetage adapté. à vérifier sur Rocky Linux 10.1.
- Certificats TLS (`./tls/server.crt`, `server.key`) : la clé doit être lisible par l'utilisateur de nginx-unprivileged
  (uid 101, à vérifier).

## Clé d'API des fournisseurs IA (`ai_api_key`)

Créé VIDE par `scripts/gen_secrets.py`. Les API internes sans authentification n'en ont pas
besoin. Si le serveur IA (vLLM, TEI) exige une clé, écrire la clé seule, sur une ligne, dans
`secrets/ai_api_key`. Un fichier vide signifie « aucune clé » (aucun en-tête Authorization).
En développement avec Mistral, ce même fichier contient la clé Mistral (documents fictifs
uniquement).

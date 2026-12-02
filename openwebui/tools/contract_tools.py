"""
title: Outils Contrats
author: Contract RAG
description: Recherche, liste et import de documents dans le service Contract RAG.
version: 0.1.0
requirements:
"""

# Structure Tools (class Tools, Valves, __user__, __files__) non confirmée dans la doc
# officielle (docs.openwebui.com inaccessible lors de l'écriture) : à vérifier sur v0.13.4.

import asyncio
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from pydantic import BaseModel, Field

_DENIED = "Accès refusé par le service des contrats."
_GENERIC = "Le service des contrats est momentanément indisponible. Réessayez plus tard."
_DETAIL_CODES = {404, 409, 413, 415, 422}
_KINDS = ("contrat", "avenant", "annexe", "bordereau", "cahier_charges", "proces_verbal", "autre")


class ServiceError(Exception):
    """Erreur destinée à l'utilisateur (message déjà nettoyé)."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_identity_token(
    secret: str, issuer: str, audience: str, user: dict | None, now: int | None = None
) -> str:
    """Fabrique le JWT HS256 d'identité (60 s) à partir de l'utilisateur Open WebUI."""
    if not user or not user.get("id") or not user.get("email"):
        raise ServiceError("Utilisateur Open WebUI non identifié : requête refusée.")
    if not secret:
        raise ServiceError(
            "La Valve IDENTITY_SECRET n'est pas renseignée : demandez à un administrateur "
            "de la configurer."
        )
    iat = int(time.time()) if now is None else now
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": str(user["id"]),
        "email": user["email"],
        "name": user.get("name", "") or "",
        "iat": iat,
        "exp": iat + 60,
    }
    if user.get("role") is not None:
        claims["owui_role"] = user.get("role")
    header = {"alg": "HS256", "typ": "JWT"}
    signing = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    )
    sig = hmac.new(secret.encode(), signing.encode("ascii"), hashlib.sha256).digest()
    return signing + "." + _b64url(sig)


def _detail_message(raw: bytes) -> str | None:
    try:
        detail = json.loads(raw.decode("utf-8", "replace")).get("detail")
    except (ValueError, AttributeError):
        return None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, list):
        parts = [str(d.get("msg", "")) for d in detail if isinstance(d, dict)]
        text = " ; ".join(p for p in parts if p)
        return text or None
    return None


def _request_sync(url: str, data: bytes | None, headers: dict[str, str], timeout: float) -> Any:
    if not url.lower().startswith(("http://", "https://")):
        raise ServiceError("API_BASE_URL invalide (http:// ou https:// attendu).")
    req = urllib.request.Request(url, data=data, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            body = exc.read()
        except Exception:
            body = b""
        if status in (401, 403):
            raise ServiceError(_DENIED) from None
        if status in _DETAIL_CODES:
            raise ServiceError(_detail_message(body) or _GENERIC) from None
        raise ServiceError(_GENERIC) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise ServiceError(_GENERIC) from None


def _read_file(path: str) -> bytes:
    with open(path, "rb") as fh:  # noqa: PTH123
        return fh.read()


def _encode_multipart(
    fields: dict[str, str], filename: str, content: bytes, content_type: str
) -> tuple[bytes, str]:
    boundary = "----contractrag" + uuid.uuid4().hex
    out = bytearray()
    for key, value in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'.encode()
        out += value.encode("utf-8") + b"\r\n"
    safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
    out += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{safe_name}"\r\nContent-Type: {content_type}\r\n\r\n'
    ).encode()
    out += content + f"\r\n--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _excerpt(text: str, limit: int = 400) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _find_path(item: dict) -> str | None:
    """Chemin local d'un fichier joint ; structure de __files__ à vérifier."""
    candidates = []
    inner = item.get("file")
    if isinstance(inner, dict):
        candidates += [inner.get("path"), (inner.get("meta") or {}).get("path")]
    candidates.append(item.get("path"))
    for cand in candidates:
        if isinstance(cand, str) and cand and os.path.isfile(cand):  # noqa: PTH113
            return cand
    return None


def _file_name(item: dict) -> str:
    inner = item.get("file") if isinstance(item.get("file"), dict) else {}
    return str(
        inner.get("filename")
        or item.get("name")
        or os.path.basename(_find_path(item) or "")
        or "document"
    )


class Tools:
    class Valves(BaseModel):
        API_BASE_URL: str = Field(default="http://api:8000", description="URL du backend")
        IDENTITY_SECRET: str = Field(default="", description="Secret HS256 partagé (admin)")
        TOKEN_ISSUER: str = Field(default="open-webui", description="Claim iss")
        TOKEN_AUDIENCE: str = Field(default="contract-rag", description="Claim aud")
        TIMEOUT_SECONDS: int = Field(default=120, description="Délai maximal des appels")
        PUBLIC_URL: str = Field(
            default="", description="URL publique (https://…) pour les liens de téléchargement"
        )

    def __init__(self) -> None:
        self.valves = self.Valves()

    async def _call(
        self,
        user: dict | None,
        method: str,
        path: str,
        payload: dict | None = None,
        raw: tuple[bytes, str] | None = None,
    ) -> Any:
        token = make_identity_token(
            self.valves.IDENTITY_SECRET, self.valves.TOKEN_ISSUER, self.valves.TOKEN_AUDIENCE, user
        )
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if raw is not None:
            data, headers["Content-Type"] = raw
        url = self.valves.API_BASE_URL.rstrip("/") + path
        return await asyncio.to_thread(
            _request_sync, url, data, headers, float(self.valves.TIMEOUT_SECONDS)
        )

    async def search_contracts(self, query: str, __user__: dict | None = None) -> str:
        """
        Recherche des passages pertinents dans les contrats auxquels l'utilisateur a accès.
        Utiliser pour retrouver une clause, un article ou une mention précise.
        :param query: Texte de la recherche (mots-clés ou phrase).
        :return: Les 8 meilleurs passages (titre, article, pages, extrait) en Markdown.
        """
        if not (query or "").strip():
            return "Précisez le texte à rechercher."
        try:
            res = await self._call(
                __user__, "POST", "/v1/search", {"query": query.strip(), "filters": {}, "limit": 8}
            )
        except ServiceError as exc:
            return str(exc)
        hits = (res.get("hits") or [])[:8]
        if not hits:
            return "Aucun passage trouvé."
        blocks = []
        for i, h in enumerate(hits, 1):
            head = f"**{i}. {h.get('document_title') or h.get('original_filename') or ''}**"
            if h.get("article_ref"):
                head += f" — Article {h['article_ref']}"
            if h.get("page_start") is not None:
                end = h.get("page_end")
                head += f" — p. {h['page_start']}" + (
                    f"–{end}" if end not in (None, h["page_start"]) else ""
                )
            blocks.append(f"{head}\n> {_excerpt(h.get('content', ''))}")
        return "\n\n".join(blocks)

    async def list_documents(self, __user__: dict | None = None) -> str:
        """
        Liste les documents accessibles avec leur type et leur statut de traitement
        (en attente, en cours, indexé, en erreur...).
        :return: Liste Markdown des documents.
        """
        try:
            docs = await self._call(__user__, "GET", "/v1/documents?limit=100")
        except ServiceError as exc:
            return str(exc)
        if not docs:
            return "Aucun document."
        lines = []
        for d in docs:
            line = f"- {d.get('title') or d.get('original_filename')} ({d.get('kind')}) : "
            line += str(d.get("status"))
            if d.get("status_detail"):
                line += f" — {d['status_detail']}"
            lines.append(line)
        return "\n".join(lines)

    async def find_contracts(
        self,
        contractor: str = "",
        amount_ht_min: str = "",
        amount_ht_max: str = "",
        signed_from: str = "",
        signed_to: str = "",
        __user__: dict | None = None,
    ) -> str:
        """
        Recherche transversale des marchés par critères structurés (valeurs extraites).
        :param contractor: Partie du nom de l'entreprise titulaire (facultatif).
        :param amount_ht_min: Montant HT minimal en dinars, chiffres seuls (facultatif).
        :param amount_ht_max: Montant HT maximal en dinars, chiffres seuls (facultatif).
        :param signed_from: Date de signature minimale au format AAAA-MM-JJ (facultatif).
        :param signed_to: Date de signature maximale au format AAAA-MM-JJ (facultatif).
        :return: Tableau Markdown des marchés trouvés avec leurs valeurs clés.
        """
        facts: dict[str, str] = {}
        for key, value in (
            ("contractor", contractor),
            ("amount_ht_min", amount_ht_min),
            ("amount_ht_max", amount_ht_max),
            ("signed_from", signed_from),
            ("signed_to", signed_to),
        ):
            if value and value.strip():
                facts[key] = value.strip()
        try:
            rows = await self._call(__user__, "POST", "/v1/contracts/search", {"facts": facts})
        except ServiceError as exc:
            return str(exc)
        if not rows:
            return "Aucun marché ne correspond à ces critères."

        def cell(row: dict, name: str) -> str:
            fact = (row.get("facts") or {}).get(name) or {}
            text = str(fact.get("value_text") or "—").replace("|", "\\|")
            return text if fact.get("status") != "pending" else f"{text} (à valider)"

        lines = [
            "| Document | N° | Titulaire | Montant HT | Délai | Signature |",
            "|---|---|---|---|---|---|",
        ]
        for row in rows[:50]:
            title = str(row.get("title", "")).replace("|", "\\|")
            lines.append(
                f"| {title} | {cell(row, 'contract_number')} | {cell(row, 'contractor')} | "
                f"{cell(row, 'amount_ht')} | {cell(row, 'duration')} | {cell(row, 'signed_date')} |"
            )
        return "\n".join(lines)

    def _download_line(self, payload: dict) -> str:
        report = payload.get("report") or {}
        url = str(report.get("download_url") or "")
        if not url:
            return ""
        if url.startswith("/"):
            url = self.valves.PUBLIC_URL.rstrip("/") + url
        return f"\n\n[Télécharger le fichier Excel]({url}) (lien valable 10 minutes)"

    def _resolve_error(self, exc: "ServiceError") -> str:
        return f"{exc} — précisez le document (nom de fichier ou numéro exact)."

    async def compare_contracts(
        self, documents: str, export_excel: bool = True, __user__: dict | None = None
    ) -> str:
        """
        Compare les valeurs clés (montants, délais, taux, garanties) de plusieurs marchés.
        Les écarts sont calculés par l'application, jamais estimés.
        :param documents: Noms de fichiers ou numéros de marchés séparés par des points-virgules
            (le premier sert de référence), ex. "IAP-EP-2025-013; IAP-EP-2025-014".
        :param export_excel: Produire aussi un fichier Excel téléchargeable.
        :return: Tableau Markdown des écarts et, le cas échéant, lien de téléchargement.
        """
        refs = [d.strip() for d in documents.split(";") if d.strip()]
        if len(refs) < 2:
            return "Indiquez au moins deux documents séparés par « ; »."
        try:
            payload = await self._call(
                __user__, "POST", "/v1/compare/fields", {"documents": refs, "export": export_excel}
            )
        except ServiceError as exc:
            return self._resolve_error(exc)
        cmp = payload.get("comparison") or {}
        docs = cmp.get("documents") or []
        header = "| Champ | " + " | ".join(str(d.get("title", "")) for d in docs) + " |"
        lines = [header, "|---" * (len(docs) + 1) + "|"]
        for row in cmp.get("rows") or []:
            cells = []
            for cell in row.get("cells") or []:
                value = (cell.get("value") or {}).get("value_text") or "—"
                dev = cell.get("deviation") or {}
                if dev.get("comparable") and dev.get("relative_pct") is not None:
                    value += f" ({float(dev['relative_pct']):+.2f} %)"
                if cell.get("uncertain"):
                    value += " ⚠"
                cells.append(str(value).replace("|", "\\|"))
            lines.append(f"| {row.get('label', row.get('field'))} | " + " | ".join(cells) + " |")
        notes = "\n".join(f"- {w}" for w in cmp.get("warnings") or [])
        legend = "\n\n⚠ = valeur à vérifier (déduite, calculée, non validée ou peu sûre)."
        return (
            "\n".join(lines)
            + legend
            + (f"\n\n{notes}" if notes else "")
            + self._download_line(payload)
        )

    async def compare_bordereaux(
        self,
        document_a: str,
        document_b: str,
        export_excel: bool = True,
        __user__: dict | None = None,
    ) -> str:
        """
        Compare ligne à ligne les bordereaux de prix de deux documents (quantités, prix
        unitaires, montants), avec appariement des désignations.
        :param document_a: Nom de fichier ou numéro du document de référence.
        :param document_b: Nom de fichier ou numéro du document comparé.
        :param export_excel: Produire aussi un fichier Excel téléchargeable.
        :return: Synthèse Markdown et, le cas échéant, lien de téléchargement.
        """
        try:
            payload = await self._call(
                __user__,
                "POST",
                "/v1/compare/bordereaux",
                {"document_a": document_a, "document_b": document_b, "export": export_excel},
            )
        except ServiceError as exc:
            return self._resolve_error(exc)
        cmp = payload.get("comparison") or {}
        total = cmp.get("total_deviation") or {}
        summary = [
            f"- Total A : {cmp.get('total_a')} {cmp.get('currency') or ''}",
            f"- Total B : {cmp.get('total_b')} {cmp.get('currency') or ''}",
            f"- Écart : {total.get('absolute')} ({total.get('relative_pct')} %)",
            f"- Lignes appariées : {cmp.get('matched')}, à vérifier : {cmp.get('uncertain')}, "
            f"seulement A : {cmp.get('only_a')}, seulement B : {cmp.get('only_b')}",
        ]
        notes = "\n".join(f"- {w}" for w in cmp.get("warnings") or [])
        return "\n".join(summary) + (f"\n\n{notes}" if notes else "") + self._download_line(payload)

    async def consolidated_contract(
        self, document: str, at_date: str = "", __user__: dict | None = None
    ) -> str:
        """
        État consolidé d'un marché à une date : montant et délai après avenants validés,
        avec la chronologie des modifications et leurs sources.
        :param document: Nom de fichier ou numéro du marché de base.
        :param at_date: Date au format AAAA-MM-JJ (aujourd'hui si vide).
        :return: Synthèse Markdown de l'état consolidé.
        """
        try:
            found = await self._call(
                __user__, "POST", "/v1/contracts/search", {"facts": {}, "text": None, "limit": 500}
            )
        except ServiceError as exc:
            return str(exc)
        ref = document.strip().lower()
        matches = [
            r
            for r in found or []
            if ref in str(r.get("original_filename", "")).lower()
            or ref in str(r.get("title", "")).lower()
        ]
        bases = [r for r in matches if r.get("kind") != "avenant"] or matches
        if len(bases) != 1:
            names = ", ".join(str(r.get("original_filename")) for r in bases[:5]) or "aucun"
            return f"Précisez le marché : {len(bases)} document(s) correspondent ({names})."
        query = f"?at={at_date.strip()}" if at_date.strip() else ""
        try:
            payload = await self._call(
                __user__, "GET", f"/v1/contracts/{bases[0]['document_id']}/consolidated{query}"
            )
        except ServiceError as exc:
            return str(exc)
        state = payload.get("state") or {}
        lines = [
            f"**{bases[0].get('title')}** — état au {state.get('as_of')}",
            f"- Montant HT : {state.get('amount_ht') or '—'} {state.get('currency') or ''}",
            f"- Délai : {state.get('duration_days') or '—'} jours"
            + (" (approximation)" if state.get("duration_approx") else ""),
        ]
        for entry in state.get("timeline") or []:
            lines.append(
                f"- {entry.get('effective_date')} — avenant n° {entry.get('amendment_number')} : "
                f"{entry.get('field')} {entry.get('before')} → {entry.get('after')}"
                f" (p. {entry.get('page_no') or '?'})"
            )
        if payload.get("pending_reviews"):
            lines.append(
                f"\n⚠ {payload['pending_reviews']} élément(s) d'avenant en attente de validation "
                "ne sont pas pris en compte."
            )
        for warning in state.get("warnings") or []:
            lines.append(f"- {warning}")
        return "\n".join(lines)

    async def list_projects(self, __user__: dict | None = None) -> str:
        """
        Liste les projets accessibles (code et nom), utile avant d'importer un document.
        :return: Liste Markdown des projets.
        """
        try:
            projects = await self._call(__user__, "GET", "/v1/projects")
        except ServiceError as exc:
            return str(exc)
        if not projects:
            return "Aucun projet accessible."
        return "\n".join(f"- {p.get('code')} : {p.get('name')}" for p in projects)

    async def import_document(
        self,
        project_code: str,
        kind: str,
        __user__: dict | None = None,
        __files__: list | None = None,
    ) -> str:
        """
        Importe dans un projet le dernier fichier joint à la conversation.
        :param project_code: Code du projet cible (voir list_projects).
        :param kind: Type : contrat, avenant, annexe, bordereau,
            cahier_charges, proces_verbal ou autre.
        :return: Résultat de l'import.
        """
        kind = (kind or "").strip().lower()
        if kind not in _KINDS:
            return "Type inconnu. Valeurs possibles : " + ", ".join(_KINDS) + "."
        if not __files__:
            return "Aucun fichier joint à la conversation."
        item = __files__[-1]
        path = _find_path(item) if isinstance(item, dict) else None
        if not path:
            return (
                "Impossible de retrouver le fichier joint sur le serveur Open WebUI "
                "(chemin local introuvable). Importez-le par un autre moyen."
            )
        try:
            projects = await self._call(__user__, "GET", "/v1/projects")
            match = [
                p
                for p in projects
                if str(p.get("code", "")).lower() == (project_code or "").strip().lower()
            ]
            if not match:
                return f"Projet « {project_code} » introuvable parmi vos projets accessibles."
            content = await asyncio.to_thread(_read_file, path)
            name = _file_name(item)
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            raw = _encode_multipart(
                {"project_id": str(match[0]["id"]), "kind": kind}, name, content, ctype
            )
            res = await self._call(__user__, "POST", "/v1/documents", raw=raw)
        except (ServiceError, OSError) as exc:
            return str(exc) if isinstance(exc, ServiceError) else "Lecture du fichier impossible."
        if res.get("duplicate"):
            return f"Ce document existe déjà (doublon) : {name}."
        return (
            f"Document « {name} » importé dans le projet {match[0]['code']} ; traitement en cours."
        )

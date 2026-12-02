"""Commandes d'exploitation.

``python -m contract_rag.cli migrate`` :
    migrations Alembic + schéma Procrastinate (rôle propriétaire)
``python -m contract_rag.cli mint-token`` :
    jeton d'identité de test/administration (affiché sur stdout)
``python -m contract_rag.cli import-dir --project CODE --dir DOSSIER --as EMAIL`` :
    import en masse (mêmes contrôles que l'API), puis mise en file de l'ingestion
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

import psycopg
from alembic import command
from alembic.config import Config
from procrastinate import PsycopgConnector
from procrastinate.schema import SchemaManager

from contract_rag.auth.identity_token import mint_identity_token
from contract_rag.core.config import get_settings

_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config() -> Config:
    # Dans l'image Docker, alembic.ini et migrations/ sont copiés à la racine de l'application.
    ini = _ROOT / "alembic.ini"
    if not ini.exists():
        ini = Path.cwd() / "alembic.ini"
    cfg = Config(str(ini))
    cfg.set_main_option("script_location", str(ini.parent / "migrations"))
    return cfg


async def _apply_procrastinate_schema(conninfo: str) -> bool:
    """Applique le schéma Procrastinate s'il est absent. Renvoie True si appliqué."""
    async with await psycopg.AsyncConnection.connect(conninfo) as conn:
        cur = await conn.execute("SELECT to_regclass('public.procrastinate_jobs') IS NOT NULL")
        row = await cur.fetchone()
        if row and row[0]:
            return False
    connector = PsycopgConnector(conninfo=conninfo)
    await connector.open_async()
    try:
        await SchemaManager(connector).apply_schema_async()
    finally:
        await connector.close_async()
    return True


def migrate() -> int:
    settings = get_settings()
    command.upgrade(_alembic_config(), "head")
    # psycopg asynchrone exige une boucle « selector » sous Windows (poste de dev).
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    applied = asyncio.run(
        _apply_procrastinate_schema(settings.psycopg_conninfo(migration=True)),
        loop_factory=loop_factory,
    )
    print("migrations appliquées ; schéma Procrastinate", "créé" if applied else "déjà présent")
    # Les migrations de version de Procrastinate (montées de version) sont à appliquer
    # manuellement depuis SchemaManager.get_migrations_path() : procédure dans docs/OPERATIONS.md.
    return 0


def mint_token(email: str, subject: str, name: str, ttl: int) -> int:
    print(
        mint_identity_token(
            get_settings(), subject=subject, email=email, name=name, ttl_seconds=ttl
        )
    )
    return 0


def _run_async(coro: Any) -> Any:
    # psycopg asynchrone exige une boucle « selector » sous Windows (poste de dev).
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    return asyncio.run(coro, loop_factory=loop_factory)


def import_dir(directory: Path, project: str, actor: str, kind: str) -> int:
    from contract_rag.documents.models import DocumentKind
    from contract_rag.ingestion.bulk import import_directory
    from contract_rag.worker import app

    async def _go() -> int:
        async with app.open_async():
            report = await import_directory(
                directory,
                project_code=project,
                actor_email=actor,
                settings=get_settings(),
                kind=DocumentKind(kind),
            )
        print(
            f"créés : {len(report.created)}  doublons : {len(report.duplicates)}  "
            f"rejetés : {len(report.rejected)}  ignorés : {len(report.skipped)}  "
            f"non mis en file : {len(report.not_enqueued)}"
        )
        for name, reason in report.rejected:
            print(f"  rejeté  {name} : {reason}")
        return 1 if report.rejected else 0

    result: int = _run_async(_go())
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="contract_rag.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate", help="appliquer les migrations")
    mt = sub.add_parser("mint-token", help="émettre un jeton d'identité (tests/administration)")
    mt.add_argument("--email", required=True)
    mt.add_argument("--subject", required=True, help="identifiant Open WebUI de l'utilisateur")
    mt.add_argument("--name", default="")
    mt.add_argument("--ttl", type=int, default=60)
    imp = sub.add_parser("import-dir", help="importer les PDF/DOCX d'un dossier")
    imp.add_argument("--project", required=True, help="code du projet")
    imp.add_argument("--dir", required=True, type=Path)
    imp.add_argument("--as", dest="actor", required=True, help="e-mail d'un admin/gestionnaire")
    imp.add_argument("--kind", default="autre")
    args = parser.parse_args(argv)
    if args.cmd == "migrate":
        return migrate()
    if args.cmd == "import-dir":
        return import_dir(args.dir, args.project, args.actor, args.kind)
    return mint_token(args.email, args.subject, args.name, args.ttl)


if __name__ == "__main__":
    sys.exit(main())

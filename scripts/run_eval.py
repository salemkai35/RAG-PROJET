"""Évalue le RAG sur un corpus fictif généré, importé et indexé dans une base jetable.

Usage : ``uv run --with pgserver python scripts/run_eval.py [--llm] [--out data/eval]``

* base : ``CRAG_DATABASE_URL`` si défini, sinon serveur ``pgserver`` jetable ;
* sans ``--llm``, seule la recherche est évaluée ;
* aucun appel réseau si aucun fournisseur d'IA n'est configuré (``CRAG_*``).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contract_rag.evaluation.dataset import save_dataset  # noqa: E402

EVAL_PROJECT = "EVAL"
EVAL_EMAIL = "eval-admin@iap.test"


def _with_db(url: str, dbname: str) -> str:
    return urlsplit(url)._replace(path=f"/{dbname}").geturl()


def _prepare_database() -> tuple[Any | None, str | None]:
    """Configure ``CRAG_DATABASE_URL`` ; renvoie (serveur pgserver, répertoire) à nettoyer."""
    if os.environ.get("CRAG_DATABASE_URL"):
        return None, None
    try:
        import pgserver  # type: ignore[import-not-found]
    except ImportError:
        raise SystemExit(
            "CRAG_DATABASE_URL absent et pgserver indisponible : "
            "lancer avec `uv run --with pgserver python scripts/run_eval.py`"
        ) from None
    import psycopg

    datadir = tempfile.mkdtemp(prefix="crag-eval-pg-")
    server = pgserver.get_server(datadir, cleanup_mode="delete")
    admin_url: str = server.get_uri()
    name = f"crag_eval_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    os.environ["CRAG_DATABASE_URL"] = _with_db(admin_url, name)
    return server, datadir


async def _seed_user() -> Any:
    """Crée le projet EVAL et un utilisateur admin ; renvoie le CurrentUser."""
    from contract_rag.auth.models import User, UserRole
    from contract_rag.auth.principal import CurrentUser
    from contract_rag.core.db import get_sessionmaker
    from contract_rag.documents.models import Project

    async with get_sessionmaker()() as s:
        s.add(Project(code=EVAL_PROJECT, name="Évaluation RAG"))
        user = User(email=EVAL_EMAIL, display_name="Évaluation", role=UserRole.ADMIN)
        s.add(user)
        await s.commit()
        return CurrentUser(user.id, user.email, user.display_name, user.role, frozenset())


def _write_outputs(out: Path, dataset: Any, report: Any, markdown: str) -> None:
    out.mkdir(parents=True, exist_ok=True)
    save_dataset(dataset, out / "dataset.json")
    (out / "report.json").write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(markdown, encoding="utf-8")


async def _amain(args: argparse.Namespace, corpus: Path) -> int:
    from sqlalchemy import select
    from tests.eval.build_dataset import build_dataset
    from tests.fixtures.fake_contracts import generate_corpus

    from contract_rag.ai import registry
    from contract_rag.ai.base import ProviderNotConfigured
    from contract_rag.core.config import get_settings
    from contract_rag.core.db import dispose_engine, get_sessionmaker
    from contract_rag.documents.models import Document
    from contract_rag.evaluation.runner import render_markdown, run_eval
    from contract_rag.ingestion.bulk import import_directory
    from contract_rag.ingestion.pipeline import Pipeline
    from contract_rag.storage.factory import get_storage

    settings = get_settings()
    specs = generate_corpus(corpus, n=20, seed=42)
    dataset = build_dataset(specs)
    user = await _seed_user()
    sessionmaker = get_sessionmaker()

    report_import = await import_directory(
        corpus, project_code=EVAL_PROJECT, actor_email=EVAL_EMAIL, settings=settings, enqueue=False
    )
    print(
        f"import : {len(report_import.created)} créés, {len(report_import.duplicates)} doublons, "
        f"{len(report_import.rejected)} rejetés",
        file=sys.stderr,
    )
    # Doublons : un seul des deux fichiers identiques est importé (le premier par ordre
    # alphabétique) ; les questions doivent viser le fichier réellement présent.
    sha_by_name = {s.filename: s.sha256 for s in specs}
    name_by_sha = {sha_by_name[n]: n for n in report_import.created if n in sha_by_name}
    for q in dataset.questions:
        if q.expected_filename and q.expected_filename not in report_import.created:
            sha = sha_by_name.get(q.expected_filename)
            q.expected_filename = name_by_sha.get(sha or "", q.expected_filename)

    embedder = reranker = llm = None
    try:
        embedder = registry.build_embeddings(settings)
    except ProviderNotConfigured:
        print("embeddings non configurés : recherche lexicale seule", file=sys.stderr)
    try:
        reranker = registry.build_reranker(settings)
    except ProviderNotConfigured:
        print("reranker non configuré", file=sys.stderr)
    if args.llm:
        try:
            llm = registry.build_llm(settings)
        except ProviderNotConfigured as exc:
            print(f"LLM non configuré ({exc}) : réponses non évaluées", file=sys.stderr)

    async with sessionmaker() as s:
        doc_ids = list((await s.scalars(select(Document.id))).all())
    pipeline = Pipeline(
        sessionmaker,
        get_storage(settings),
        embedder=embedder,
        embedding_batch_size=settings.embedding_batch_size,
    )
    for doc_id in doc_ids:
        try:
            await pipeline.run(doc_id)
        except Exception as exc:  # noqa: BLE001 - un document en échec n'arrête pas l'évaluation
            print(f"ingestion en échec pour {doc_id} : {exc}", file=sys.stderr)

    try:
        report = await run_eval(
            sessionmaker,
            user,
            dataset,
            embedder=embedder,
            reranker=reranker,
            llm=llm,
            settings=settings,
        )
    finally:
        await registry.close_shared_client()
        await dispose_engine()

    markdown = render_markdown(report)
    await asyncio.to_thread(_write_outputs, args.out, dataset, report, markdown)
    print(markdown)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm", action="store_true", help="évaluer aussi les réponses (LLM)")
    parser.add_argument("--out", type=Path, default=Path("data/eval"), help="dossier de sortie")
    parser.add_argument(
        "--env-file",
        type=Path,
        help="fichier KEY=VALUE chargé dans l'environnement (ex. configs/dev-mistral.env)",
    )
    args = parser.parse_args(argv)
    if args.env_file:
        for raw in args.env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ[key.strip()] = value.strip()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    server, datadir = _prepare_database()
    work = Path(tempfile.mkdtemp(prefix="crag-eval-"))
    os.environ["CRAG_STORAGE_ROOT"] = str(work / "storage")
    os.environ.setdefault("CRAG_ENV", "test")
    try:
        from alembic import command

        from contract_rag.cli import _alembic_config

        command.upgrade(_alembic_config(), "head")
        # psycopg asynchrone exige une boucle « selector » sous Windows.
        loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
        return asyncio.run(_amain(args, work / "corpus"), loop_factory=loop_factory)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if server is not None:
            server.cleanup()
        if datadir is not None:
            shutil.rmtree(datadir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

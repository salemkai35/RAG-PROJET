"""Recherche : plein texte français (tsvector) et vecteurs (pgvector, HNSW).

La dimension des vecteurs est lue dans ``CRAG_EMBEDDING_DIM`` (défaut 1024) au moment de
la migration : chaque environnement a sa propre base, donc son propre modèle d'embeddings.
Changer de modèle (autre dimension) = nouvelle migration + réindexation.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02
"""

import os
import unicodedata
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dim() -> int:
    raw = os.environ.get("CRAG_EMBEDDING_DIM") or "1024"
    dim = int(raw)
    if not 1 <= dim <= 2000:  # limite HNSW du type vector
        raise ValueError(f"CRAG_EMBEDDING_DIM invalide : {dim} (1..2000)")
    return dim


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.replace("œ", "oe").replace("æ", "ae"))
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def upgrade() -> None:
    dim = _dim()
    # Créée par le script d'init en production ; utile pour les bases de test (superuser).
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # search_meta : titre du document / n° de marché (poids A) ; search_text : passage (poids D).
    op.add_column("chunks", sa.Column("search_meta", sa.Text(), server_default="", nullable=False))
    op.add_column("chunks", sa.Column("search_text", sa.Text(), server_default="", nullable=False))
    op.execute(
        "ALTER TABLE chunks ADD COLUMN tsv tsvector GENERATED ALWAYS AS ("
        "setweight(to_tsvector('french'::regconfig, search_meta), 'A') || "
        "setweight(to_tsvector('french'::regconfig, search_text), 'D')) STORED"
    )
    op.execute(f"ALTER TABLE chunks ADD COLUMN embedding vector({dim})")
    op.add_column("chunks", sa.Column("embedding_model", sa.String(128), nullable=True))
    op.create_index("ix_chunks_tsv", "chunks", ["tsv"], postgresql_using="gin")
    op.execute(
        "CREATE INDEX ix_chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops)"
    )

    # Rétro-remplissage des passages existants (lot 2) : texte sans accents.
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT c.id, d.title, c.section_path, c.content "
            "FROM chunks c JOIN documents d ON d.id = c.document_id"
        )
    ).fetchall()
    for chunk_id, title, section, content in rows:
        conn.execute(
            sa.text("UPDATE chunks SET search_meta = :m, search_text = :t WHERE id = :i"),
            {"m": _fold(title), "t": _fold(f"{section}\n{content}"), "i": chunk_id},
        )

    op.drop_constraint(
        op.f("ck_ingestion_events_ingestion_stage"), "ingestion_events", type_="check"
    )
    op.create_check_constraint(
        "ingestion_stage", "ingestion_events", "stage IN ('parsing', 'chunking', 'embedding')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM ingestion_events WHERE stage = 'embedding'")
    op.drop_constraint(
        op.f("ck_ingestion_events_ingestion_stage"), "ingestion_events", type_="check"
    )
    op.create_check_constraint(
        "ingestion_stage", "ingestion_events", "stage IN ('parsing', 'chunking')"
    )
    op.drop_index("ix_chunks_embedding", table_name="chunks")
    op.drop_index("ix_chunks_tsv", table_name="chunks")
    for col in ("embedding_model", "embedding", "tsv", "search_text", "search_meta"):
        op.drop_column("chunks", col)

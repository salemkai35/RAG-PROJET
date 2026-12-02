"""Import de tous les modèles ORM (pour Alembic et la création du schéma de test)."""

from contract_rag.audit.models import AuditLog
from contract_rag.auth.models import AclEntry, Group, User, UserGroup
from contract_rag.core.db import Base
from contract_rag.documents.models import Company, Contract, Document, Project
from contract_rag.ingestion.models import ChunkRow, DocumentPage, DocumentParse, IngestionEvent

__all__ = [
    "AclEntry",
    "AuditLog",
    "Base",
    "ChunkRow",
    "DocumentPage",
    "DocumentParse",
    "IngestionEvent",
    "Company",
    "Contract",
    "Document",
    "Group",
    "Project",
    "User",
    "UserGroup",
]

"""Import de tous les modèles ORM (pour Alembic et la création du schéma de test)."""

from contract_rag.amendments.models import Amendment, AmendmentChange
from contract_rag.audit.models import AuditLog
from contract_rag.auth.models import AclEntry, Group, User, UserGroup
from contract_rag.core.db import Base
from contract_rag.documents.models import Company, Contract, Document, Project
from contract_rag.extraction.models import ExtractedField
from contract_rag.ingestion.models import (
    ChunkRow,
    DocumentPage,
    DocumentParse,
    IngestionEvent,
    PriceItemRow,
)
from contract_rag.reporting.models import Report

__all__ = [
    "AclEntry",
    "Amendment",
    "AmendmentChange",
    "AuditLog",
    "Base",
    "ChunkRow",
    "DocumentPage",
    "DocumentParse",
    "ExtractedField",
    "PriceItemRow",
    "Report",
    "IngestionEvent",
    "Company",
    "Contract",
    "Document",
    "Group",
    "Project",
    "User",
    "UserGroup",
]

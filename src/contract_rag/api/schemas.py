"""Schémas d'entrée/sortie de l'API v1 (lot 1)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from contract_rag.auth.models import Permission, UserRole


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class MeOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole
    group_ids: list[uuid.UUID]


class UserOut(_Out):
    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole
    is_active: bool
    created_at: datetime
    last_seen_at: datetime | None


class UserPatch(BaseModel):
    role: UserRole | None = None
    is_active: bool | None = None


class ProjectIn(BaseModel):
    code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=5000)


class ProjectOut(_Out):
    id: uuid.UUID
    code: str
    name: str
    description: str
    created_at: datetime


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=5000)


class GroupOut(_Out):
    id: uuid.UUID
    name: str
    description: str
    created_at: datetime


class MembershipIn(BaseModel):
    user_id: uuid.UUID


class AclIn(BaseModel):
    project_id: uuid.UUID | None = None
    document_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    group_id: uuid.UUID | None = None
    permission: Permission

    @model_validator(mode="after")
    def _exactly_one(self) -> AclIn:
        if (self.project_id is None) == (self.document_id is None):
            raise ValueError("indiquer exactement une cible : project_id OU document_id")
        if (self.user_id is None) == (self.group_id is None):
            raise ValueError("indiquer exactement un principal : user_id OU group_id")
        return self


class AclOut(_Out):
    id: uuid.UUID
    project_id: uuid.UUID | None
    document_id: uuid.UUID | None
    user_id: uuid.UUID | None
    group_id: uuid.UUID | None
    permission: Permission
    created_at: datetime

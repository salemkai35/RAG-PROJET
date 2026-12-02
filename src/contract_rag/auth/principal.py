"""Utilisateur courant tel que vu par la logique métier."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from contract_rag.auth.models import UserRole


@dataclass(frozen=True, slots=True)
class CurrentUser:
    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole
    group_ids: frozenset[uuid.UUID]

    @property
    def is_admin(self) -> bool:
        return self.role is UserRole.ADMIN

    @property
    def can_write(self) -> bool:
        """Seuls admin et gestionnaire peuvent écrire (en plus de l'ACL)."""
        return self.role in (UserRole.ADMIN, UserRole.GESTIONNAIRE)

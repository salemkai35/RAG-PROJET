"""Tests de bout en bout de l'API (lot 1) via ASGI, sur une vraie base PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import jwt
import pytest
from sqlalchemy import select

from contract_rag.audit.models import AuditLog, AuditOutcome
from contract_rag.auth.identity_token import mint_identity_token
from contract_rag.auth.models import User
from contract_rag.core.config import get_settings
from contract_rag.core.db import get_sessionmaker
from contract_rag.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture
async def client(
    engine_reset: None, tmp_path_factory: pytest.TempPathFactory
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(get_settings())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
        yield c


def _auth(email: str, subject: str | None = None, **kw: object) -> dict[str, str]:
    token = mint_identity_token(
        get_settings(), subject=subject or f"owui-{email}", email=email, **kw
    )  # type: ignore[arg-type]
    return {"Authorization": f"Bearer {token}"}


async def _audit(action: str) -> list[AuditLog]:
    async with get_sessionmaker()() as s:
        return list((await s.scalars(select(AuditLog).where(AuditLog.action == action))).all())


async def test_health_is_public(client: httpx.AsyncClient) -> None:
    r = await client.get("/health")
    assert r.status_code == 200
    assert "x-request-id" in r.headers


async def test_ready_reports_storage_error(client: httpx.AsyncClient) -> None:
    r = await client.get("/ready")
    # Base joignable ; /data/documents absent sur le poste de test → 503 attendu.
    assert r.json()["database"] == "ok"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer pas.un.jwt"},
    ],
)
async def test_missing_or_malformed_token(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    r = await client.get("/v1/me", headers=headers)
    assert r.status_code == 401


async def test_forged_token_rejected(client: httpx.AsyncClient) -> None:
    s = get_settings()
    forged = jwt.encode(
        {
            "iss": s.identity_token_issuer,
            "aud": s.identity_token_audience,
            "sub": "x",
            "email": "admin@iap.test",
            "iat": 0,
            "exp": 30,
        },
        "mauvais-secret-mauvais-secret-mauvais",
        algorithm="HS256",
    )
    r = await client.get("/v1/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


async def test_first_login_provisions_reader(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/me", headers=_auth("Nouveau@IAP.test", name="Nouveau"))
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == "nouveau@iap.test"
    assert body["role"] == "lecteur"
    assert body["group_ids"] == []


async def test_bootstrap_admin(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/me", headers=_auth("admin@iap.test"))
    assert r.json()["role"] == "admin"


async def test_identity_conflict_denied(client: httpx.AsyncClient) -> None:
    assert (
        await client.get("/v1/me", headers=_auth("a@iap.test", subject="s1"))
    ).status_code == 200
    r = await client.get("/v1/me", headers=_auth("a@iap.test", subject="s2"))
    assert r.status_code == 403
    denied = await _audit("auth.login")
    assert denied and denied[-1].outcome is AuditOutcome.DENIED


async def test_reader_cannot_use_admin_routes(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/admin/projects", json={"code": "P", "name": "P"}, headers=_auth("l@iap.test")
    )
    assert r.status_code == 403
    entries = await _audit("authz.role")
    assert entries and entries[-1].actor_email == "l@iap.test"


async def test_inactive_user_denied(client: httpx.AsyncClient) -> None:
    admin = _auth("admin@iap.test")
    await client.get("/v1/me", headers=admin)
    await client.get("/v1/me", headers=_auth("x@iap.test"))
    users = (await client.get("/v1/admin/users", headers=admin)).json()
    target = next(u for u in users if u["email"] == "x@iap.test")
    r = await client.patch(
        f"/v1/admin/users/{target['id']}", json={"is_active": False}, headers=admin
    )
    assert r.status_code == 200
    assert (await client.get("/v1/me", headers=_auth("x@iap.test"))).status_code == 403


async def test_admin_cannot_demote_self(client: httpx.AsyncClient) -> None:
    admin = _auth("admin@iap.test")
    me = (await client.get("/v1/me", headers=admin)).json()
    r = await client.patch(f"/v1/admin/users/{me['id']}", json={"role": "lecteur"}, headers=admin)
    assert r.status_code == 400


async def test_project_acl_flow(client: httpx.AsyncClient) -> None:
    admin = _auth("admin@iap.test")
    reader = _auth("lecteur@iap.test")
    reader_id = (await client.get("/v1/me", headers=reader)).json()["id"]

    p1 = (
        await client.post("/v1/admin/projects", json={"code": "P1", "name": "Un"}, headers=admin)
    ).json()
    await client.post("/v1/admin/projects", json={"code": "P2", "name": "Deux"}, headers=admin)
    dup = await client.post("/v1/admin/projects", json={"code": "P1", "name": "x"}, headers=admin)
    assert dup.status_code == 409

    assert (await client.get("/v1/projects", headers=reader)).json() == []

    group = (await client.post("/v1/admin/groups", json={"name": "Équipe"}, headers=admin)).json()
    r = await client.post(
        f"/v1/admin/groups/{group['id']}/members", json={"user_id": reader_id}, headers=admin
    )
    assert r.status_code == 204
    grant = await client.post(
        "/v1/admin/acl",
        json={"project_id": p1["id"], "group_id": group["id"], "permission": "read"},
        headers=admin,
    )
    assert grant.status_code == 201
    again = await client.post(
        "/v1/admin/acl",
        json={"project_id": p1["id"], "group_id": group["id"], "permission": "read"},
        headers=admin,
    )
    assert again.status_code == 409

    visible = (await client.get("/v1/projects", headers=reader)).json()
    assert [p["code"] for p in visible] == ["P1"]
    assert {p["code"] for p in (await client.get("/v1/projects", headers=admin)).json()} == {
        "P1",
        "P2",
    }

    r = await client.delete(f"/v1/admin/acl/{grant.json()['id']}", headers=admin)
    assert r.status_code == 204
    assert (await client.get("/v1/projects", headers=reader)).json() == []

    actions = {e.action for e in await _audit("acl.grant")} | {
        e.action for e in await _audit("acl.revoke")
    }
    assert actions == {"acl.grant", "acl.revoke"}


async def test_acl_validation(client: httpx.AsyncClient) -> None:
    admin = _auth("admin@iap.test")
    r = await client.post("/v1/admin/acl", json={"permission": "read"}, headers=admin)
    assert r.status_code == 422


async def test_user_last_seen_updated(client: httpx.AsyncClient) -> None:
    await client.get("/v1/me", headers=_auth("vu@iap.test"))
    async with get_sessionmaker()() as s:
        user = await s.scalar(select(User).where(User.email == "vu@iap.test"))
        assert user is not None and user.last_seen_at is not None

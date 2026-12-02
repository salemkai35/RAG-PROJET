import uuid

import pytest

from contract_rag.core.config import Settings
from contract_rag.reporting.links import InvalidLink, sign_link, verify_link

NOW = 1_800_000_000


@pytest.fixture
def settings() -> Settings:
    return Settings(env="test", download_url_secret="d" * 48, public_url="https://rag.test/")


def _parts(url: str) -> dict[str, str]:
    query = url.split("?", 1)[1]
    return dict(p.split("=", 1) for p in query.split("&"))


def test_roundtrip(settings: Settings) -> None:
    rid, uid = uuid.uuid4(), uuid.uuid4()
    link = sign_link(settings, "report", rid, uid, now=NOW)
    assert link.url.startswith(f"https://rag.test/dl/report/{rid}?")
    q = _parts(link.url)
    assert verify_link(settings, "report", rid, q["u"], q["exp"], q["sig"], now=NOW + 5) == uid


@pytest.mark.parametrize("tamper", ["kind", "resource", "user", "exp", "sig"])
def test_tampering_is_rejected(settings: Settings, tamper: str) -> None:
    rid, uid = uuid.uuid4(), uuid.uuid4()
    q = _parts(sign_link(settings, "report", rid, uid, now=NOW).url)
    kind, res, u, exp, sig = "report", rid, q["u"], q["exp"], q["sig"]
    if tamper == "kind":
        kind = "document"
    elif tamper == "resource":
        res = uuid.uuid4()
    elif tamper == "user":
        u = str(uuid.uuid4())
    elif tamper == "exp":
        exp = str(int(exp) + 1)
    else:
        sig = "0" * 64
    with pytest.raises(InvalidLink):
        verify_link(settings, kind, res, u, exp, sig, now=NOW)


def test_expired_and_malformed(settings: Settings) -> None:
    rid, uid = uuid.uuid4(), uuid.uuid4()
    q = _parts(sign_link(settings, "document", rid, uid, now=NOW).url)
    with pytest.raises(InvalidLink, match="expiré"):
        verify_link(settings, "document", rid, q["u"], q["exp"], q["sig"], now=NOW + 3600)
    with pytest.raises(InvalidLink):
        verify_link(settings, "document", rid, "pas-un-uuid", q["exp"], q["sig"], now=NOW)
    with pytest.raises(InvalidLink):
        verify_link(settings, "autre", rid, q["u"], q["exp"], q["sig"], now=NOW)


def test_far_future_expiry_rejected(settings: Settings) -> None:
    rid, uid = uuid.uuid4(), uuid.uuid4()
    q = _parts(sign_link(settings, "report", rid, uid, now=NOW + 10_000).url)
    with pytest.raises(InvalidLink, match="incohérente"):
        verify_link(settings, "report", rid, q["u"], q["exp"], q["sig"], now=NOW)

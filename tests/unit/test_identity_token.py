import jwt
import pytest

from contract_rag.auth.identity_token import (
    IdentityTokenError,
    mint_identity_token,
    verify_identity_token,
)
from contract_rag.core.config import Settings

SECRET = "s" * 48
NOW = 1_800_000_000


@pytest.fixture
def settings() -> Settings:
    return Settings(env="test", identity_token_secret=SECRET)


def _token(settings: Settings, **kw: object) -> str:
    base: dict[str, object] = {"subject": "owui-1", "email": "Agent@IAP.dz", "now": NOW}
    base.update(kw)
    return mint_identity_token(settings, **base)  # type: ignore[arg-type]


def test_valid_token_normalizes_email(settings: Settings) -> None:
    claims = verify_identity_token(_token(settings, name="Agent"), settings, now=NOW + 5)
    assert claims.subject == "owui-1"
    assert claims.email == "agent@iap.dz"
    assert claims.name == "Agent"


def test_expired_token(settings: Settings) -> None:
    token = _token(settings, ttl_seconds=30)
    with pytest.raises(IdentityTokenError, match="expiré"):
        verify_identity_token(
            token, settings, now=NOW + 30 + settings.identity_token_leeway_seconds + 1
        )


def test_token_from_future(settings: Settings) -> None:
    token = _token(settings, now=NOW + 3600)
    with pytest.raises(IdentityTokenError, match="futur"):
        verify_identity_token(token, settings, now=NOW)


def test_ttl_too_long(settings: Settings) -> None:
    token = _token(settings, ttl_seconds=3600)
    with pytest.raises(IdentityTokenError, match="trop longue"):
        verify_identity_token(token, settings, now=NOW)


def test_wrong_secret(settings: Settings) -> None:
    other = Settings(env="test", identity_token_secret="x" * 48)
    with pytest.raises(IdentityTokenError):
        verify_identity_token(_token(other), settings, now=NOW)


@pytest.mark.parametrize(("field", "value"), [("aud", "autre"), ("iss", "pirate")])
def test_wrong_audience_or_issuer(settings: Settings, field: str, value: str) -> None:
    payload = {
        "iss": settings.identity_token_issuer,
        "aud": settings.identity_token_audience,
        "sub": "u",
        "email": "a@b.c",
        "iat": NOW,
        "exp": NOW + 30,
    }
    payload[field] = value
    token = jwt.encode(payload, SECRET, algorithm="HS256")
    with pytest.raises(IdentityTokenError):
        verify_identity_token(token, settings, now=NOW)


def test_alg_none_rejected(settings: Settings) -> None:
    payload = {
        "iss": settings.identity_token_issuer,
        "aud": settings.identity_token_audience,
        "sub": "u",
        "email": "a@b.c",
        "iat": NOW,
        "exp": NOW + 30,
    }
    token = jwt.encode(payload, None, algorithm="none")
    with pytest.raises(IdentityTokenError, match="algorithme"):
        verify_identity_token(token, settings, now=NOW)


def test_missing_email(settings: Settings) -> None:
    payload = {
        "iss": settings.identity_token_issuer,
        "aud": settings.identity_token_audience,
        "sub": "u",
        "iat": NOW,
        "exp": NOW + 30,
    }
    token = jwt.encode(payload, SECRET, algorithm="HS256")
    with pytest.raises(IdentityTokenError):
        verify_identity_token(token, settings, now=NOW)


def test_invalid_email(settings: Settings) -> None:
    with pytest.raises(IdentityTokenError, match="email"):
        verify_identity_token(_token(settings, email="pas-un-email"), settings, now=NOW)


def test_garbage_token(settings: Settings) -> None:
    with pytest.raises(IdentityTokenError):
        verify_identity_token("abc.def", settings)


def test_real_clock_accepts_fresh_token(settings: Settings) -> None:
    token = mint_identity_token(settings, subject="u", email="a@b.c")
    assert verify_identity_token(token, settings).subject == "u"

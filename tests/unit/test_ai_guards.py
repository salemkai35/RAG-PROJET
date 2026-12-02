"""Tests des garde-fous d'hôtes."""

from __future__ import annotations

import pytest

from contract_rag.ai.base import ProviderNotAllowed
from contract_rag.ai.guards import check_url_allowed
from contract_rag.core.config import Settings


def test_allowed_host_with_port_and_case() -> None:
    s = Settings(env="test", ai_allowed_hosts="IA.interne, 10.0.0.5")
    check_url_allowed("http://ia.INTERNE:8080/v1", s)
    check_url_allowed("https://10.0.0.5/v1", s)


def test_host_not_allowed() -> None:
    s = Settings(env="test", ai_allowed_hosts="ia.interne")
    with pytest.raises(ProviderNotAllowed):
        check_url_allowed("https://api.exemple.com/v1", s)


def test_external_allowed_when_enabled() -> None:
    s = Settings(env="test", allow_external_providers=True)
    check_url_allowed("https://api.exemple.com/v1", s)


@pytest.mark.parametrize(
    "url", ["ftp://ia.interne/x", "ia.interne/x", "file:///etc/passwd", "http://"]
)
def test_bad_scheme_or_host(url: str) -> None:
    s = Settings(env="test", allow_external_providers=True)
    with pytest.raises(ProviderNotAllowed):
        check_url_allowed(url, s)

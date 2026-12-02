from pathlib import Path

import pytest
from pydantic import SecretStr

from contract_rag.core.config import ConfigError, Settings


def test_secret_loaded_from_file(tmp_path: Path) -> None:
    secret_file = tmp_path / "identity"
    secret_file.write_text("k" * 40 + "\n", encoding="utf-8")
    s = Settings(env="test", identity_token_secret_file=secret_file)
    assert s.require_identity_secret() == "k" * 40


def test_missing_secret_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="illisible"):
        Settings(env="test", db_password_file=tmp_path / "absent")


def test_short_secret_rejected() -> None:
    with pytest.raises(ConfigError, match="32"):
        Settings(env="test", identity_token_secret=SecretStr("court"))


def test_prod_requires_secrets() -> None:
    with pytest.raises(ConfigError, match="obligatoires"):
        Settings(env="prod")


def test_prod_forbids_external_providers() -> None:
    with pytest.raises(ConfigError, match="interdit"):
        Settings(
            env="prod",
            identity_token_secret=SecretStr("a" * 40),
            download_url_secret=SecretStr("b" * 40),
            db_password=SecretStr("p"),
            allow_external_providers=True,
        )


def test_urls_escape_password() -> None:
    s = Settings(env="test", db_password=SecretStr("p@ss:/w"), db_host="pg")
    assert s.sqlalchemy_url() == "postgresql+psycopg://rag_app:p%40ss%3A%2Fw@pg:5432/contract_rag"
    assert s.psycopg_conninfo().startswith("postgresql://rag_app:")


def test_database_url_override() -> None:
    s = Settings(env="test", database_url="postgresql://u:p@h:1/db")
    assert s.sqlalchemy_url() == "postgresql+psycopg://u:p@h:1/db"
    assert s.migration_sqlalchemy_url() == "postgresql+psycopg://u:p@h:1/db"


def test_bootstrap_admins_parsing() -> None:
    s = Settings(env="test", bootstrap_admin_emails=" A@x.dz, ,b@y.dz ")
    assert s.bootstrap_admins == frozenset({"a@x.dz", "b@y.dz"})


def test_empty_env_values_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # Compose transmet des chaînes vides (${VAR:-}) : elles doivent valoir « non défini ».
    monkeypatch.setenv("CRAG_LLM_BASE_URL", "")
    monkeypatch.setenv("CRAG_EMBEDDING_DIM", "")
    s = Settings(env="test")
    assert s.llm_base_url is None
    assert s.embedding_dim is None


def test_empty_secret_file_means_no_secret(tmp_path: Path) -> None:
    empty = tmp_path / "ai_api_key"
    empty.write_text("\n", encoding="utf-8")
    s = Settings(env="test", llm_api_key_file=empty)
    assert s.llm_api_key is None

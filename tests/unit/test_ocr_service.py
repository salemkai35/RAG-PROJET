"""Tests du service OCR Tesseract (subprocess simulé : Tesseract n'est pas requis)."""

from __future__ import annotations

import importlib.util
import io
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

APP_PATH = Path(__file__).resolve().parents[2] / "services" / "ocr_tesseract" / "app.py"

HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
)


def _row(level: int, block: int, par: int, line: int, word: int, conf: float, text: str) -> str:
    return f"{level}\t1\t{block}\t{par}\t{line}\t{word}\t0\t0\t10\t10\t{conf}\t{text}"


SAMPLE_TSV = "\n".join(
    [
        HEADER,
        _row(1, 0, 0, 0, 0, -1, ""),
        _row(5, 1, 1, 1, 1, 90, "Article"),  # 7 caractères
        _row(5, 1, 1, 1, 2, 80, "5"),  # 1 caractère
        _row(5, 1, 1, 2, 1, 100, "Le"),  # 2 caractères
        _row(5, 1, 1, 2, 2, -1, "montant"),  # ignoré pour la confiance
        _row(5, 1, 2, 1, 1, 50, "Suite"),  # nouveau paragraphe, 5 caractères
        _row(5, 2, 1, 1, 1, 60, ""),  # mot vide : ignoré
    ]
)


@pytest.fixture(scope="module")
def mod() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ocr_tesseract_app", APP_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client(mod: ModuleType) -> TestClient:
    return TestClient(mod.app)


def _png(size: tuple[int, int] = (40, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("L", size, 255).save(buf, format="PNG")
    return buf.getvalue()


def _fake_run(calls: list[dict[str, Any]], stdout: str = SAMPLE_TSV, code: int = 0) -> Any:
    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append({"cmd": cmd, **kwargs})
        return subprocess.CompletedProcess(cmd, code, stdout=stdout.encode(), stderr=b"")

    return run


def test_parse_tsv(mod: ModuleType) -> None:
    text, conf = mod.parse_tsv(SAMPLE_TSV)
    assert text == "Article 5\nLe montant\n\nSuite"
    # (0,90*7 + 0,80*1 + 1,00*2 + 0,50*5) / (7 + 1 + 2 + 5), « montant » (conf -1) exclu
    assert conf == pytest.approx((0.9 * 7 + 0.8 + 2.0 + 0.5 * 5) / 15)


def test_parse_tsv_empty(mod: ModuleType) -> None:
    assert mod.parse_tsv(HEADER + "\n") == ("", None)
    assert mod.parse_tsv("") == ("", None)


def test_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ocr_ok(mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mod.subprocess, "run", _fake_run(calls))
    resp = client.post("/ocr", files={"file": ("p.png", _png(), "image/png")})
    assert resp.status_code == 200
    body = resp.json()
    assert body["text"] == "Article 5\nLe montant\n\nSuite"
    assert 0 <= body["confidence"] <= 1
    (call,) = calls
    assert call["shell"] is False
    assert call["timeout"] == 60
    assert call["input"] == _png()
    cmd = call["cmd"]
    assert cmd[1:3] == ["stdin", "stdout"]
    assert cmd[cmd.index("-l") + 1] == "fra"
    assert cmd[cmd.index("--psm") + 1] == "3"
    assert cmd[cmd.index("--oem") + 1] == "1"
    assert cmd[-1] == "tsv"


def test_ocr_lang_combined(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mod.subprocess, "run", _fake_run(calls))
    resp = client.post(
        "/ocr", files={"file": ("p.png", _png(), "image/png")}, data={"lang": "fra+eng"}
    )
    assert resp.status_code == 200
    assert "fra+eng" in calls[0]["cmd"]


def test_rejects_non_image(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mod.subprocess, "run", _fake_run(calls))
    resp = client.post("/ocr", files={"file": ("x.png", b"%PDF-1.7 pas une image", "image/png")})
    assert resp.status_code == 415
    assert calls == []


def test_rejects_corrupted_image(client: TestClient) -> None:
    resp = client.post("/ocr", files={"file": ("x.png", _png()[:30], "image/png")})
    assert resp.status_code == 400


def test_rejects_too_large_file(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "MAX_BYTES", 1000)
    data = _png() + b"\x00" * 2000
    resp = client.post("/ocr", files={"file": ("x.png", data, "image/png")})
    assert resp.status_code == 413


def test_rejects_too_large_dimensions(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "MAX_DIMENSION", 50)
    resp = client.post("/ocr", files={"file": ("x.png", _png((60, 10)), "image/png")})
    assert resp.status_code == 413


def test_rejects_language(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(mod.subprocess, "run", _fake_run(calls))
    resp = client.post(
        "/ocr", files={"file": ("p.png", _png(), "image/png")}, data={"lang": "deu; rm -rf /"}
    )
    assert resp.status_code == 400
    assert calls == []


def test_timeout_returns_504(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(cmd: list[str], **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(cmd, 60)

    monkeypatch.setattr(mod.subprocess, "run", boom)
    resp = client.post("/ocr", files={"file": ("p.png", _png(), "image/png")})
    assert resp.status_code == 504
    assert "Traceback" not in resp.text
    # Le sémaphore est bien relâché après l'erreur.
    monkeypatch.setattr(mod.subprocess, "run", _fake_run([]))
    assert client.post("/ocr", files={"file": ("p.png", _png(), "image/png")}).status_code == 200


def test_missing_binary_and_nonzero_exit(
    mod: ModuleType, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(cmd: list[str], **kwargs: Any) -> None:
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(mod.subprocess, "run", missing)
    files = {"file": ("p.png", _png(), "image/png")}
    assert client.post("/ocr", files=files).status_code == 503
    monkeypatch.setattr(mod.subprocess, "run", _fake_run([], stdout="", code=1))
    resp = client.post("/ocr", files=files)
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Échec de l'OCR."}

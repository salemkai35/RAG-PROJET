import asyncio
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType

import pytest

from contract_rag.auth.identity_token import verify_identity_token
from contract_rag.core.config import Settings

ROOT = Path(__file__).resolve().parents[2] / "openwebui"
SECRET = "x" * 48
USER = {"id": "u1", "email": "Agent@iap.dz", "name": "Agent", "role": "user"}


def _load(name: str, rel: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pipe_mod = _load("owui_pipe", "functions/contract_pipe.py")
tools_mod = _load("owui_tools", "tools/contract_tools.py")

STATE: dict = {"mode": "ok", "headers": [], "bodies": []}
QA = {
    "found": True,
    "answer": "Le délai est de 30 jours [1].",
    "citations": [
        {
            "n": 1,
            "document_title": "Contrat A",
            "original_filename": "a.pdf",
            "page_start": 3,
            "page_end": 4,
            "article_ref": "12",
        },
        {"n": 2, "document_title": "Avenant", "page_start": None, "article_ref": None},
    ],
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _reply(self, code: int, payload: object) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self) -> None:
        STATE["headers"].append(dict(self.headers))
        length = int(self.headers.get("Content-Length") or 0)
        STATE["bodies"].append((self.path, self.rfile.read(length)))
        if STATE["mode"] == "403":
            return self._reply(403, {"detail": "secret interne"})
        if STATE["mode"] == "500":
            return self._reply(500, {"detail": "Traceback secret"})
        path = self.path.split("?")[0]
        if path == "/v1/qa":
            return self._reply(200, STATE.get("qa", QA))
        if path == "/v1/search":
            hit = {
                "document_title": "Contrat A",
                "article_ref": "5",
                "page_start": 2,
                "page_end": 2,
                "content": "mot " * 300,
            }
            return self._reply(200, {"hits": [hit] * 10})
        if path == "/v1/projects":
            return self._reply(
                200,
                [{"id": "11111111-1111-1111-1111-111111111111", "code": "P1", "name": "Projet un"}],
            )
        if path == "/v1/documents" and self.command == "POST":
            return self._reply(201, {"document": {}, "duplicate": False, "enqueued": True})
        return self._reply(404, {"detail": "introuvable"})

    do_GET = do_POST = _handle  # noqa: N815


@pytest.fixture
def server():
    STATE.update(mode="ok", headers=[], bodies=[])
    STATE.pop("qa", None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _pipe(url: str, secret: str = SECRET) -> object:
    p = pipe_mod.Pipe()
    p.valves.API_BASE_URL, p.valves.IDENTITY_SECRET = url, secret
    return p


def _ask(p: object, text: str = "Quel délai ?", user: dict | None = USER) -> str:
    body = {"messages": [{"role": "user", "content": text}]}
    return asyncio.run(p.pipe(body, user))  # type: ignore[attr-defined]


def _tools(url: str, secret: str = SECRET) -> object:
    t = tools_mod.Tools()
    t.valves.API_BASE_URL, t.valves.IDENTITY_SECRET = url, secret
    return t


def test_token_accepted_by_backend() -> None:
    settings = Settings(env="test", identity_token_secret="x" * 48)
    for mod in (pipe_mod, tools_mod):
        token = mod.make_identity_token(SECRET, "open-webui", "contract-rag", USER)
        claims = verify_identity_token(token, settings)
        assert claims.subject == "u1"
        assert claims.email == "agent@iap.dz"
        assert claims.owui_role == "user"


def test_pipe_renders_sources(server: str) -> None:
    out = _ask(_pipe(server))
    assert out.startswith("Le délai est de 30 jours [1].")
    assert "**Sources**" in out
    assert "[1] Contrat A — p. 3–4 — Article 12" in out
    assert "[2] Avenant" in out
    assert "None" not in out
    auth = STATE["headers"][0]["Authorization"]
    assert auth.startswith("Bearer ") and auth.count(".") == 2


def test_pipe_not_found_returns_answer(server: str) -> None:
    STATE["qa"] = {"found": False, "answer": "Aucune information.", "citations": []}
    assert _ask(_pipe(server)) == "Aucune information."


def test_pipe_empty_and_no_user(server: str) -> None:
    assert "question" in _ask(_pipe(server), "  ").lower()
    assert "refus" in _ask(_pipe(server), user=None).lower()
    assert not STATE["headers"]


def test_pipe_missing_secret(server: str) -> None:
    assert "IDENTITY_SECRET" in _ask(_pipe(server, ""))
    assert not STATE["headers"]


def test_pipe_errors_do_not_leak(server: str) -> None:
    STATE["mode"] = "403"
    out = _ask(_pipe(server))
    assert "Accès refusé par le service des contrats" in out and "secret" not in out
    STATE["mode"] = "500"
    out = _ask(_pipe(server))
    assert "Traceback" not in out and "indisponible" in out


def test_tools_search_projects_documents(server: str) -> None:
    t = _tools(server)
    out = asyncio.run(t.search_contracts("délai", USER))  # type: ignore[attr-defined]
    assert out.count("**") == 16  # 8 résultats
    assert max(len(line) for line in out.splitlines()) <= 420
    assert "P1" in asyncio.run(t.list_projects(USER))  # type: ignore[attr-defined]
    assert "Projet" not in asyncio.run(t.list_documents(USER))  # type: ignore[attr-defined]


def test_tools_import_document(server: str, tmp_path: Path) -> None:
    f = tmp_path / "c.pdf"
    f.write_bytes(b"%PDF-1.4 test")
    t = _tools(server)
    files = [{"file": {"filename": "c.pdf", "path": str(f)}}]
    out = asyncio.run(t.import_document("p1", "contrat", USER, files))  # type: ignore[attr-defined]
    assert "importé" in out
    path, body = STATE["bodies"][-1]
    assert path == "/v1/documents"
    assert b'name="project_id"' in body and b"%PDF-1.4 test" in body
    miss = asyncio.run(t.import_document("p1", "contrat", USER, [{"name": "x"}]))  # type: ignore[attr-defined]
    assert "introuvable" in miss
    none = asyncio.run(t.import_document("p1", "contrat", USER, []))  # type: ignore[attr-defined]
    assert "Aucun fichier" in none

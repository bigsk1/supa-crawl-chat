import sys

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import mcp_server


def _app():
    async def ok(request):
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/mcp", ok, methods=["GET", "POST"])])


def test_bearer_middleware_rejects_missing_and_wrong_tokens():
    client = TestClient(mcp_server.BearerAuthMiddleware(_app(), "s3cret"))

    assert client.post("/mcp").status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer nope"}).status_code == 401
    # Host spoofing is irrelevant once a credential is required.
    assert client.post("/mcp", headers={"Host": "localhost"}).status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer s3cret"}).text == "ok"


@pytest.mark.parametrize("host,expected", [("127.0.0.1", True), ("localhost", True), ("::1", True),
                                           ("0.0.0.0", False), ("192.168.1.5", False), ("mcp.example.com", False)])
def test_is_loopback(host, expected):
    assert mcp_server._is_loopback(host) is expected


def test_http_mode_refuses_public_bind_without_token(monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", ["mcp_server.py", "--http", "--host", "0.0.0.0"])

    with pytest.raises(SystemExit) as exc:
        mcp_server.main()

    assert "MCP_AUTH_TOKEN" in str(exc.value)

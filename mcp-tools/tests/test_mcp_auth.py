"""Every /mcp endpoint requires the MCPTOOLS_TOKEN bearer token."""

import pytest
from starlette.testclient import TestClient

from tools import config

TOKEN = "mcp-test-token"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "0"}}}
HEADERS = {"Content-Type": "application/json",
           "Accept": "application/json, text/event-stream"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "MCPTOOLS_TOKEN", TOKEN)
    import server  # builds the Starlette app at import time

    # `with` runs the lifespan, which starts the MCP session managers that an
    # authorized request reaches.
    with TestClient(server.app, follow_redirects=False) as c:
        yield c


@pytest.mark.parametrize("path", ["/mcp/", "/mcp/web/"])
def test_missing_or_wrong_token_is_refused(client, path):
    assert client.post(path, json=INIT, headers=HEADERS).status_code == 401
    bad = {**HEADERS, "Authorization": "Bearer wrong"}
    assert client.post(path, json=INIT, headers=bad).status_code == 401
    basic = {**HEADERS, "Authorization": f"Basic {TOKEN}"}
    assert client.post(path, json=INIT, headers=basic).status_code == 401


@pytest.mark.parametrize("path", ["/mcp/", "/mcp/web/"])
def test_valid_token_reaches_the_mcp_server(client, path):
    ok = {**HEADERS, "Authorization": f"Bearer {TOKEN}"}
    assert client.post(path, json=INIT, headers=ok).status_code == 200


def test_unset_token_fails_closed(client, monkeypatch):
    monkeypatch.setattr(config, "MCPTOOLS_TOKEN", "")
    ok = {**HEADERS, "Authorization": "Bearer anything"}
    assert client.post("/mcp/", json=INIT, headers=ok).status_code == 503


def test_docs_and_health_stay_open(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/context").status_code == 200

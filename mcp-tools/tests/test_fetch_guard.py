"""fetch_url only reaches public internet addresses, including on redirects."""

import socket

import httpx
import pytest

from tools import web

PUBLIC = "93.184.215.14"
ADDRESSES = {
    "example.com": PUBLIC,
    "evil.example": "192.168.1.10",
    "metadata.example": "169.254.169.254",
    "cgnat.example": "100.64.0.1",
}


def _fake_getaddrinfo(host, port, *args, **kwargs):
    ip = ADDRESSES.get(host, host)  # IP literals resolve to themselves
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    monkeypatch.setattr(web.socket, "getaddrinfo", _fake_getaddrinfo)


def test_unresolvable_host_is_left_to_httpx(monkeypatch):
    def _fail(*a, **k):
        raise socket.gaierror("no such host")
    monkeypatch.setattr(web.socket, "getaddrinfo", _fail)
    assert web._blocked_reason("http://no-such-host.invalid/") is None


@pytest.mark.parametrize("url", [
    "http://evil.example/",
    "http://metadata.example/latest/meta-data/",
    "http://cgnat.example/",
    "http://10.0.0.1/",
    "http://127.0.0.1:8099/mcp/",
    "http://[::1]/",
    "http://[::ffff:127.0.0.1]/",
    "file:///etc/passwd",
    "http://host.docker.internal:8099/mcp/",   # not the allowlisted /context
    "http://host.docker.internal:8099/context/../mcp/",
    "http://host.docker.internal:8099/context/%2e%2e/approvals",
    "http://host.docker.internal:8099/contextual",
])
def test_non_public_targets_are_refused(url, monkeypatch):
    monkeypatch.setitem(ADDRESSES, "host.docker.internal", "172.17.0.1")
    assert web._blocked_reason(url) is not None


def test_public_and_allowlisted_targets_pass():
    assert web._blocked_reason("https://example.com/page") is None
    assert web._blocked_reason("http://host.docker.internal:8099/context/web") is None


def _serve(monkeypatch, handler):
    monkeypatch.setattr(web, "_TRANSPORT", httpx.MockTransport(handler))


def test_public_page_is_fetched(monkeypatch):
    _serve(monkeypatch, lambda req: httpx.Response(
        200, text="hello", headers={"content-type": "text/plain"}))
    out = web.fetch_url("https://example.com/a.txt")
    assert "\nhello\n" in out and out.startswith("<<<UNTRUSTED CONTENT from https://example.com/a.txt")


def test_redirect_into_lan_is_refused(monkeypatch):
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(302, headers={"location": "http://192.168.1.1/admin"})

    _serve(monkeypatch, handler)
    out = web.fetch_url("https://example.com/r")
    assert out.startswith("ERROR: refused to fetch")
    assert seen == ["https://example.com/r"]  # the LAN hop was never sent


def test_private_target_is_refused_before_any_request(monkeypatch):
    seen = []
    _serve(monkeypatch, lambda req: seen.append(req) or httpx.Response(200))
    assert web.fetch_url("http://evil.example/").startswith("ERROR: refused to fetch")
    assert seen == []

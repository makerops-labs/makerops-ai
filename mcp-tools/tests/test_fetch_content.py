"""fetch_url returns a page's main content, not its navigation, and strips
layout noise from extracted documents."""

import socket

import httpx
import pytest

from tools import web

NAV = "".join(f'<li><a href="/section-{i}">Section {i} of the site menu</a></li>' for i in range(60))
ARTICLE = ("<p>The Model Context Protocol was introduced by Anthropic in November 2024 as an "
           "open standard for connecting AI assistants to the systems where data lives. "
           "It defines clients and servers that exchange tools, resources and prompts.</p>") * 4
PAGE = (f"<html><head><title>MCP</title></head><body><nav><ul>{NAV}</ul></nav>"
        f"<main><article><h1>Model Context Protocol</h1>{ARTICLE}</article></main>"
        f"<footer>Cookie settings · Privacy · Terms</footer></body></html>")
INDEX = f"<html><body><nav><ul>{NAV}</ul></nav></body></html>"


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))])


def _serve(monkeypatch, html):
    """Serve `html` for every request; returns a request counter. Clears the
    page cache so each test downloads afresh."""
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    monkeypatch.setattr(web, "_PAGE_CACHE", {})
    monkeypatch.setattr(web, "_TRANSPORT", httpx.MockTransport(handler))
    return calls


def test_main_content_drops_navigation_and_leads_with_the_article(monkeypatch):
    _serve(monkeypatch, PAGE)
    out = web.fetch_url("https://example.com/mcp")
    assert "introduced by Anthropic in November 2024" in out
    assert "Section 12 of the site menu" not in out and "Cookie settings" not in out
    assert "[main content:" in out and "full_page=True" in out
    # The fact now sits near the top, inside even a small max_chars window.
    assert "November 2024" in web.fetch_url("https://example.com/mcp", max_chars=800)


def test_full_page_keeps_navigation(monkeypatch):
    _serve(monkeypatch, PAGE)
    out = web.fetch_url("https://example.com/mcp", full_page=True, max_chars=100000)
    assert "Section 12 of the site menu" in out and "November 2024" in out
    assert "[main content:" not in out


def test_link_only_page_keeps_its_text_and_full_page_keeps_its_links(monkeypatch):
    # trafilatura keeps a link list's text but drops the URLs; an agent that
    # wants to follow links asks for full_page (the docstring says so).
    _serve(monkeypatch, INDEX)
    assert "Section 12 of the site menu" in web.fetch_url("https://example.com/", max_chars=100000)
    full = web.fetch_url("https://example.com/", max_chars=100000, full_page=True)
    assert "(/section-12)" in full


def test_thin_extraction_falls_back_to_the_full_page(monkeypatch):
    import trafilatura

    monkeypatch.setattr(trafilatura, "extract", lambda *a, **k: "Menu")
    _serve(monkeypatch, PAGE)
    out = web.fetch_url("https://example.com/mcp", max_chars=100000)
    assert "Section 12 of the site menu" in out and "[main content:" not in out


def test_extraction_failure_falls_back(monkeypatch):
    import trafilatura

    def boom(*a, **k):
        raise ValueError("parser crashed")

    monkeypatch.setattr(trafilatura, "extract", boom)
    _serve(monkeypatch, PAGE)
    out = web.fetch_url("https://example.com/mcp", max_chars=100000)
    assert "November 2024" in out and "Section 12 of the site menu" in out


def test_truncation_applies_after_extraction(monkeypatch):
    _serve(monkeypatch, PAGE)
    out = web.fetch_url("https://example.com/mcp", max_chars=200)
    assert "[truncated at 200 of" in out
    assert "up to" in out and "start=200" in out   # below the ceiling: more is available


def test_max_chars_is_capped(monkeypatch):
    from tools import config
    monkeypatch.setattr(config, "FETCH_MAX_CHARS", 150)
    _serve(monkeypatch, PAGE)
    out = web.fetch_url("https://example.com/mcp", max_chars=120000)
    assert "[truncated at 150 of" in out and "start=150" in out


def test_start_pages_through_one_download(monkeypatch):
    calls = _serve(monkeypatch, PAGE)
    first = web.fetch_url("https://example.com/mcp", max_chars=100)
    second = web.fetch_url("https://example.com/mcp", max_chars=100, start=100)
    assert "start=100" in first
    assert "[chars 100–200 of" in second
    assert calls["n"] == 1      # the second part came from the page cache


def test_compact_drops_layout_noise_but_keeps_table_structure():
    raw = ("| Pin | Function |\n| --- | --- |\n|   |   |\n| GPIO0   |   UART0 TX   |\n"
           "\n\n\n\nNext paragraph.   \n|\n")
    assert web._compact(raw) == ("| Pin | Function |\n| --- | --- |\n| GPIO0 | UART0 TX |\n"
                                 "\nNext paragraph.")


def test_compact_leaves_fenced_code_alone():
    raw = "Intro\n```python\nx = 1\n\n\n\n|  a  |\n```\n\n\n\nEnd"
    assert web._compact(raw) == "Intro\n```python\nx = 1\n\n\n\n|  a  |\n```\n\nEnd"


def test_text_formats_are_not_compacted(monkeypatch):
    xml = "<root>\n\n\n\n  <a>  1  </a>\n</root>"
    monkeypatch.setattr(web, "_TRANSPORT", httpx.MockTransport(lambda req: httpx.Response(
        200, text=xml, headers={"content-type": "application/xml"})))
    assert "\n\n\n\n  <a>  1  </a>" in web.fetch_url("https://example.com/a.xml")


def test_empty_challenge_page_is_an_error(monkeypatch):
    # EUR-Lex answers automated clients with HTTP 202 and an empty body.
    monkeypatch.setattr(web, "_PAGE_CACHE", {})
    monkeypatch.setattr(web, "_TRANSPORT", httpx.MockTransport(
        lambda req: httpx.Response(202, content=b"", headers={"content-type": "text/html"})))
    out = web.fetch_url("https://eur-lex.example/doc")
    assert out.startswith("ERROR: https://eur-lex.example/doc returned no readable text (HTTP 202")
    assert web._PAGE_CACHE == {}

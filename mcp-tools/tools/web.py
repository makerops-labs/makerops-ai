"""Web domain: internet search via the local SearXNG instance and a
content-type-aware URL fetcher that can review (not execute) any file type.
"""

import ipaddress
import posixpath
import re
import socket
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlparse, urlsplit

import httpx
from fastmcp import FastMCP

from . import config, taint
from .client import DEFAULT_TIMEOUT

mcp = FastMCP(
    "web",
    instructions="Private web search (SearXNG) and content-type-aware page/document fetching.")
required_env = None  # always mounted

_TEXT_TYPES = ("application/json", "application/xml", "application/javascript",
               "application/x-yaml", "application/toml", "application/csv")
_DOC_EXTENSIONS = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/epub+zip": ".epub",
    "application/msword": ".doc",
    "application/vnd.ms-excel": ".xls",
}


@mcp.tool
def web_search(query: str, category: str = "general", max_results: int = 5) -> str:
    """Search the internet (via the local SearXNG metasearch engine).
    Returns a list of results with title, URL, and snippet. Categories:
    general, news, it, science, images, files."""
    try:
        resp = httpx.get(f"{config.SEARXNG_URL}/search",
                         params={"q": query, "format": "json",
                                 "categories": category},
                         timeout=DEFAULT_TIMEOUT)
    except httpx.ConnectError:
        return ("ERROR: connection to SearXNG refused — is searxng started? "
                f"(tried {config.SEARXNG_URL})")
    except httpx.HTTPError as exc:
        return f"ERROR: search request failed: {exc}"
    if resp.status_code == 403:
        return ("ERROR: SearXNG returned 403 — the json format is not enabled in "
                "its settings.yml (search.formats must include json).")
    if resp.status_code >= 400:
        return f"ERROR: SearXNG returned {resp.status_code}."

    results = resp.json().get("results", [])[:max(1, min(max_results, 20))]
    if not results:
        return f"No results for: {query}"
    lines = []
    for i, r in enumerate(results, 1):
        snippet = (r.get("content") or "").strip()
        lines.append(f"{i}. {r.get('title', '(untitled)')}\n   {r.get('url', '')}"
                     + (f"\n   {snippet}" if snippet else ""))
    return taint.wrap_untrusted(f"web search: {query}", "\n".join(lines))


def _detect_kind(content_type: str, url_path: str, head: bytes) -> tuple[str, str]:
    """Return (kind, extension) where kind ∈ html|text|document|image|binary."""
    ct = (content_type or "").split(";")[0].strip().lower()
    suffix = Path(urlparse(url_path).path).suffix.lower()

    # Never execute — flag executables by magic bytes regardless of headers.
    if head[:4] == b"\x7fELF" or head[:2] == b"MZ":
        return "binary", suffix or ".bin"
    if ct in ("text/html", "application/xhtml+xml") or head.lstrip()[:5].lower() in (b"<!doc", b"<html"):
        return "html", ".html"
    if ct in _DOC_EXTENSIONS:
        return "document", _DOC_EXTENSIONS[ct]
    if head[:4] == b"%PDF":
        return "document", ".pdf"
    if suffix in (".pdf", ".docx", ".xlsx", ".pptx", ".epub", ".doc", ".xls"):
        return "document", suffix
    if ct.startswith("image/"):
        return "image", suffix or "." + ct.split("/")[1]
    if ct.startswith("text/") or ct in _TEXT_TYPES or ct.endswith("+json") or ct.endswith("+xml"):
        return "text", suffix or ".txt"
    # Heuristic: mostly printable bytes → treat as text.
    sample = head[:1024]
    if sample and sum(b in (9, 10, 13) or 32 <= b < 127 for b in sample) / len(sample) > 0.9:
        return "text", suffix or ".txt"
    return "binary", suffix or ".bin"


def _full_page_markdown(html: str) -> str:
    """The whole page as markdown: menus, sidebars and footers included."""
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return markdownify(str(soup), heading_style="ATX", strip=["img"])


# Below this, an extraction is taken to have missed the page's content (an
# index or listing page whose "content" is its links), and the full page is
# returned instead.
MIN_MAIN_CONTENT_CHARS = 250


def _main_content(html: str, url: str) -> str:
    """The page's main content (article, README, product text) as markdown,
    without navigation, cookie banners, sidebars or footers. trafilatura
    scores the page's blocks by text density and keeps the dense ones."""
    import trafilatura

    try:
        text = trafilatura.extract(
            html, url=url or None, output_format="markdown", include_tables=True,
            include_links=True, include_images=False, include_comments=False,
            favor_recall=True)
    except Exception:  # noqa: BLE001 — extraction is an optimisation, never a failure
        return ""
    return text or ""


def _html_to_markdown(html: str, url: str = "", full_page: bool = False) -> tuple[str, str]:
    """(markdown, note). By default only the main content: on a typical site
    the first thousands of characters of a whole-page conversion are the
    menu, so a model reading the top of a page read nothing (2026-12-16
    research eval: 39 of 96 fetches asked for <= 4000 chars and got mostly
    navigation). Falls back to the full page when extraction finds little."""
    full = _full_page_markdown(html)
    if full_page:
        return full, ""
    main = _main_content(html, url)
    if len(main.strip()) < MIN_MAIN_CONTENT_CHARS:
        return full, ""
    note = (f"[main content: {len(main):,} of {len(full):,} chars; navigation and "
            f"boilerplate removed. full_page=True returns the whole page.]\n")
    return main, note


_EMPTY_TABLE_ROW = re.compile(r"^\s*(\|\s*)+$")
_TABLE_SPACES = re.compile(r"[ \t]{2,}")


def _compact(text: str) -> str:
    """Drop layout noise that carries no content: table rows with only empty
    cells (common in PDF extraction), padding inside table rows, and runs of
    blank lines. Fenced code blocks are left exactly as they are."""
    out, blank, fenced = [], 0, False
    for line in text.splitlines():
        line = line.rstrip()
        if line.lstrip().startswith("```"):
            fenced = not fenced
            out.append(line)
            blank = 0
            continue
        if fenced:
            out.append(line)
            continue
        if _EMPTY_TABLE_ROW.match(line):
            continue
        if line.lstrip().startswith("|"):
            line = _TABLE_SPACES.sub(" ", line)
        if not line:
            blank += 1
            if blank > 1:
                continue
        else:
            blank = 0
        out.append(line)
    return "\n".join(out).strip("\n")


class FetchBlocked(Exception):
    """Raised by the request hook when a URL (or a redirect hop) points at a
    non-public address."""


def _blocked_reason(url: str) -> str | None:
    """None if url may be fetched, else why not.

    Only public internet addresses are allowed: private, loopback,
    link-local, carrier-grade NAT, multicast and reserved ranges are refused,
    so fetched text or a prompt can't steer fetch_url into LAN services
    (the stack's own APIs, the router, cloud metadata). Every resolved
    address must be public. Residual risk: DNS can change between this check
    and httpx's own lookup (rebinding) — acceptable for a read-only GET."""
    parts = urlsplit(url)
    if _allowlisted(parts):
        return None
    if parts.scheme not in ("http", "https"):
        return f"only http(s) URLs can be fetched (got '{parts.scheme}')"
    host = parts.hostname
    if not host:
        return "the URL has no host"
    try:
        infos = socket.getaddrinfo(host, parts.port or 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return None  # unresolvable: let httpx report the DNS failure
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        mapped = getattr(ip, "ipv4_mapped", None)
        if not ip.is_global or (mapped is not None and not mapped.is_global):
            return f"{host} resolves to the non-public address {ip}"
    return None


def _allowlisted(parts) -> bool:
    """True if the URL falls under a FETCH_INTERNAL_ALLOW prefix — same
    scheme and host:port, and a path inside the prefix's path after decoding
    and resolving dot-segments (so /context/../mcp/ doesn't qualify)."""
    path = posixpath.normpath(unquote(parts.path) or "/")
    for prefix in config.FETCH_INTERNAL_ALLOW:
        allowed = urlsplit(prefix)
        base = allowed.path.rstrip("/") or "/"
        if ((parts.scheme, parts.netloc.lower()) == (allowed.scheme, allowed.netloc.lower())
                and (path == base or path.startswith(base.rstrip("/") + "/"))):
            return True
    return False


def _check_request(request: httpx.Request) -> None:
    """httpx request hook: runs for the first request AND every redirect hop."""
    reason = _blocked_reason(str(request.url))
    if reason:
        raise FetchBlocked(reason)


_TRANSPORT: httpx.BaseTransport | None = None  # tests substitute a MockTransport


# Recently fetched pages, so paging through one document with `start`
# downloads and extracts it once. Keyed by (url, full_page); short-lived and
# small, because pages change and each entry can be large.
_PAGE_CACHE: dict[tuple[str, bool], tuple[float, str, str]] = {}
_PAGE_CACHE_TTL_S = 600
_PAGE_CACHE_MAX = 16


def _load_text(url: str, full_page: bool) -> tuple[str | None, str, str]:
    """(final, text, note): `final` is a complete answer (an error, an image's
    metadata, a binary file report) to return as-is; otherwise `text` is the
    page's reviewable text and `note` the extraction header."""
    key = (url, full_page)
    hit = _PAGE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _PAGE_CACHE_TTL_S:
        return None, hit[1], hit[2]
    try:
        with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0),
                          follow_redirects=True, transport=_TRANSPORT,
                          event_hooks={"request": [_check_request]},
                          headers={"User-Agent": "makerops-mcp-tools/0.1"}) as client, \
                client.stream("GET", url) as resp:
            if resp.status_code >= 400:
                return f"ERROR: {url} returned HTTP {resp.status_code}.", "", ""
            content_type = resp.headers.get("content-type", "")
            declared_len = resp.headers.get("content-length")
            chunks, total = [], 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > config.FETCH_MAX_DOWNLOAD_BYTES:
                    return (f"ERROR: download exceeds the "
                            f"{config.FETCH_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB "
                            f"limit (declared size: {declared_len or 'unknown'})."), "", ""
                chunks.append(chunk)
            body = b"".join(chunks)
    except FetchBlocked as exc:
        return (f"ERROR: refused to fetch {url}: {exc}. fetch_url only reaches "
                f"public internet addresses."), "", ""
    except httpx.ConnectError as exc:
        return f"ERROR: could not connect to {url}: {exc}", "", ""
    except httpx.HTTPError as exc:
        return f"ERROR: fetching {url} failed: {exc}", "", ""

    kind, ext = _detect_kind(content_type, url, body[:4096])
    note = ""

    if kind == "html":
        text, note = _html_to_markdown(
            body.decode(resp.encoding or "utf-8", errors="replace"), str(resp.url), full_page)
        text = _compact(text)
    elif kind == "text":
        text = body.decode(resp.encoding or "utf-8", errors="replace")
    elif kind == "document":
        text, note = _extract_document(body, ext)
        text = _compact(text)
    elif kind == "image":
        return _image_metadata(url, body, content_type), "", ""
    else:
        is_exe = body[:4] == b"\x7fELF" or body[:2] == b"MZ"
        return (f"BINARY FILE (not reviewed as text, never executed): {url}\n"
                f"- declared type: {content_type or 'unknown'}\n"
                f"- detected: {'executable' if is_exe else 'unknown binary'}\n"
                f"- size: {len(body)} bytes"), "", ""

    if text.startswith("ERROR:"):
        return text, "", ""
    if not text.strip():
        # e.g. EUR-Lex answers bots with HTTP 202 and an empty body (a
        # JavaScript challenge): say so instead of returning an empty page.
        return (f"ERROR: {url} returned no readable text (HTTP {resp.status_code}, "
                f"{len(body):,} bytes); the site may block automated reading or need "
                f"JavaScript. Try another copy of the document or another source."), "", ""
    text = "\n".join(line.rstrip() for line in text.splitlines())
    if len(_PAGE_CACHE) >= _PAGE_CACHE_MAX:
        _PAGE_CACHE.pop(min(_PAGE_CACHE, key=lambda k: _PAGE_CACHE[k][0]))
    _PAGE_CACHE[key] = (time.monotonic(), text, note)
    return None, text, note


@mcp.tool
def fetch_url(url: str, max_chars: int = 8000, full_page: bool = False,
              start: int = 0) -> str:
    """Fetch a URL and return its content as reviewable text. Web pages come
    back as their main content in markdown (article, README, product text),
    with navigation, menus and footers removed (when too little content is
    found, the whole page comes back instead); set full_page=True when you
    need the whole page, e.g. a site's navigation or an index of links.
    JSON/XML/CSV/source code come back as-is, and documents like
    PDF/docx/xlsx/pptx as extracted text. Images and executables are never
    rendered or run — only their metadata is reported. Only public internet
    addresses can be fetched: LAN, localhost and other private addresses are
    refused, including via redirects. max_chars is capped at 20,000 (set by
    FETCH_MAX_CHARS). start: character offset to read from, for paging
    through a long document (the truncation note gives the next offset)."""
    final, text, note = _load_text(url, full_page)
    if final is not None:
        return final
    limit = max(1, min(max_chars, config.FETCH_MAX_CHARS))
    start = max(0, min(start, len(text)))
    end = min(len(text), start + limit)
    part = text[start:end]
    if start:
        part = f"[chars {start:,}–{end:,} of {len(text):,}]\n" + part
    if end < len(text):
        if limit < config.FETCH_MAX_CHARS:
            hint = (f"re-fetch with a larger max_chars (up to {config.FETCH_MAX_CHARS}), "
                    f"or start={end} for the next part")
        else:
            hint = f"for the next part, fetch again with start={end}"
        part += f"\n... [truncated at {end:,} of {len(text):,} chars; {hint}]"
    return taint.wrap_untrusted(url, (note + part) if note and not start else part)


def _extract_document(body: bytes, ext: str) -> tuple[str, str]:
    from markitdown import MarkItDown

    with tempfile.NamedTemporaryFile(suffix=ext, dir=str(config.DATA_DIR),
                                     delete=True) as tmp:
        tmp.write(body)
        tmp.flush()
        try:
            result = MarkItDown().convert(tmp.name)
        except Exception as exc:
            return f"ERROR: could not extract text from {ext} document: {exc}", ""
    return result.text_content or "(document contained no extractable text)", \
        f"[extracted from {ext} document, {len(body)} bytes]\n\n"


def _image_metadata(url: str, body: bytes, content_type: str) -> str:
    dims = "unknown"
    try:
        import io

        from PIL import Image
        with Image.open(io.BytesIO(body)) as img:
            dims = f"{img.width}x{img.height} ({img.format})"
    except Exception:
        pass
    return (f"IMAGE FILE (metadata only, content not analyzed): {url}\n"
            f"- type: {content_type or 'unknown'}\n"
            f"- dimensions: {dims}\n"
            f"- size: {len(body)} bytes")

"""Primary text for an item, fetched by code. Grading is grounded against exactly this
text: a quoted result that isn't in it downgrades the finding (see grade.py)."""

from __future__ import annotations

import re
import urllib.request
from html.parser import HTMLParser

from .collect import UA

MAX_TEXT = 12000
_SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip += 1
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.startswith("http"):
                self.links.append(href)
        if tag in {"p", "br", "li", "h1", "h2", "h3", "h4", "tr", "pre", "div"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, list[str]]:
    p = _Text()
    p.feed(html)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text, p.links


def page_text(url: str, timeout: int = 45) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        ctype = r.headers.get("Content-Type", "")
        raw = r.read(3_000_000)
    body = raw.decode("utf-8", errors="replace")
    if "html" not in ctype:
        return body[:MAX_TEXT]
    text, links = html_to_text(body)
    code_links = [link for link in dict.fromkeys(links)
                  if re.search(r"github\.com/[^/]+/[^/]+|huggingface\.co/", link)][:15]
    if code_links:
        text += "\n\nLinks on the page: " + " ".join(code_links)
    return text[:MAX_TEXT]


def primary_text(item: dict) -> str:
    src = item["source"]
    if src.startswith("github:"):
        return (item.get("text") or item["excerpt"])[:MAX_TEXT]
    if src.startswith("hf:"):
        try:
            return page_text(f"https://huggingface.co/{item['title']}/raw/main/README.md")
        except OSError:
            return item["excerpt"]
    if src.startswith("reddit:"):
        text = item.get("text") or item["excerpt"]
        m = re.search(r"Linked: (\S+)", text)
        body = text.split("Linked:")[0]
        if m and len(body) < 400 and "reddit.com" not in m.group(1) and "redd.it" not in m.group(1):
            try:
                text += "\n\nLinked page:\n" + page_text(m.group(1))
            except OSError:
                pass
        return text[:MAX_TEXT]
    try:
        return page_text(item["url"])
    except OSError:
        return item.get("text") or item["excerpt"]

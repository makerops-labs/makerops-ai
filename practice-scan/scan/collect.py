"""Collect items by code. The model only ever sees, grades and cites items made here.

Every fetcher returns dicts {source, title, date, url, excerpt} plus optional `text`
(the full primary text when the listing already carries it, e.g. release notes).
A source that fails is recorded and skipped; it never fails the run.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from . import SOURCES, WORKSPACE

EXCERPT = 700
UA = "practice-scan/0.1 (local research digest)"


def _get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _clip(text: str, n: int = EXCERPT) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def load_sources(path: Path = SOURCES) -> dict:
    return yaml.safe_load(path.read_text())


def github_releases(repo: str, since: date, max_items: int = 30) -> list[dict]:
    out = subprocess.run(["gh", "api", f"repos/{repo}/releases?per_page={max_items}"],
                         capture_output=True, text=True, timeout=120, check=True)
    rel = [r for r in json.loads(out.stdout)
           if r.get("published_at") and not r.get("draft")
           and date.fromisoformat(r["published_at"][:10]) >= since]
    return [{"source": f"github:{repo}",
             "title": f"{repo} {r['tag_name']}" + (" (pre-release)" if r.get("prerelease") else ""),
             "date": r["published_at"][:10], "url": r["html_url"],
             "excerpt": _clip(r.get("body") or ""), "text": r.get("body") or ""} for r in rel]


def github_latest_tag(repo: str) -> str | None:
    out = subprocess.run(["gh", "api", f"repos/{repo}/releases?per_page=1"],
                         capture_output=True, text=True, timeout=60)
    rows = json.loads(out.stdout or "[]") if out.returncode == 0 else []
    return rows[0]["tag_name"] if rows else None


def hf_new_models(author: str, since: date, limit: int = 20) -> list[dict]:
    rows = json.loads(_get(f"https://huggingface.co/api/models?author={urllib.parse.quote(author)}"
                           f"&sort=createdAt&direction=-1&limit={limit}"))
    out = []
    for m in rows:
        created = (m.get("createdAt") or "")[:10]
        if not created or date.fromisoformat(created) < since:
            continue
        out.append({"source": f"hf:{author}", "title": m["id"], "date": created,
                    "url": f"https://huggingface.co/{m['id']}",
                    "excerpt": _clip(f"task: {m.get('pipeline_tag') or 'unknown'}; "
                                     f"library: {m.get('library_name') or 'unknown'}; "
                                     f"tags: {', '.join((m.get('tags') or [])[:12])}")})
    return out


def arxiv(query: str, since: date, max_items: int = 8) -> list[dict]:
    url = ("https://export.arxiv.org/api/query?" + urllib.parse.urlencode(
        {"search_query": query, "sortBy": "submittedDate", "sortOrder": "descending",
         "max_results": max_items}))
    root = ET.fromstring(_get(url))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in root.findall("a:entry", ns):
        pub = e.findtext("a:published", "", ns)[:10]
        if not pub or date.fromisoformat(pub) < since:
            continue
        summary = e.findtext("a:summary", "", ns)
        out.append({"source": "arxiv", "title": _clip(e.findtext("a:title", "", ns), 200), "date": pub,
                    "url": e.findtext("a:id", "", ns), "excerpt": _clip(summary),
                    "text": " ".join(summary.split())})
    return out


def hn(query: str, since: date, min_points: int = 100, max_items: int = 8) -> list[dict]:
    ts = int(datetime.combine(since, datetime.min.time(), tzinfo=timezone.utc).timestamp())
    url = ("https://hn.algolia.com/api/v1/search?" + urllib.parse.urlencode(
        {"tags": "story", "query": query, "hitsPerPage": max_items,
         "numericFilters": f"points>{min_points},created_at_i>{ts}"}))
    out = []
    for h in json.loads(_get(url)).get("hits", []):
        link = h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}"
        out.append({"source": "hn", "title": h.get("title", ""), "date": h.get("created_at", "")[:10],
                    "url": link, "excerpt": _clip(f"{h.get('points')} points, {h.get('num_comments')} "
                                                  f"comments on Hacker News. " + (h.get("story_text") or ""))})
    return out


def reddit_top(sub: str, since: date, min_score: int = 300, limit: int = 25) -> list[dict]:
    data = json.loads(_get(f"https://www.reddit.com/r/{sub}/top.json?t=week&limit={limit}"))
    out = []
    for c in data.get("data", {}).get("children", []):
        p = c.get("data", {})
        day = datetime.fromtimestamp(p.get("created_utc", 0), tz=timezone.utc).date()
        if p.get("score", 0) < min_score or day < since:
            continue
        permalink = "https://www.reddit.com" + p.get("permalink", "")
        body = p.get("selftext") or ""
        out.append({"source": f"reddit:{sub}", "title": p.get("title", ""), "date": day.isoformat(),
                    "url": permalink, "excerpt": _clip(f"{p.get('score')} upvotes. {body}"),
                    "text": f"{p.get('title', '')}\n\n{body}\n\nLinked: {p.get('url') or ''}"})
    return out


# ── Pins: what the stack runs vs. what upstream has ─────────────────────────

def read_pin(pin: dict | None) -> str | None:
    if not pin:
        return None
    try:
        text = (WORKSPACE / pin["file"]).read_text()
    except OSError:
        return None
    m = re.search(pin["regex"], text)
    return m.group(1) if m else None


def compose_images() -> list[tuple[str, str]]:
    """(image without tag/digest, compose file) for the AI stack's compose files: all of
    makerops-ai plus makerops-core/ai (core's business services are out of scope)."""
    out = []
    for root in ("makerops-ai", "makerops-core/ai"):
        for f in sorted((WORKSPACE / root).glob("**/docker-compose*.yml")):
            if "/data/" in str(f):
                continue
            for m in re.finditer(r"^\s*image:\s*['\"]?([^'\"\s]+)", f.read_text(), re.M):
                ref = m.group(1).split("@")[0]
                name = ref.rsplit(":", 1)[0] if ":" in ref.split("/")[-1] else ref
                out.append((name, str(f.relative_to(WORKSPACE))))
    return out


def unwatched_images(cfg: dict) -> list[tuple[str, str]]:
    """Images in the stack that no watchlist component claims: the list must follow the stack."""
    watched = {i for c in cfg["components"] for i in c.get("images", [])}
    local = tuple(cfg.get("local_image_prefixes", []))
    return [(name, f) for name, f in compose_images()
            if name not in watched and not name.startswith(local) and "${" not in name]


# ── One collection pass ─────────────────────────────────────────────────────

def collect(cfg: dict, since: date) -> tuple[list[dict], list[dict], list[str]]:
    """Returns (items, component status rows, source errors)."""
    items: list[dict] = []
    status: list[dict] = []
    errors: list[str] = []

    def attempt(label: str, fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except Exception as exc:  # noqa: BLE001 — one source failing never fails the run
            errors.append(f"{label}: {type(exc).__name__}: {_clip(str(exc), 200)}")
            return None

    for c in cfg["components"]:
        repo = c.get("repo")
        if not repo:
            continue
        latest = attempt(f"latest {repo}", github_latest_tag, repo)
        status.append({"name": c["name"], "repo": repo, "pinned": read_pin(c.get("pin")),
                       "latest": latest})
        if c.get("release_notes"):
            items += attempt(f"releases {repo}", github_releases, repo, since) or []
    for author in cfg.get("hf_authors", []):
        items += attempt(f"hf {author}", hf_new_models, author, since) or []
    for q in cfg.get("arxiv", []):
        items += attempt(f"arxiv {q}", arxiv, q, since) or []
    hn_cfg = cfg.get("hn", {})
    for q in hn_cfg.get("queries", []):
        items += attempt(f"hn {q}", hn, q, since, hn_cfg.get("min_points", 100)) or []
    rd = cfg.get("reddit", {})
    for sub in rd.get("subs", []):
        items += attempt(f"reddit {sub}", reddit_top, sub, since, rd.get("min_score", 300)) or []

    seen_urls, unique = set(), []
    for it in items:
        if it["url"] not in seen_urls:
            seen_urls.add(it["url"])
            unique.append(it)
    return unique, status, errors


def window_start(days: int, today: date) -> date:
    return today - timedelta(days=days)

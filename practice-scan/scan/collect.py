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


def github_releases(repo: str, since: date, max_items: int = 30, pattern: str | None = None) -> list[dict]:
    out = subprocess.run(["gh", "api", f"repos/{repo}/releases?per_page={100 if pattern else max_items}"],
                         capture_output=True, text=True, timeout=120, check=True)
    rel = [r for r in json.loads(out.stdout)
           if r.get("published_at") and not r.get("draft")
           and (not pattern or re.search(pattern, r["tag_name"]))
           and date.fromisoformat(r["published_at"][:10]) >= since]
    return [{"source": f"github:{repo}",
             "title": f"{repo} {r['tag_name']}" + (" (pre-release)" if r.get("prerelease") else ""),
             "date": r["published_at"][:10], "url": r["html_url"],
             "excerpt": _clip(r.get("body") or ""), "text": r.get("body") or ""} for r in rel]


def github_latest_release(repo: str, pattern: str | None = None) -> dict | None:
    """Newest published, non-pre-release release whose tag matches `pattern` (all tags when
    None). llama.cpp tags every nightly `b<build>` and its stable releases `v<X.Y.Z>`;
    the stack follows the stable channel, so its component sets `latest_pattern: '^v'`."""
    # The repo's designated "latest" release first: nightlies can crowd a stable
    # release out of the first pages of the list.
    out = subprocess.run(["gh", "api", f"repos/{repo}/releases/latest"],
                         capture_output=True, text=True, timeout=60)
    rows = [json.loads(out.stdout)] if out.returncode == 0 and out.stdout.strip() else []
    out = subprocess.run(["gh", "api", f"repos/{repo}/releases?per_page=100"],
                         capture_output=True, text=True, timeout=60)
    rows += json.loads(out.stdout or "[]") if out.returncode == 0 else []
    for r in rows:
        if r.get("draft") or r.get("prerelease"):
            continue
        if pattern and not re.search(pattern, r["tag_name"]):
            continue
        return {"tag": r["tag_name"], "body": r.get("body") or ""}
    return None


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


def hf_daily_papers(since: date, today: date, min_upvotes: int = 10) -> list[dict]:
    """Hugging Face Daily Papers: arXiv papers picked and upvoted by the community, one
    listing per day. Higher signal than raw keyword search; free, no key."""
    out, day = [], since
    while day <= today:
        rows = json.loads(_get(f"https://huggingface.co/api/daily_papers?date={day.isoformat()}&limit=100"))
        for r in rows:
            p = r.get("paper") or {}
            if (p.get("upvotes") or 0) < min_upvotes or not p.get("id"):
                continue
            out.append({"source": "hf-papers", "title": p.get("title", "").strip(),
                        "date": day.isoformat(), "url": f"https://arxiv.org/abs/{p['id']}",
                        "excerpt": _clip(p.get("summary") or "")})
        day += timedelta(days=1)
    return out


def _feed_date(text: str | None) -> date | None:
    if not text:
        return None
    text = text.strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(text).date()
    except (TypeError, ValueError):
        return None


def feed(name: str, url: str, since: date, max_items: int = 10) -> list[dict]:
    """One RSS 2.0 or Atom feed (practitioner blogs, project discussion boards)."""
    root = ET.fromstring(_get(url))
    atom = "{http://www.w3.org/2005/Atom}"
    out = []
    if root.tag == f"{atom}feed":
        entries = root.findall(f"{atom}entry")
        for e in entries:
            link = e.find(f"{atom}link[@rel='alternate']")
            if link is None:  # Element truthiness counts children, so test None explicitly
                link = e.find(f"{atom}link")
            out.append((e.findtext(f"{atom}title"), link.get("href") if link is not None else None,
                        e.findtext(f"{atom}published") or e.findtext(f"{atom}updated"),
                        e.findtext(f"{atom}summary") or e.findtext(f"{atom}content")))
    else:
        for e in root.iter("item"):
            out.append((e.findtext("title"), e.findtext("link"), e.findtext("pubDate"),
                        e.findtext("description")))
    items = []
    for title, link, when, summary in out:
        d = _feed_date(when)
        if not link or not d or d < since:
            continue
        items.append({"source": f"feed:{name}", "title": (title or "").strip(), "date": d.isoformat(),
                      "url": link.strip(), "excerpt": _clip(re.sub(r"<[^>]+>", " ", summary or ""))})
        if len(items) >= max_items:
            break
    return items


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

def collect(cfg: dict, since: date, today: date | None = None) -> tuple[list[dict], list[dict], list[str]]:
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
        rel = attempt(f"latest {repo}", github_latest_release, repo, c.get("latest_pattern"))
        base = None
        if rel and c.get("latest_base_regex"):
            m = re.search(c["latest_base_regex"], rel["body"])
            base = m.group(1) if m else None
        status.append({"name": c["name"], "repo": repo, "pinned": read_pin(c.get("pin")),
                       "latest": rel["tag"] if rel else None, "latest_base": base})
        if c.get("release_notes"):
            items += attempt(f"releases {repo}", github_releases, repo, since,
                             pattern=c.get("latest_pattern")) or []
    for author in cfg.get("hf_authors", []):
        items += attempt(f"hf {author}", hf_new_models, author, since) or []
    hfp = cfg.get("hf_daily_papers") or {}
    if hfp:
        items += attempt("hf daily papers", hf_daily_papers, since, today or date.today(),
                         hfp.get("min_upvotes", 10)) or []
    for f in cfg.get("feeds", []):
        items += attempt(f"feed {f['name']}", feed, f["name"], f["url"], since,
                         f.get("max_items", 10)) or []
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
        it["url"] = canonical_url(it["url"])
        if it["url"] not in seen_urls:
            seen_urls.add(it["url"])
            unique.append(it)
    return unique, status, errors


def canonical_url(url: str) -> str:
    """One spelling per arXiv paper (the arXiv API gives http + version, HF Daily Papers
    gives https without), so a paper found by both is collected and graded once."""
    m = re.match(r"https?://arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?", url)
    return f"https://arxiv.org/abs/{m.group(1)}" if m else url


def window_start(days: int, today: date) -> date:
    return today - timedelta(days=days)

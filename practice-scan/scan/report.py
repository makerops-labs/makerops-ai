"""Experiment cards, watch notes, the outcome ledger and the weekly brief (all under data/)."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import DATA, STATE

CARDS = DATA / "cards"
BRIEFS = DATA / "briefs"
WATCH = STATE / "watch.json"
SEEN = STATE / "seen.json"
RESULTS = DATA / "results.jsonl"
WATCH_DAYS = 120
OUTCOMES = ("adopted", "rejected", "inconclusive", "skipped")


def _load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _save(path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False))


# ── Seen items (a run never re-grades what an earlier run saw) ──────────────

def load_seen() -> dict:
    return _load(SEEN, {})


def mark_seen(urls: list[str], today: date) -> None:
    seen = load_seen()
    for u in urls:
        seen.setdefault(u, today.isoformat())
    cutoff = (today - timedelta(days=365)).isoformat()
    _save(SEEN, {u: d for u, d in seen.items() if d >= cutoff})


# ── Watch notes (grade C: kept for 120 days, waiting for a second source) ───

def load_watch(today: date) -> list[dict]:
    cutoff = (today - timedelta(days=WATCH_DAYS)).isoformat()
    return [w for w in _load(WATCH, []) if w["date"] >= cutoff and w.get("status", "open") == "open"]


def update_watch(findings: list[dict], today: date) -> list[dict]:
    allw = _load(WATCH, [])
    cutoff = (today - timedelta(days=WATCH_DAYS)).isoformat()
    allw = [w for w in allw if w["date"] >= cutoff]
    confirmed = {f["confirms_watch"] for f in findings if f["grade"] in ("A", "B") and f.get("confirms_watch")}
    for w in allw:
        if w["id"] in confirmed:
            w["status"] = "confirmed"
    added = []
    n = sum(1 for w in allw if w["id"].startswith(f"W-{today:%Y%m%d}-"))
    for f in findings:
        if f["grade"] == "C":
            n += 1
            w = {"id": f"W-{today:%Y%m%d}-{n}", "claim": f["claim"][:240], "url": f["url"],
                 "date": today.isoformat(), "status": "open"}
            allw.append(w)
            added.append(w)
    _save(WATCH, allw)
    return added


# ── Experiment cards ────────────────────────────────────────────────────────

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "finding"


def write_card(f: dict, today: date) -> str:
    CARDS.mkdir(parents=True, exist_ok=True)
    card_id = f"{today:%Y%m%d}-{_slug(f['title'])}"
    e = f["experiment"]
    repro = "\n".join(f"- {u}" for u in f["reproducible"]) or "- none linked"
    notes = "; ".join(f.get("rule_notes", [])) or "none"
    (CARDS / f"{card_id}.md").write_text(f"""---
id: {card_id}
status: proposed
grade: {f['grade']}
topic: {f['topic']}
judge: {e['judge']}
gpu_hours: {e['gpu_hours']}
source: {f['url']}
created: {today.isoformat()}
---
# {f['title']}

**Claim.** {f['claim']}

**Evidence (verbatim from the source).** "{f['evidence_quote']}"

**Reproduce with:**
{repro}

**Applies to:** {f['applies_to']}

## Experiment

- **Hypothesis:** {e['hypothesis']}
- **Change:** {e['change']}
- **Judged by:** {e['judge']}. Two runs before and two after; keep the change only if it wins
  on both, then land it as a PR (a practice worth keeping also goes into docs/guidance/).
- **Expected gain:** {e['expected_gain']}
- **Cost:** about {e['gpu_hours']} GPU hours

Grading notes: model proposed {f['model_grade']}; rules: {notes}.

Record the outcome: `python3 -m scan record {card_id} adopted|rejected|inconclusive|skipped --evidence "<runs or PR>"`
""")
    return card_id


def record(card_id: str, outcome: str, evidence: str, today: date) -> None:
    if outcome not in OUTCOMES:
        raise SystemExit(f"outcome must be one of {', '.join(OUTCOMES)}")
    path = CARDS / f"{card_id}.md"
    if not path.exists():
        raise SystemExit(f"no card {card_id} in {CARDS}")
    text = path.read_text()
    path.write_text(re.sub(r"^status: \w+$", f"status: {outcome}", text, count=1, flags=re.M))
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a") as fh:
        fh.write(json.dumps({"card": card_id, "outcome": outcome, "evidence": evidence,
                             "date": today.isoformat()}) + "\n")


def open_cards() -> list[tuple[str, str]]:
    out = []
    for p in sorted(CARDS.glob("*.md")) if CARDS.exists() else []:
        m = re.search(r"^status: (\w+)$", p.read_text(), re.M)
        if m and m.group(1) == "proposed":
            out.append((p.stem, p.read_text().split("\n# ", 1)[-1].split("\n", 1)[0]))
    return out


# ── The weekly brief ────────────────────────────────────────────────────────

def is_behind(s: dict) -> bool:
    """Running version differs from upstream's latest. A component that follows a stable
    channel while running a newer nightly (llama.cpp: pinned b13024, stable v1.1.1 built
    from b12977) is not behind: `latest_base` is the nightly the stable release came from."""
    pinned, latest = s.get("pinned"), s.get("latest")
    if not pinned or not latest or pinned.lstrip("v") == latest.lstrip("v"):
        return False
    base = s.get("latest_base")
    if base and re.fullmatch(r"b\d+", pinned) and re.fullmatch(r"b\d+", base):
        return int(base[1:]) > int(pinned[1:])
    return True


def brief(today: date, *, collected: int, new: int, screened: list[dict], findings: list[dict],
          cards: list[str], watch_added: list[dict], status: list[dict],
          unwatched: list[tuple[str, str]], errors: list[str], since: date,
          releases: list[dict] | None = None, trim: list[str] | None = None) -> str:
    by = {g: [f for f in findings if f["grade"] == g] for g in ("A", "B", "C", "drop")}
    out = [f"# Practice scan, {today.isoformat()}", "",
           f"Window {since.isoformat()} to {today.isoformat()}: {collected} items collected, {new} new, "
           f"{len(screened)} relevant, {len(findings)} graded "
           f"(A {len(by['A'])}, B {len(by['B'])}, C {len(by['C'])}, dropped {len(by['drop'])}). "
           f"{len(cards)} new experiment card(s).", ""]

    behind = [s for s in status if is_behind(s)]
    if behind:
        out += ["## Updates available", ""] + [
            f"- {s['name']}: running {s['pinned']}, latest {s['latest']} (github.com/{s['repo']}/releases)"
            for s in behind] + [""]

    if releases:
        out += ["## Component releases this week", ""]
        for r in releases:
            out.append(f"- **{r['name']}** ({', '.join(r['tags'][:6])}{', …' if len(r['tags']) > 6 else ''}): "
                       f"upgrade {r['upgrade']}. {r['why']}")
            out += [f"    - {h}" for h in r["highlights"]]
            out += [f"    - Breaking: {b}" for b in r["breaking"]]
        out.append("")

    if by["A"] or by["B"]:
        out += ["## New experiment cards", ""]
        for f in by["A"] + by["B"]:
            out.append(f"- **{f['grade']}** [{f['title']}]({f['url']}): {f['claim']} "
                       f"Judge: {f['experiment']['judge']}, about {f['experiment']['gpu_hours']} GPU h.")
        out.append("")
    if watch_added:
        out += ["## Watching (grade C, needs a second source)", ""] + [
            f"- {w['id']}: {w['claim']} ([source]({w['url']}))" for w in watch_added] + [""]

    pending = open_cards()
    if pending:
        out += [f"## Cards waiting for a run ({len(pending)})", ""] + [
            f"- {cid}: {title}" for cid, title in pending[:15]] + [""]
    if unwatched:
        out += ["## Stack images with no watchlist entry", "",
                "Add a component to practice-scan/sources.yaml for each:", ""] + [
            f"- {name} ({f})" for name, f in unwatched] + [""]
    out += trim or []
    if errors:
        out += ["## Sources that failed this run", ""] + [f"- {e}" for e in errors] + [""]
    return "\n".join(out)


def save_brief(text: str, today: date) -> str:
    BRIEFS.mkdir(parents=True, exist_ok=True)
    path = BRIEFS / f"{today.isoformat()}.md"
    path.write_text(text)
    return str(path)

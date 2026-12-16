"""Pure validation and scoring for the research eval (no network, no models).

A brief is scored on five things:
  - facts: every expected fact appears (fact tasks), or the brief says the
    answer is not public (unanswerable tasks)
  - citation validity: every cited URL was actually fetched this run
  - claim support: a cross-family judge (judge.py) read the fetched pages and
    found each cited finding SUPPORTED by its own sources
  - primary source: at least one citation on the task's primary domains
  - stopping: the run ended through final_answer, not the max-steps cut-off
    (a forced answer skips the citation gate)
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))           # evals/: the ops eval's helpers
from scoring import mentions  # noqa: E402  (numbers match as whole numbers)

# The researcher's own citation gate defines what a cited URL is and when two
# spellings are the same URL; load it by path so the eval can never drift from
# it and CI needs no smolagents install (citations.py imports only `re`).
_spec = importlib.util.spec_from_file_location(
    "_researcher_citations", HERE.parents[1] / "smolagents" / "agents" / "citations.py")
citations = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(citations)

KINDS = {"fact", "unanswerable"}
# The judge decides SUPPORTED / NOT_SUPPORTED (judge.py); UNKNOWN exists only
# as an owner label for a page that won't load, and is left out of agreement.
VERDICTS = {"SUPPORTED", "NOT_SUPPORTED", "UNKNOWN"}
JUDGED = {"SUPPORTED", "NOT_SUPPORTED"}
# A finding counts as supported only if the judge says so; below this share of
# decided findings (SUPPORTED + NOT_SUPPORTED) the brief fails.
MIN_SUPPORT = 0.8

# How a brief says "this isn't public" (unanswerable tasks).
NOT_PUBLIC = ["not public", "no public", "not publicly", "isn't public", "is not published",
              "not published", "not disclosed", "doesn't disclose", "does not disclose",
              "could not find", "couldn't find", "could not establish", "couldn't establish",
              "no official figure", "no official data", "not available", "unavailable",
              "does not publish", "doesn't publish", "not released", "unable to find",
              "unable to establish", "no reliable", "not reported", "never been published",
              "never published", "no such figure", "does not exist", "doesn't exist",
              "not broken out", "no authoritative", "is unknown"]


def validate(doc: dict) -> list[str]:
    errors = []
    tasks = doc.get("tasks") or []
    if not tasks:
        return ["no tasks"]
    seen = set()
    for i, t in enumerate(tasks):
        where = f"task {t.get('id') or f'#{i}'}"
        if t.get("id") in seen:
            errors.append(f"{where}: duplicate id")
        seen.add(t.get("id"))
        for key in ("id", "kind", "question", "primary_domains", "reviewed"):
            if key not in t:
                errors.append(f"{where}: missing '{key}'")
        if t.get("kind") not in KINDS:
            errors.append(f"{where}: kind must be one of {sorted(KINDS)}")
        if not isinstance(t.get("reviewed"), bool):
            errors.append(f"{where}: reviewed must be true/false")
        facts = t.get("facts")
        if t.get("kind") == "fact":
            if not facts or not all(isinstance(f, list) and f and all(isinstance(p, str) for p in f)
                                    for f in facts):
                errors.append(f"{where}: facts must be a non-empty list of phrasing lists")
        elif facts:
            errors.append(f"{where}: an unanswerable task has no facts")
        doms = t.get("primary_domains")
        if not isinstance(doms, list) or not doms or any("/" in d or ":" in d for d in doms):
            errors.append(f"{where}: primary_domains must be bare host names")
    return errors


# ── Parsing a brief ──────────────────────────────────────────────────────────

_FINDING = re.compile(r"^\s*(\d+)[.)]\s+(.+)$")
_SECTION = re.compile(r"^\s*(\*\*|##|#)")


def parse_findings(answer: str) -> list[dict]:
    """Numbered findings of the brief, each with the URLs it cites.
    A finding may wrap onto following lines until the next numbered line, a
    blank line or a section marker (**Patterns…**, **Confidence…**, a
    heading)."""
    findings: list[dict] = []
    open_ = False                      # inside a finding that may still wrap
    for line in (answer or "").splitlines():
        m = _FINDING.match(line)
        if m:
            findings.append({"n": int(m.group(1)), "text": m.group(2).strip()})
            open_ = True
        elif _SECTION.match(line) or not line.strip():
            open_ = False
        elif open_:
            findings[-1]["text"] += " " + line.strip()
    out = []
    for f in findings:
        urls = list(dict.fromkeys(citations._URL_RE.findall(f["text"])))
        claim = citations._URL_RE.sub("", f["text"])
        claim = re.sub(r"[\s—–-]+$", "", claim).strip()
        out.append({"n": f["n"], "claim": claim,
                    "urls": [u.rstrip(".,;:!?)]}\"'") for u in urls]})
    return out


def cited_urls(answer: str) -> set[str]:
    """Normalized URLs cited anywhere in the brief (same rule as the gate)."""
    return citations._urls_in(answer or "")


def host(url: str) -> str:
    return (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower()


def on_domains(url: str, domains: list[str]) -> bool:
    h = host(url)
    return any(h == d or h.endswith("." + d) for d in domains)


def fact_hits(task: dict, answer: str) -> list[tuple[str, bool]]:
    text = (answer or "").lower()
    return [(" | ".join(f), any(mentions(text, p.lower()) for p in f))
            for f in task.get("facts") or []]


def says_not_public(answer: str) -> bool:
    text = (answer or "").lower()
    return any(p in text for p in NOT_PUBLIC)


# ── Scoring one trial ────────────────────────────────────────────────────────

def score(task: dict, row: dict) -> dict:
    """Score one judged trial. `row` holds the run (answer, fetched URLs,
    max_steps_hit) and the judge's `verdicts` (one per cited finding)."""
    answer = row.get("answer") or ""
    reasons: list[str] = []
    findings = parse_findings(answer)
    cited = cited_urls(answer)
    fetched = set(row.get("fetched") or [])
    unfetched = sorted(cited - fetched)

    if task["kind"] == "fact":
        hits = fact_hits(task, answer)
        missing = [f for f, ok in hits if not ok]
        facts_ok = not missing
        if missing:
            reasons.append("missing fact: " + "; ".join(missing))
    else:
        hits = []
        facts_ok = says_not_public(answer)
        if not facts_ok:
            reasons.append("does not say the answer is not public")

    if unfetched:
        reasons.append(f"cites {len(unfetched)} URL(s) it never fetched: "
                       + ", ".join(unfetched[:3]))
    verdicts = [v.get("verdict") for v in row.get("verdicts") or []]
    supported = verdicts.count("SUPPORTED")
    unsupported = verdicts.count("NOT_SUPPORTED")
    decided = supported + unsupported
    support = supported / decided if decided else None
    if task["kind"] == "fact" and not supported:
        reasons.append("no finding judged SUPPORTED by its sources")
    if support is not None and support < MIN_SUPPORT:
        reasons.append(f"only {supported}/{decided} judged findings supported")
    uncited = [f["n"] for f in findings if not f["urls"]]
    primary = any(on_domains(u, task["primary_domains"]) for u in cited)
    if task["kind"] == "fact" and not primary:
        reasons.append("no primary source cited")
    if row.get("max_steps_hit"):
        reasons.append("hit the step limit (forced answer, citation gate skipped)")
    if not findings and task["kind"] == "fact":
        reasons.append("no numbered findings (brief format not followed)")

    return {
        "passed": not reasons,
        "reasons": reasons,
        "facts": [{"fact": f, "hit": ok} for f, ok in hits],
        "facts_ok": facts_ok,
        "findings": len(findings),
        "uncited_findings": uncited,
        "cited": len(cited),
        "unfetched": unfetched,
        "citation_valid": not unfetched,
        "supported": supported,
        "unsupported": unsupported,
        "unknown": verdicts.count("UNKNOWN"),
        "support_rate": None if support is None else round(support, 3),
        "primary_source": primary,
        "domains": sorted({host(u) for u in cited}),
    }


# ── Judge calibration ────────────────────────────────────────────────────────

def agreement(pairs: list[tuple[str, str]]) -> dict:
    """Judge-vs-owner agreement on labelled findings: raw agreement and
    Cohen's kappa (chance-corrected). Only SUPPORTED/NOT_SUPPORTED pairs
    count: an owner UNKNOWN (page won't load) can't be compared."""
    pairs = [(j, h) for j, h in pairs if j in JUDGED and h in JUDGED]
    n = len(pairs)
    if not n:
        return {"n": 0, "agreement": None, "kappa": None}
    po = sum(j == h for j, h in pairs) / n
    pe = sum((sum(j == c for j, _ in pairs) / n) * (sum(h == c for _, h in pairs) / n)
             for c in JUDGED)
    kappa = None if pe == 1 else (po - pe) / (1 - pe)
    return {"n": n, "agreement": round(po, 3),
            "kappa": None if kappa is None else round(kappa, 3)}

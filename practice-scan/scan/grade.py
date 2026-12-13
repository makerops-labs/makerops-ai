"""Screen and grade items with the local model; code enforces the grading rules.

The model proposes a grade; `apply_rules` decides it. A result the model quotes must
appear verbatim in the code-fetched source text and contain a number, or the finding
can't be graded above C. That's the scan's citation gate: the model never cites
anything code didn't fetch, and can't invent the evidence.
"""

from __future__ import annotations

import re

from . import AI_ROOT
from .llm import chat_json

TOPICS = ["inference-engine", "quantization", "sampling", "prompting", "agent-harness",
          "tool-calling", "memory-rag", "evaluation", "fine-tuning", "model-release",
          "multi-agent", "speech-vision", "other"]
JUDGES = ["ops-eval", "speed-bench", "quality-check", "none"]
SCREEN_BATCH = 15


# ── Stack profile (what "relevant" means) ───────────────────────────────────

def stack_profile(status: list[dict]) -> str:
    lines = ["Hardware: one RTX 4070 Ti SUPER (16 GB VRAM), WSL2 with 24 GB RAM. Models over "
             "16 GB offload MoE experts to CPU. Everything runs locally; no cloud inference.",
             "Agents: smolagents personas (tool-calling and code agents), MCP tool servers, "
             "Open WebUI chat presets, a 29-task ops eval (evals/), multi-agent teams that "
             "work in turns through a job queue.", "Components (pinned -> latest upstream):"]
    for s in status:
        lines.append(f"- {s['name']}: {s.get('pinned') or 'unpinned'} -> {s.get('latest') or '?'}")
    try:
        doc = (AI_ROOT / "docs" / "model-stack.md").read_text()
        table = [ln for ln in doc.split("## Model hierarchy", 1)[1].splitlines()
                 if ln.startswith("| ")][:14]
        lines += ["Models in use (domain | lead | reviewers):"] + [re.sub(r"\s+", " ", t)[:260] for t in table]
    except (OSError, IndexError):
        pass
    return "\n".join(lines)


# ── Screen ──────────────────────────────────────────────────────────────────

SCREEN_SYSTEM = """You screen AI news items for a local AI stack. An item is RELEVANT only if \
it could improve that stack's capability, speed, reliability or cost: a technique, setting, \
release or measured result about a component or model in use, or something that would run \
on the stated hardware. Product launches, funding, opinion, policy and cloud-only services \
are NOT relevant. A model or component the stack ALREADY RUNS is relevant only if the item reports a new setting, technique or measured result for it, not merely that it exists. When unsure, mark it relevant; a later step grades credibility.

STACK:
{profile}"""

SCREEN_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "relevant", "topic", "why"],
        "properties": {"id": {"type": "string"}, "relevant": {"type": "boolean"},
                       "topic": {"type": "string", "enum": TOPICS}, "why": {"type": "string"}}}}},
}


def screen(items: list[dict], profile: str) -> list[dict]:
    """Annotates and returns the relevant items (each gets `topic` and `why`)."""
    kept = []
    for i in range(0, len(items), SCREEN_BATCH):
        batch = items[i:i + SCREEN_BATCH]
        listing = "\n".join(f"[{it['id']}] ({it['source']}, {it['date']}) {it['title']} :: "
                            f"{it['excerpt'][:400]}" for it in batch)
        out = chat_json(SCREEN_SYSTEM.format(profile=profile),
                        f"Screen every item below; return one entry per id.\n\n{listing}",
                        SCREEN_SCHEMA, step="screen", max_tokens=3000)
        verdicts = {v["id"]: v for v in out.get("items", [])}
        for it in batch:
            v = verdicts.get(it["id"])
            if v is None or v["relevant"]:  # a missed verdict is kept, not silently dropped
                it["topic"] = (v or {}).get("topic", "other")
                it["why"] = (v or {}).get("why", "not screened")
                kept.append(it)
    return kept


# ── Grade ───────────────────────────────────────────────────────────────────

GRADE_SYSTEM = """You grade one finding for credibility and plan an experiment to test it on \
the stack below. Use ONLY the SOURCE TEXT; never add facts from memory.

Grades:
- A: primary source (the authors, maintainers or vendor docs) with reproducible numbers: \
code, config or weights are linked, or an independent party confirms the result.
- B: primary source with numbers but nothing to reproduce them, or a practitioner report \
with measured numbers (benchmarks, tok/s, pass rates) and its setup described.
- C: a claim without numbers, a single anecdote, or only a title.
- drop: marketing, no claim about capability/speed/cost, or not applicable to the stack.

evidence_quote: copy VERBATIM from the SOURCE TEXT the sentence that states the key MEASURED \
RESULT (a benchmark score, speed, accuracy, cost or rate, with its number; max 300 characters). \
A specification such as a parameter count, context length or file size is NOT a result. Empty \
string if there is no measured result; then the grade can be at most C.
Something the stack already runs (see STACK) earns A or B only for a NEW setting, technique or \
result to test, never for being available.
reproducible: URLs from the SOURCE TEXT to the code, config or weights. Empty if none.
confirms_watch: the id of an OPEN WATCH NOTE this finding independently confirms, else "".
experiment: how to test it HERE. judge = ops-eval (agent/tool behaviour), speed-bench \
(tokens/s, memory), quality-check (a targeted manual or scripted check), or none (cannot be \
tested on this stack). change = the exact setting, flag, prompt rule or version to apply.

STACK:
{profile}

OPEN WATCH NOTES:
{watch}"""

GRADE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["grade", "claim", "evidence_quote", "reproducible", "primary_source",
                 "confirms_watch", "applies_to", "experiment"],
    "properties": {
        "grade": {"type": "string", "enum": ["A", "B", "C", "drop"]},
        "claim": {"type": "string"},
        "evidence_quote": {"type": "string"},
        "reproducible": {"type": "array", "items": {"type": "string"}},
        "primary_source": {"type": "boolean"},
        "confirms_watch": {"type": "string"},
        "applies_to": {"type": "string"},
        "experiment": {"type": "object", "additionalProperties": False,
                       "required": ["hypothesis", "change", "judge", "expected_gain", "gpu_hours"],
                       "properties": {"hypothesis": {"type": "string"}, "change": {"type": "string"},
                                      "judge": {"type": "string", "enum": JUDGES},
                                      "expected_gain": {"type": "string"},
                                      "gpu_hours": {"type": "number"}}},
    },
}


def _norm(s: str) -> str:
    s = s.lower().replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace(" ", " ")
    return " ".join(s.split())


def apply_rules(f: dict, text: str, watch_ids: set[str]) -> dict:
    """Decide the final grade from the model's proposal and the fetched text."""
    notes: list[str] = []
    grade = f["grade"]
    body = _norm(text)
    quote = _norm(f.get("evidence_quote", "").strip(" .\"'"))
    grounded = len(quote) >= 20 and quote in body and bool(re.search(r"\d", quote))
    f["reproducible"] = [u for u in f.get("reproducible", []) if u and u.lower() in text.lower()]

    if grade in ("A", "B") and not grounded:
        grade = "C"
        notes.append("evidence quote missing, not verbatim, or without a number")
    if grade == "A" and not f["reproducible"]:
        grade = "B"
        notes.append("no code, config or weights link found in the source")
    if grade == "C" and grounded and f.get("confirms_watch") in watch_ids:
        grade = "B"
        notes.append(f"second source confirms {f['confirms_watch']}")
    if grade in ("A", "B") and f["experiment"]["judge"] == "none":
        grade = "C"
        notes.append("no way to test it on this stack")
    f["model_grade"], f["grade"], f["grounded"], f["rule_notes"] = f["grade"], grade, grounded, notes
    return f


def grade_item(item: dict, text: str, profile: str, watch: list[dict]) -> dict:
    watch_txt = "\n".join(f"- {w['id']}: {w['claim']}" for w in watch[-30:]) or "(none)"
    user = (f"ITEM: {item['title']}\nSOURCE: {item['source']}, {item['date']}, {item['url']}\n"
            f"SCREENED AS: {item.get('topic')} ({item.get('why')})\n\nSOURCE TEXT:\n{text}")
    f = chat_json(GRADE_SYSTEM.format(profile=profile, watch=watch_txt), user, GRADE_SCHEMA,
                  step="grade", max_tokens=2000)
    f.update({"id": item["id"], "title": item["title"], "url": item["url"], "source": item["source"],
              "date": item["date"], "topic": item.get("topic", "other")})
    return apply_rules(f, text, {w["id"] for w in watch})


# ── Component releases (summarized, not graded) ─────────────────────────────

RELEASE_SYSTEM = """You summarize new upstream releases of one component of a local AI stack \
for its owner. Use ONLY the release notes given. Report what matters for this stack: speed, \
memory, model support, agent or tool-calling behaviour, security fixes, and breaking changes. \
List only items that matter here; skip routine fixes and anything that doesn't apply to this \
hardware or stack. Empty lists are fine. Each line is one short plain sentence.
upgrade: "now" = a security fix or a fix for a problem this stack has; "soon" = a useful gain \
for this stack; "not-needed" = nothing here benefits. `why` must agree with that choice.

STACK:
{profile}"""

RELEASE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["highlights", "breaking", "upgrade", "why"],
    "properties": {"highlights": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                   "breaking": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                   "upgrade": {"type": "string", "enum": ["now", "soon", "not-needed"]},
                   "why": {"type": "string"}},
}


def summarize_releases(component: dict, releases: list[dict], profile: str) -> dict:
    notes = "\n\n".join(f"## {r['title']} ({r['date']})\n{(r.get('text') or r['excerpt'])[:4000]}"
                        for r in releases)[:24000]
    user = (f"COMPONENT: {component['name']} — running {component.get('pinned') or 'unpinned'}, "
            f"latest {component.get('latest') or '?'}\n\nRELEASE NOTES:\n{notes}")
    out = chat_json(RELEASE_SYSTEM.format(profile=profile), user, RELEASE_SCHEMA,
                    step="releases", max_tokens=1200)
    out.update({"name": component["name"], "repo": component["repo"],
                "tags": [r["title"].split(" ", 1)[-1] for r in releases]})
    return out

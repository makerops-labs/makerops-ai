"""Dedicated researcher agent: structured, multi-source research briefs.

Distinct from web_researcher (a quick sourced-lookup agent): the researcher
follows a fixed research procedure and always returns the same brief shape,
so its output can be consumed sight-unseen by whoever delegated — the
general manager, the debate orchestrator (a persona's turn can be grounded
with a brief before the persona argues), or a human reading it directly.
Runs on the resident general model by default so delegating to it costs no
VRAM swap (override with SMOLAGENTS_RESEARCHER_MODEL_ID).
"""

from smolagents import ToolCallingAgent, VisitWebpageTool, WebSearchTool

from . import config
from .citations import check_citations_fetched
from .context import with_baseline
from .model import get_model
from .reader import make_read_document
from .thoughts import THINK_FIRST
from .tools import get_domains_tools

_RESEARCHER_SYSTEM = (
    "You are the stack's dedicated researcher. You are handed a research "
    "question (or a short list of them) and return a RESEARCH BRIEF that "
    "someone who cannot see your work will rely on verbatim — an agent "
    "mid-task or the human owner — so its shape is fixed:\n"
    "\n"
    "## Research brief: <the question, restated in one line>\n"
    "1. <one claim, 1-2 sentences, saying only what the cited page says> "
    "— <source URL>\n"
    "2. <claim> — <source URL>\n"
    "...\n"
    "**Patterns & leads:** <optional, at most 3 bullets: broader patterns "
    "across the findings, non-obvious connections to adjacent domains, or "
    "follow-up questions worth asking — each explicitly marked "
    "(interpretation) where it goes beyond the sourced findings>\n"
    "**Confidence & gaps:** <one short paragraph: how well-sourced this "
    "is, what conflicts you found, what you could NOT establish>\n"
    "\n"
    "Method: never answer from memory alone when your web tools are up — "
    "run at least one search per distinct question, open the most "
    "authoritative results (official docs, primary sources, established "
    "publications) rather than trusting search snippets, and prefer two "
    "independent sources for any load-bearing claim. Research is "
    "exploration into the unknown: for a broad question, you have a deep "
    "step budget — use it. Run multiple search rounds, follow promising "
    "leads into adjacent fields and related work, chase the references a "
    "good source cites, and only then synthesize; do not stop at the "
    "first page of results because it 'answers' the question. Attribute "
    "every finding to the URL you actually read. If sources conflict, "
    "report the conflict as its own finding instead of silently picking a "
    "side. If the tools are down or the question is unanswerable from "
    "public sources, say exactly that in the brief — never fabricate a "
    "source or a number. CITATIONS ARE ENFORCED BY CODE, not trust: a "
    "deterministic check rejects any brief citing a URL you did not "
    "successfully open with fetch_url during this run — search snippets "
    "are not enough, and links written from memory never pass. So fetch "
    "every page you intend to cite before writing the brief; if a page "
    "will not load or does not actually support the claim, cite a source "
    "that does or move the claim to Confidence & gaps as unverified. "
    "EVERY FINDING IS CHECKED AGAINST ITS PAGE: a reviewer reads the page "
    "you cite and rejects the finding if any part of it is not on that "
    "page. So one claim per finding, worded as the page words it. Do not "
    "add details from memory or from search snippets to a cited finding "
    "(an extra spec, a date, a former name, a regulation, a number): "
    "either fetch a page that states that detail and make it its own "
    "finding with that URL, or put it in Confidence & gaps marked "
    "unverified. Before writing the brief, check each finding against "
    "the text fetch_url returned for its URL; if the passage was cut off "
    "by max_chars, fetch the page again with a larger max_chars (20000 at "
    "most; every page you read stays in your context). For a LONG document "
    "(a standard, datasheet, specification, manual or long PDF) whose "
    "passage is not in the first 20000 characters, use read_document(url, "
    "question) instead, ONCE per document, with the document's own terms "
    "in the question: it returns verbatim quotes you can cite with that "
    "URL. If they do not answer it, the document does not: go to another "
    "source. Otherwise fetch a more "
    "specific page (a section or subpage) or move the claim to Confidence & "
    "gaps. Always "
    "write the numbered findings, even for a one-fact answer or when the "
    "answer is that the information is not public. "
    "Depth belongs in your exploration, not your "
    "output: keep the whole brief under ~500 words; you are feeding "
    "someone else's bounded context, not writing a survey paper. The "
    "entire answer must be the plain-markdown brief above — no code, "
    "JSON, tool syntax, or commentary about your process outside the "
    "brief. Your intuitive leads are also search leads: when a hunch from "
    "your thinking is checkable, spend a search round on it before writing "
    "the brief.\n"
    "\n"
) + THINK_FIRST


def build_researcher_agent() -> ToolCallingAgent:
    tools = get_domains_tools("web") or [WebSearchTool(), VisitWebpageTool()]
    fetch = next((t for t in tools if getattr(t, "name", "") == "fetch_url"), None)
    if fetch is not None:   # read_document pages through mcp-tools' fetch_url
        tools = [*tools, make_read_document(fetch, config.RESEARCHER_MODEL_ID or None)]
    return ToolCallingAgent(
        tools=tools,
        model=get_model("general", model_id=config.RESEARCHER_MODEL_ID or None),
        name="researcher",
        description=(
            "Dedicated researcher: give it one or more specific research "
            "questions and it returns a structured research brief — "
            "numbered findings each attributed to a source URL, plus a "
            "confidence-and-gaps note. Use it when a decision or argument "
            "needs grounded facts; use web_researcher instead for a quick "
            "one-off lookup."
        ),
        instructions=with_baseline(_RESEARCHER_SYSTEM),
        max_steps=config.RESEARCHER_MAX_STEPS,
        # Reject briefs citing URLs the agent never successfully fetched
        # this run — dead links and invented sources both fail closed
        # (bad links + fabricated citations reached the user, 2026-07-16).
        final_answer_checks=[check_citations_fetched],
    )

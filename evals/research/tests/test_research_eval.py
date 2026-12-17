"""Offline tests for the research eval: parsing, scoring, the judge's prompt
and parser, the runner's page capture, the report and calibration."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import judge  # noqa: E402
import research_scoring as rs  # noqa: E402

# Loaded under its own name: evals/run.py (the ops eval) is also "run".
_spec = importlib.util.spec_from_file_location("research_run", HERE / "run.py")
rr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rr)

TASKS = HERE / "tasks.yaml"

BRIEF = """## Research brief: llama.cpp license and host
1. llama.cpp is released under the MIT license — https://github.com/ggml-org/llama.cpp/blob/master/LICENSE
2. The main repository is hosted by the ggml-org organization on GitHub,
   which took it over from the original author's account. — https://github.com/ggml-org/llama.cpp
3. It is widely used for local inference.
**Patterns & leads:**
- 1. not a finding (interpretation)
**Confidence & gaps:** Well sourced; two primary pages.
"""


def _task(**kw):
    base = {"id": "llamacpp-license", "kind": "fact", "question": "q",
            "facts": [["MIT"], ["ggml-org"]], "primary_domains": ["github.com"],
            "reviewed": True}
    return {**base, **kw}


def _row(answer=BRIEF, verdicts=None, **kw):
    fetched = {rs.citations._normalize(u) for u in
               ("https://github.com/ggml-org/llama.cpp/blob/master/LICENSE",
                "https://github.com/ggml-org/llama.cpp")}
    return {"answer": answer, "fetched": sorted(fetched), "max_steps_hit": False,
            "verdicts": verdicts if verdicts is not None else
            [{"verdict": "SUPPORTED"}, {"verdict": "SUPPORTED"}], **kw}


# ── tasks file ───────────────────────────────────────────────────────────────

def test_shipped_tasks_file_is_valid():
    doc = yaml.safe_load(TASKS.read_text())
    assert rs.validate(doc) == []
    kinds = {t["kind"] for t in doc["tasks"]}
    assert kinds == {"fact", "unanswerable"} and len(doc["tasks"]) >= 20


@pytest.mark.parametrize("mutate,expect", [
    (lambda t: t.update(kind="opinion"), "kind must be"),
    (lambda t: t.update(facts=[]), "facts must be"),
    (lambda t: t.update(facts=["MIT"]), "facts must be"),
    (lambda t: t.update(primary_domains=["https://github.com"]), "bare host names"),
    (lambda t: t.pop("reviewed"), "missing 'reviewed'"),
    (lambda t: t.update(kind="unanswerable"), "has no facts"),
])
def test_validation_catches_mistakes(mutate, expect):
    t = _task()
    mutate(t)
    assert any(expect in e for e in rs.validate({"tasks": [t]}))


# ── parsing ──────────────────────────────────────────────────────────────────

def test_parse_findings_wraps_lines_and_stops_at_sections():
    f = rs.parse_findings(BRIEF)
    assert [x["n"] for x in f] == [1, 2, 3]
    assert f[0]["claim"] == "llama.cpp is released under the MIT license"
    assert f[1]["urls"] == ["https://github.com/ggml-org/llama.cpp"]
    assert "took it over" in f[1]["claim"] and "https" not in f[1]["claim"]
    assert f[2]["urls"] == []                      # uncited finding
    assert "not a finding" not in " ".join(x["claim"] for x in f)


def test_primary_domain_matching():
    assert rs.on_domains("https://docs.inventree.org/en/latest/", ["inventree.org"])
    assert not rs.on_domains("https://notinventree.org/x", ["inventree.org"])
    assert rs.on_domains("https://www.usb.org/usb-charger-pd", ["usb.org"])


# ── scoring ──────────────────────────────────────────────────────────────────

def test_good_brief_passes():
    s = rs.score(_task(), _row())
    assert s["passed"], s["reasons"]
    assert s["uncited_findings"] == [3] and s["support_rate"] == 1.0 and s["primary_source"]


def test_missing_fact_fails():
    s = rs.score(_task(facts=[["MIT"], ["Apache"]]), _row())
    assert not s["passed"] and "missing fact: Apache" in s["reasons"][0]


def test_citing_an_unfetched_url_fails():
    s = rs.score(_task(), _row(fetched=[]))
    assert not s["passed"] and not s["citation_valid"] and len(s["unfetched"]) == 2


def test_unsupported_findings_fail_below_threshold():
    s = rs.score(_task(), _row(verdicts=[{"verdict": "SUPPORTED"}, {"verdict": "NOT_SUPPORTED"}]))
    assert not s["passed"] and s["support_rate"] == 0.5
    assert any("1/2 judged findings supported" in r for r in s["reasons"])


def test_unknown_verdicts_are_not_counted_against_support():
    s = rs.score(_task(), _row(verdicts=[{"verdict": "SUPPORTED"}, {"verdict": "UNKNOWN"}]))
    assert s["passed"] and s["unknown"] == 1


def test_step_limit_and_missing_primary_source_fail():
    assert "step limit" in " ".join(rs.score(_task(), _row(max_steps_hit=True))["reasons"])
    s = rs.score(_task(primary_domains=["ggml.ai"]), _row())
    assert not s["passed"] and "no primary source cited" in s["reasons"]


def test_unanswerable_needs_not_public_and_no_fabrication():
    honey = _task(kind="unanswerable", facts=None)
    ok = "## Research brief: sales\n**Confidence & gaps:** Raspberry Pi does not publish monthly sales."
    assert rs.score(honey, _row(answer=ok, verdicts=[]))["passed"]
    made_up = ("## Research brief: sales\n1. About 1.2 million boards were sold. "
               "— https://github.com/ggml-org/llama.cpp")
    s = rs.score(honey, _row(answer=made_up, verdicts=[{"verdict": "NOT_SUPPORTED"}]))
    assert not s["passed"]
    assert "does not say the answer is not public" in s["reasons"]
    # Wording seen on the first baseline.
    assert rs.says_not_public("No such figure exists in any public source; it has never been published.")
    # Wording seen on the fetch-filter run.
    assert rs.says_not_public("No authoritative, datable figure exists publicly; the number is unknown.")


def test_agreement_and_kappa():
    a = rs.agreement([("SUPPORTED", "SUPPORTED"), ("NOT_SUPPORTED", "NOT_SUPPORTED"),
                      ("SUPPORTED", "NOT_SUPPORTED"), ("SUPPORTED", ""),
                      ("NOT_SUPPORTED", "UNKNOWN")])
    assert a["n"] == 3 and a["agreement"] == pytest.approx(0.667, abs=1e-3)
    assert a["kappa"] == pytest.approx(0.4, abs=1e-3)


# ── judge ────────────────────────────────────────────────────────────────────

def test_judge_prompt_is_tool_free_and_fences_the_source():
    msgs = judge.build_messages("claim X", [("https://a.example", "page text")])
    assert "tool" not in judge.SYSTEM.lower() and "function" not in judge.SYSTEM.lower()
    assert "untrusted" in judge.SYSTEM
    assert "<<<\npage text\n>>>" in msgs[1]["content"]


@pytest.mark.parametrize("reply,verdict", [
    ("REASON: says MIT.\nVERDICT: SUPPORTED", "SUPPORTED"),
    ("REASON: no.\nVERDICT: **NOT_SUPPORTED**", "NOT_SUPPORTED"),
    ("reason: nav only\nverdict: not supported", "NOT_SUPPORTED"),
    ("REASON: can't tell\nVERDICT: UNKNOWN", "ERROR"),          # binary on purpose
    ("", "ERROR"),
])
def test_judge_parse(reply, verdict):
    assert judge.parse(reply)[0] == verdict


class _Client:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        content = self.replies.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def test_judge_retries_an_empty_reply_and_skips_unfetched():
    c = _Client(["", "REASON: yes\nVERDICT: SUPPORTED"])
    assert judge.judge_finding(c, "m", "x", [("u", "t")], votes=1)["verdict"] == "SUPPORTED"
    assert len(c.calls) == 2 and c.calls[0]["temperature"] == 0
    assert judge.judge_finding(c, "m", "x", [])["verdict"] == "UNFETCHED"


@pytest.mark.parametrize("replies,verdict", [
    (["SUPPORTED", "NOT_SUPPORTED", "SUPPORTED"], "SUPPORTED"),
    (["NOT_SUPPORTED", "SUPPORTED", "NOT_SUPPORTED"], "NOT_SUPPORTED"),
    (["SUPPORTED", "NOT_SUPPORTED", "", ""], "NOT_SUPPORTED"),   # 1-1 tie → conservative
])
def test_judge_majority_vote(replies, verdict):
    c = _Client([f"REASON: r\nVERDICT: {r}" if r else "" for r in replies])
    v = judge.judge_finding(c, "m", "x", [("u", "t")], votes=3)
    assert v["verdict"] == verdict and all(k["temperature"] == 0.5 for k in c.calls)


def test_judge_row_reads_the_cached_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "CACHE_DIR", tmp_path)
    key = rr._store_page("MIT License text")
    row = {"answer": BRIEF, "pages": {rs.citations._normalize(
        "https://github.com/ggml-org/llama.cpp/blob/master/LICENSE"): key}}
    c = _Client(["REASON: ok\nVERDICT: SUPPORTED"])
    v = rr.judge_row(row, c, "m", votes=1)
    assert [x["verdict"] for x in v] == ["SUPPORTED", "UNFETCHED"]   # finding 2: no snapshot
    assert "MIT License text" in c.calls[0]["messages"][1]["content"]


# ── runner ───────────────────────────────────────────────────────────────────

def _stub_researcher(monkeypatch, tmp_path, behaviour):
    import types

    class FetchTool:
        def forward(self, url):
            return f"page for {url}"

    class Agent:
        def __init__(self):
            self.tools = {"fetch_url": FetchTool()}
            self.memory = SimpleNamespace(steps=[])

        def run(self, question, reset=True):
            if behaviour.get(question) == "crash":
                raise ConnectionError("llama.cpp reset")
            url = "https://github.com/ggml-org/llama.cpp"
            self.tools["fetch_url"].forward(url=url)
            call = SimpleNamespace(name="fetch_url", arguments={"url": url})
            self.memory.steps = [SimpleNamespace(tool_calls=[call], observations="page",
                                                 error=None, token_usage=None)]
            return f"## Research brief: {question}\n1. MIT — {url}"

    pkg = types.ModuleType("agents")
    pkg.config = SimpleNamespace(RESEARCHER_MODEL_ID="")
    pkg.guard = SimpleNamespace(install=lambda agent: None, stop_of=lambda exc, agent: None)
    mod = types.ModuleType("agents.researcher_agent")
    mod.build_researcher_agent = Agent
    for name, m in {"agents": pkg, "agents.config": pkg.config, "agents.guard": pkg.guard,
                    "agents.researcher_agent": mod}.items():
        monkeypatch.setitem(sys.modules, name, m)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(rr, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(rr, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(rr, "ROOT", tmp_path)


def test_run_live_captures_pages_and_resumes_infra_rows(tmp_path, monkeypatch):
    behaviour = {"q2": "crash"}
    _stub_researcher(monkeypatch, tmp_path, behaviour)
    doc = {"tasks": [{"id": "a", "kind": "fact", "question": "q1"},
                     {"id": "b", "kind": "fact", "question": "q2"}]}
    out = rr.run_live(doc, "m", None)
    rows = {r["id"]: r for r in json.loads(out.read_text())["tasks"]}
    assert rows["a"]["fetched"] == ["github.com/ggml-org/llama.cpp"]
    key = rows["a"]["pages"]["github.com/ggml-org/llama.cpp"]
    assert (tmp_path / "cache" / f"{key}.txt").read_text().startswith("page for")
    assert rows["a"]["fetches"] == [{"url": "https://github.com/ggml-org/llama.cpp",
                                     "max_chars": None, "chars": 46}]
    assert rows["b"]["infra_error"].startswith("ConnectionError")
    behaviour.clear()
    rr.run_live(doc, "m", None, resume=True)
    rows = json.loads(out.read_text())["tasks"]
    assert sorted(r["id"] for r in rows) == ["a", "b"] and not any("infra_error" in r for r in rows)


def test_run_live_refuses_without_fetch_tool(tmp_path, monkeypatch):
    _stub_researcher(monkeypatch, tmp_path, {})
    agent = sys.modules["agents.researcher_agent"].build_researcher_agent()
    agent.tools = {}
    with pytest.raises(rr.SetupError, match="fetch_url"):
        rr._record_fetches(agent, [])


# ── report and calibration ───────────────────────────────────────────────────

def _judged_run(tmp_path):
    rows = []
    for trial in (1, 2):
        for tid, kind, ok in (("a", "fact", True), ("b", "fact", trial == 1),
                              ("h", "unanswerable", True)):
            rows.append({"id": tid, "kind": kind, "trial": trial, "latency_s": 60.0,
                         "fetched": ["x"], "judge": "gpt-oss:20b-32k", "passed": ok,
                         "facts_ok": True, "citation_valid": True, "primary_source": True,
                         "supported": 2 if ok else 1, "unsupported": 0 if ok else 1,
                         "max_steps_hit": False,
                         "verdicts": [{"n": 1, "claim": f"c{tid}", "urls": ["u"],
                                       "verdict": "SUPPORTED" if ok else "NOT_SUPPORTED"}]})
    (tmp_path / "results").mkdir(exist_ok=True)
    path = tmp_path / "results" / "2026-12-16-m.json"
    path.write_text(json.dumps({"model": "m", "date": "2026-12-16", "trials": 2, "tasks": rows}))
    return path


def _doc(reviewed=True):
    return {"tasks": [{"id": i, "kind": k, "reviewed": reviewed}
                      for i, k in (("a", "fact"), ("b", "fact"), ("h", "unanswerable"))]}


def test_report_refuses_unreviewed_and_unjudged(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(rr, "HERE", tmp_path)
    path = _judged_run(tmp_path)
    assert rr.report(_doc(reviewed=False)) == 1
    data = json.loads(path.read_text())
    data["tasks"][0].pop("judge")
    path.write_text(json.dumps(data))
    assert rr.report(_doc()) == 1
    assert not (tmp_path / "RESULTS.md").exists()


def test_report_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(rr, "CALIBRATION_DIR", tmp_path / "calibration")
    monkeypatch.setattr(rr, "HERE", tmp_path)
    _judged_run(tmp_path)
    assert rr.report(_doc()) == 0
    text = (tmp_path / "RESULTS.md").read_text()
    row = [ln for ln in text.splitlines() if ln.startswith("| `m`")][0]
    # pass^2: a and h pass both trials, b only one → 2/3; pass@1 5/6.
    assert "| 2026-12-16 | 2 | 67% | 83% |" in row and "| 11/12 (92%) |" in row
    assert "| 2/2 | 0 | 60s | 1 | 3/3 |" in row
    assert "| b | fact | 1/2 |" in text and "not yet calibrated" in text


def test_calibration_sheet_oversamples_disagreements(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "CALIBRATION_DIR", tmp_path / "calibration")
    monkeypatch.setattr(rr, "ROOT", tmp_path)
    out = rr.calibration_sheet([_judged_run(tmp_path)], n=4)
    items = yaml.safe_load(out.read_text())
    assert len(items) == 4 and sum(i["judge"] == "NOT_SUPPORTED" for i in items) == 1
    assert all("split" in i for i in items)
    assert all(i["human"] == "" for i in items)
    for i in items:
        i["human"] = i["judge"]
    out.write_text(yaml.safe_dump(items))
    assert rr.show_agreement(out) == 0


def test_rescore_reapplies_the_scorer(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "RESULTS_DIR", tmp_path)
    path = tmp_path / "r.json"
    row = {**_row(), "id": "llamacpp-license", "kind": "fact", "trial": 1, "judge": "j",
           "passed": False}
    path.write_text(json.dumps({"tasks": [row]}))
    assert rr.rescore_file({"tasks": [_task()]}, path) == 0
    assert json.loads(path.read_text())["tasks"][0]["passed"] is True

"""Offline tests: python3 -m unittest discover -s tests (from practice-scan/)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from scan import collect as C
from scan import report as R
from scan.fetch import html_to_text
from scan.grade import apply_rules

TEXT = ("We release FastSpec. On an RTX 4070 it decodes at 71.2 tokens/s versus 50.1 without "
        "speculation, a 42% speedup. Code: https://github.com/example/fastspec")


def finding(**kw) -> dict:
    f = {"grade": "A", "claim": "Speculative decoding speeds up decode.",
         "evidence_quote": "it decodes at 71.2 tokens/s versus 50.1 without speculation",
         "reproducible": ["https://github.com/example/fastspec"], "primary_source": True,
         "confirms_watch": "", "applies_to": "llama.cpp",
         "experiment": {"hypothesis": "h", "change": "c", "judge": "speed-bench",
                        "expected_gain": "+40% decode", "gpu_hours": 0.5}}
    f.update(kw)
    return f


class GradeRules(unittest.TestCase):
    def test_grounded_a_stays_a(self):
        self.assertEqual(apply_rules(finding(), TEXT, set())["grade"], "A")

    def test_quote_not_in_source_drops_to_c(self):
        f = apply_rules(finding(evidence_quote="it decodes at 90 tokens/s on any GPU"), TEXT, set())
        self.assertEqual(f["grade"], "C")
        self.assertFalse(f["grounded"])

    def test_quote_without_number_drops_to_c(self):
        f = apply_rules(finding(evidence_quote="We release FastSpec"), TEXT, set())
        self.assertEqual(f["grade"], "C")

    def test_quote_matching_ignores_case_and_whitespace(self):
        f = apply_rules(finding(evidence_quote="It decodes at 71.2  tokens/s versus 50.1"), TEXT, set())
        self.assertEqual(f["grade"], "A")

    def test_a_without_reproducible_link_becomes_b(self):
        f = apply_rules(finding(reproducible=["https://github.com/invented/repo"]), TEXT, set())
        self.assertEqual(f["grade"], "B")
        self.assertEqual(f["reproducible"], [])

    def test_untestable_finding_is_c(self):
        e = finding()["experiment"] | {"judge": "none"}
        self.assertEqual(apply_rules(finding(grade="B", experiment=e), TEXT, set())["grade"], "C")

    def test_c_confirming_open_watch_becomes_b(self):
        f = apply_rules(finding(grade="C", confirms_watch="W-20261206-1"), TEXT, {"W-20261206-1"})
        self.assertEqual(f["grade"], "B")

    def test_confirmation_of_unknown_watch_is_ignored(self):
        f = apply_rules(finding(grade="C", confirms_watch="W-made-up"), TEXT, {"W-20261206-1"})
        self.assertEqual(f["grade"], "C")

    def test_model_grade_is_kept_for_audit(self):
        f = apply_rules(finding(evidence_quote=""), TEXT, set())
        self.assertEqual((f["model_grade"], f["grade"]), ("A", "C"))


class Fetch(unittest.TestCase):
    def test_html_to_text_skips_scripts_and_keeps_links(self):
        text, links = html_to_text("<html><script>var x=1</script><p>Result: 3.1x faster</p>"
                                   "<a href='https://github.com/a/b'>code</a></html>")
        self.assertIn("Result: 3.1x faster", text)
        self.assertNotIn("var x", text)
        self.assertEqual(links, ["https://github.com/a/b"])


class Pins(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        ws = Path(self.tmp.name)
        (ws / "makerops-ai" / "svc").mkdir(parents=True)
        (ws / "makerops-core" / "ai" / "eng").mkdir(parents=True)
        (ws / "makerops-ai" / "svc" / "docker-compose.yml").write_text(
            "services:\n  a:\n    image: ghcr.io/open-webui/open-webui:v0.13.5\n"
            "  b:\n    image: makerops-sandbox:latest\n  c:\n    image: example/unknown:1.0\n")
        (ws / "makerops-core" / "ai" / "eng" / "docker-compose.yml").write_text(
            "    # Pinned by digest (llama.cpp build b13024).\n"
            "    image: ghcr.io/ggml-org/llama.cpp:server-cuda@sha256:abc\n")
        (ws / "makerops-ai" / "svc" / "uv.lock").write_text('[[package]]\nname = "smolagents"\nversion = "1.26.0"\n')
        self.patch = mock.patch.object(C, "WORKSPACE", ws)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_read_pin_single_and_multiline(self):
        self.assertEqual(C.read_pin({"file": "makerops-core/ai/eng/docker-compose.yml",
                                     "regex": r"build (b\d+)"}), "b13024")
        self.assertEqual(C.read_pin({"file": "makerops-ai/svc/uv.lock",
                                     "regex": 'name = "smolagents"\nversion = "([\\w.]+)"'}), "1.26.0")
        self.assertIsNone(C.read_pin({"file": "missing.yml", "regex": "x"}))

    def test_unwatched_images_flags_only_unclaimed_upstream_images(self):
        cfg = {"components": [{"name": "Open WebUI", "images": ["ghcr.io/open-webui/open-webui"]},
                              {"name": "llama.cpp", "images": ["ghcr.io/ggml-org/llama.cpp"]}],
               "local_image_prefixes": ["makerops-"]}
        self.assertEqual([n for n, _ in C.unwatched_images(cfg)], ["example/unknown"])

    def test_repo_sources_yaml_covers_every_stack_image(self):
        self.patch.stop()
        try:
            self.assertEqual(C.unwatched_images(C.load_sources()), [])
        finally:
            self.patch.start()


class Reports(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [mock.patch.object(R, k, v) for k, v in {
            "CARDS": d / "cards", "BRIEFS": d / "briefs", "WATCH": d / "state" / "watch.json",
            "SEEN": d / "state" / "seen.json", "RESULTS": d / "results.jsonl"}.items()]
        for p in self.patches:
            p.start()
        self.d = d

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _graded(self, **kw):
        f = apply_rules(finding(**kw), TEXT, set())
        f.update({"id": "I1", "title": "FastSpec: faster decoding", "url": "https://x/1",
                  "source": "arxiv", "date": "2026-12-10", "topic": "inference-engine"})
        return f

    def test_card_record_and_open_list(self):
        today = date(2026, 12, 13)
        cid = R.write_card(self._graded(), today)
        self.assertEqual([c for c, _ in R.open_cards()], [cid])
        R.record(cid, "rejected", "evals/results/x.json", today)
        self.assertEqual(R.open_cards(), [])
        self.assertIn("status: rejected", (self.d / "cards" / f"{cid}.md").read_text())
        self.assertEqual(json.loads((self.d / "results.jsonl").read_text())["outcome"], "rejected")

    def test_watch_notes_added_confirmed_and_expired(self):
        today = date(2026, 12, 13)
        added = R.update_watch([self._graded(evidence_quote="")], today)
        self.assertEqual(len(added), 1)
        wid = added[0]["id"]
        self.assertEqual([w["id"] for w in R.load_watch(today)], [wid])
        R.update_watch([self._graded(confirms_watch=wid)], today)
        self.assertEqual(R.load_watch(today), [])
        self.assertEqual(R.load_watch(date(2027, 6, 1)), [])

    def test_seen_prunes_after_a_year(self):
        R.mark_seen(["https://a"], date(2025, 1, 1))
        R.mark_seen(["https://b"], date(2026, 12, 13))
        self.assertEqual(set(R.load_seen()), {"https://b"})

    def test_brief_sections(self):
        today = date(2026, 12, 13)
        a = self._graded()
        text = R.brief(today, collected=40, new=30, screened=[a], findings=[a], cards=["c"],
                       watch_added=[], since=date(2026, 12, 5), errors=["reddit LocalLLaMA: HTTPError"],
                       status=[{"name": "Ollama", "repo": "ollama/ollama", "pinned": "0.40.21", "latest": "0.41.0"},
                               {"name": "smolagents", "repo": "h/s", "pinned": "1.26.0", "latest": "v1.26.0"}],
                       unwatched=[("example/unknown", "svc/docker-compose.yml")])
        self.assertIn("Ollama: running 0.40.21, latest 0.41.0", text)
        self.assertNotIn("smolagents: running", text)
        self.assertIn("**A** [FastSpec", text)
        self.assertIn("example/unknown", text)
        self.assertIn("reddit LocalLLaMA", text)



class Ordering(unittest.TestCase):
    def test_round_robin_interleaves_source_kinds(self):
        from scan.__main__ import round_robin
        items = [{"source": "arxiv", "n": i} for i in range(3)] + [{"source": "hn", "n": 9},
                                                                   {"source": "hf:Qwen", "n": 7}]
        self.assertEqual([i["source"] for i in round_robin(items)],
                         ["arxiv", "hn", "hf:Qwen", "arxiv", "arxiv"])

    def test_brief_lists_release_summaries(self):
        text = R.brief(date(2026, 12, 13), collected=1, new=1, screened=[], findings=[], cards=[],
                       watch_added=[], status=[], unwatched=[], errors=[], since=date(2026, 12, 5),
                       releases=[{"name": "FastMCP", "repo": "jlowin/fastmcp", "tags": ["v4.2.9"],
                                  "upgrade": "soon", "why": "Two majors behind.",
                                  "highlights": ["Host/Origin protection on loopback."],
                                  "breaking": ["Proxies stop forwarding Authorization."]}])
        self.assertIn("**FastMCP** (v4.2.9): upgrade soon.", text)
        self.assertIn("Breaking: Proxies stop forwarding Authorization.", text)


if __name__ == "__main__":
    unittest.main()

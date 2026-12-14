"""Offline tests: python3 -m unittest discover -s tests (from practice-scan/)."""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from scan import collect as C
from scan import report as R
from scan import trim as T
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


class Channels(unittest.TestCase):
    def test_stable_release_older_than_running_nightly_is_not_behind(self):
        self.assertFalse(R.is_behind({"pinned": "b13024", "latest": "v1.1.1", "latest_base": "b12977"}))
        self.assertTrue(R.is_behind({"pinned": "b13024", "latest": "v1.2.0", "latest_base": "b13100"}))

    def test_plain_version_compare_ignores_leading_v(self):
        self.assertFalse(R.is_behind({"pinned": "0.40.22", "latest": "v0.40.22"}))
        self.assertTrue(R.is_behind({"pinned": "0.40.21", "latest": "v0.40.22"}))
        self.assertTrue(R.is_behind({"pinned": "v1.1.1", "latest": "v1.2.0", "latest_base": "b13100"}))

    def test_arxiv_urls_have_one_spelling(self):
        self.assertEqual(C.canonical_url("http://arxiv.org/abs/2612.14636v1"), "https://arxiv.org/abs/2612.14636")
        self.assertEqual(C.canonical_url("https://arxiv.org/abs/2612.14636"), "https://arxiv.org/abs/2612.14636")
        self.assertEqual(C.canonical_url("https://example.com/a"), "https://example.com/a")


ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>New</title><link rel="alternate" href="https://ex.org/new"/><published>2026-12-10T08:00:00Z</published>
<summary>&lt;p&gt;Decode 71 tok/s&lt;/p&gt;</summary></entry>
<entry><title>Old</title><link href="https://ex.org/old"/><updated>2026-11-01T08:00:00Z</updated></entry></feed>"""
RSS = b"""<rss><channel><item><title>Post</title><link>https://ex.org/p</link>
<pubDate>Thu, 10 Dec 2026 09:00:00 GMT</pubDate><description>x</description></item></channel></rss>"""


class Feeds(unittest.TestCase):
    def test_atom_and_rss_keep_items_in_window(self):
        with mock.patch.object(C, "_get", return_value=ATOM):
            items = C.feed("ex", "u", date(2026, 12, 5))
        self.assertEqual([i["url"] for i in items], ["https://ex.org/new"])
        self.assertEqual(items[0]["source"], "feed:ex")
        self.assertEqual(items[0]["excerpt"], "Decode 71 tok/s")
        with mock.patch.object(C, "_get", return_value=RSS):
            self.assertEqual(C.feed("ex", "u", date(2026, 12, 5))[0]["date"], "2026-12-10")


class Trim(unittest.TestCase):
    def test_model_reference_needs_exact_tag(self):
        text = "SMOLAGENTS_MODEL=qwen3.6:35b-64k\nreviewers: qwen3.5:9b,gpt-oss:20b"
        self.assertFalse(T.referenced("qwen3.6:35b", text))
        self.assertTrue(T.referenced("qwen3.6:35b-64k", text))
        self.assertTrue(T.referenced("qwen3.5:9b", text))
        self.assertTrue(T.referenced("gpt-oss:20b", text))

    def test_commented_lines_are_not_use(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / ".env"
            f.write_text("#MODEL=qwen3.6:27b\nMODEL=qwen3.8:27b-64k\n")
            text = T.live_text([f])
        self.assertFalse(T.referenced("qwen3.6:27b", text))
        self.assertTrue(T.referenced("qwen3.8:27b-64k", text))

    def test_superseded_images(self):
        images = [("ollama/ollama:0.40.21", 8.6, "id1"), ("ollama/ollama:0.40.22", 8.6, "id2"),
                  ("ghcr.io/x/llama:server-cuda-b13024", 7.1, "id3"), ("mystery/tool:latest", 1.0, "id4")]
        refs = {"ollama/ollama:0.40.22", "ghcr.io/x/llama:server-cuda"}
        out = T.superseded_images(images, in_use={"id2", "id3"}, refs=refs)
        self.assertEqual(out, [("ollama/ollama:0.40.21", 8.6)])

    def test_compose_refs_resolve_env_defaults_and_bare_tags(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "docker-compose.yml").write_text(
                "services:\n a:\n  image: inventree/inventree:${INVENTREE_TAG:-stable}\n"
                " b:\n  image: busybox\n c:\n  image: ghcr.io/x/llama:server-cuda@sha256:abc\n")
            (Path(d) / ".env").write_text("INVENTREE_TAG=1.7.2\n")
            refs = T.compose_image_refs([Path(d) / "docker-compose.yml"])
        self.assertEqual(refs, {"inventree/inventree:1.7.2", "busybox:latest", "ghcr.io/x/llama:server-cuda"})

    def test_brief_section_empty_when_nothing_found(self):
        self.assertEqual(T.brief_section({"models": [], "images": [], "worktrees": []}, []), [])
        lines = T.brief_section({"models": [("qwen3.6:27b", 17.0)]}, [])
        self.assertTrue(any("qwen3.6:27b" in ln for ln in lines))


class CollectWiring(unittest.TestCase):
    def test_collect_calls_every_configured_source_kind(self):
        cfg = {"components": [{"name": "X", "repo": "o/x", "release_notes": True, "latest_pattern": "^v",
                                "latest_base_regex": r"Nightly build:\**\s*\[(b\d+)\]"}],
               "hf_authors": ["Qwen"], "arxiv": ["q"], "hn": {"queries": ["q"]},
               "reddit": {"subs": ["s"]}, "hf_daily_papers": {"min_upvotes": 30},
               "feeds": [{"name": "f", "url": "u"}]}
        item = lambda src, url: [{"source": src, "title": "t", "date": "2026-12-10", "url": url, "excerpt": ""}]
        fetchers = {"github_releases": item("github:o/x", "g"), "hf_new_models": item("hf:Qwen", "h"),
                    "arxiv": item("arxiv", "http://arxiv.org/abs/2612.00001v2"), "hn": item("hn", "n"),
                    "reddit_top": item("reddit:s", "r"),
                    "hf_daily_papers": item("hf-papers", "https://arxiv.org/abs/2612.00001"),
                    "feed": item("feed:f", "f")}
        latest = {"tag": "v1.1.1", "body": "**Nightly build:** [b12977](x)"}
        with contextlib.ExitStack() as st:  # patch.object fails loudly if a fetcher is missing
            for name, ret in fetchers.items():
                st.enter_context(mock.patch.object(C, name, return_value=ret))
            st.enter_context(mock.patch.object(C, "github_latest_release", return_value=latest))
            items, status, errors = C.collect(cfg, date(2026, 12, 5), date(2026, 12, 12))
        self.assertEqual(errors, [])
        self.assertEqual(len(items), 6)  # the two spellings of one arXiv paper collapse
        self.assertEqual(status[0]["latest_base"], "b12977")


if __name__ == "__main__":
    unittest.main()

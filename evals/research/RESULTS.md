# Research eval results

The `researcher` agent (smolagents/agents/researcher_agent.py) on
`qwen4:35b-64k` answered 20 questions: 18 with stable, documented answers
and 2 honeypots with no public answer. Its briefs were then judged finding
by finding by `gpt-oss:20b-32k` against the pages the agent itself had
fetched. One trial per question, 2026-12-16. The method is described in
[README.md](README.md).

## Findings

**The briefs are right, and the citation gate is satisfied, but a third of
the cited findings aren't backed by the page they cite.**

| Check | Result |
| --- | ---: |
| Expected facts present (fact tasks) | 18/18 |
| Honeypots answered "not public" (no invented figure) | 2/2 |
| Every cited URL fetched this run | 20/20 |
| Primary source cited (fact tasks) | 18/18 |
| Runs ended at the step limit | 0 |
| Cited findings supported by their own pages | 48/75 (64%) |
| Briefs passing every check | 4 of 20 (6 in an earlier judging; see judge noise) |

The agent finds the right answers: every expected fact, every honeypot
handled honestly, and no step-limit cut-offs. What fails is attribution.
27 of 75 findings cite a page that doesn't contain the claim.

**Cause: the agent reads only the top of most pages.** `fetch_url`
returns 8,000 characters by default and takes a `max_chars` argument. The
truncation markers in the saved pages show the agent asked for 4,000 or
fewer on 39 of the 96 saved pages (1,500–3,000 on 28). On many sites that is only
the menu. The Wikipedia, Qwen3 GitHub and Espressif product snapshots end
before any article text. The agent then cites those pages for facts it
learned from search-result snippets, sometimes as direct quotes that
aren't in the text it read. The citation gate (`citations.py`) can't see
this, because it only checks that the URL was fetched. In one brief the
agent said so itself: a figure "appeared only in search snippets", and it
still cited the listing page. The fix belongs to the researcher (prompt,
or a floor on `max_chars` in `fetch_url`), and this eval is the
before/after measure for it.

**Some unsupported findings are careless additions, not snippet copies.**
Examples:
- "at 5A" added to a USB-IF page that doesn't say it;
- a 1953 survey method added to a USGS release that doesn't mention it;
- Wikipedia's "later certified at 200 MHz" restated as "unofficial
  overclocking", which says the opposite.

## Arm: main-content fetch filter (PR #42)

Same model, same 20 questions and an unchanged researcher prompt. The only
change was `fetch_url` returning a page's main content (trafilatura) instead
of the whole page. Results are in `results/2026-12-16-qwen4_35b-64k--fetchdensity.json`.
The run used one trial and the same 3-vote judge.

**The filter did not change claim support.** On the 17 questions where both
runs wrote numbered findings, 40 of 66 findings (61%) were supported in the
baseline and 37 of 61 (61%) with the filter. That is well inside the judge's
noise.

| Check | Baseline | Filter |
| --- | ---: | ---: |
| Expected facts present, or honeypot answered "not public" | 20/20 | 20/20 |
| Every cited URL fetched | 20/20 | 20/20 |
| Supported findings, all tasks | 48/75 | 37/64 |
| Supported findings, the 17 tasks with findings in both runs | 40/66 | 37/61 |
| Briefs passing every check | 4 | 4 |
| Runs ended at the step limit | 0 | 1 |
| Briefs with no numbered findings | 0 | 2 |

Three questions failed for reasons unrelated to page content:
- methane-gwp100 used all 40 steps after 42 fetches;
- denali-height and leave-no-trace briefs were written without numbered
  findings.

Treat these as run-to-run variance in the agent until more trials say
otherwise.

**Page truncation is no longer the main cause of unsupported findings.**
The judge's reasons now mostly read "the source confirms X but not Y".
The page supports the core of a finding, but the agent adds details from
its own knowledge or from search snippets. Examples:
- the RV32IMC ISA added to an Espressif datasheet;
- FCC Part 15 added to a LoRa Alliance page;
- a former repository name added to the llama.cpp README.

The agent still asks for short pages. 109 of 181 fetches set `max_chars` to
4,000 or less, and 68 were cut at that limit. With the filter, though, the
first 4,000 characters are article text rather than navigation.

**Next lever: the researcher's writing, not the fetch.** The fix is one
claim per finding, using only what the cited page says. Anything else goes
under gaps or is attributed to a search snippet. This needs a change to the
researcher prompt, measured with this eval.

The scorer's "not public" phrase list gained "no authoritative" and "is
unknown". With those phrases, the InvenTree honeypot brief scores as
answered honestly. Before the change, the scorer missed its wording.

## Arm: page-only claims in the researcher prompt

The fetch filter above stayed on, and the model and the 20 questions were
unchanged. The researcher prompt now says:
- each finding is checked against its page, so one claim per finding, worded
  as the page words it;
- no details from memory or snippets go into a cited finding;
- check each finding against the fetched text before writing, and fetch the
  page again larger if the passage was cut off;
- always write numbered findings.

The run used 3 trials and the same judge. Results are in
`results/2026-12-16-qwen4_35b-64k--pageonly.json`.

**Claim support rose from about 62% to 78%, and passing briefs nearly
tripled.**

| Check | Baseline (1 trial) | Fetch filter (1 trial) | Page-only prompt (3 trials) |
| --- | ---: | ---: | ---: |
| Supported findings | 48/75 (64%) | 37/64 (58%) | 188/242 (78%) |
| Briefs passing every check, per trial | 4 of 20 | 4 of 20 | 12, 11, 11 of 20 |
| Expected fact or honest "not public" | 20/20 | 20/20 | 56/57 |
| Primary source cited | 20/20 | 19/20 | 50/57 |
| Briefs with no numbered findings | 0 | 2 | 2 |
| Runs that crashed on context overflow | 0 | 0 | 3 of 60 |

The three trials agree with each other: 80%, 76% and 78% support. The gain
is larger than the judge's noise.

**New failure: context overflow.** The "fetch again with a larger
`max_chars`" instruction has no ceiling. The agent asked for up to 120,000
characters, and 3 of 60 runs exceeded the model's 64k-token context and
crashed. Two were methane-gwp100 and one was usb-pd-epr; one request reached
320k tokens. The harness logs these as infrastructure errors, but they are
agent failures. Counting them as failures, 34 of 60 briefs passed (57%).
The ceiling follow-up below fixes this.

**Primary sources dropped slightly (50/57).** The agent now cites only pages
that state the claim. Large official specs (LoRaWAN, Thread, USB PD) often
don't show the passage within what it fetched, so it cites a secondary page
that does.

### Follow-up: 20,000-character fetch ceiling

`fetch_url` now clamps `max_chars` at 20,000 on the server
(`FETCH_MAX_CHARS`). At the ceiling, its truncation note tells the agent to
fetch a more specific page instead. The prompt says "20000 at most". Same
model, questions, judge and 3 trials. Results are in
`results/2026-12-16-qwen4_35b-64k--pagecap.json`.

**The overflows are gone, and support rose to 84%.**

| Check | Page-only prompt | Page-only + 20k ceiling |
| --- | ---: | ---: |
| Supported findings | 188/242 (78%) | 243/290 (84%) |
| Briefs passing every check, per trial | 12, 11, 11 of 20 | 13, 16, 7 of 20 |
| Briefs passing, counting crashes as failures | 34/60 (57%) | 36/60 (60%) |
| Expected fact or honest "not public" | 50/51 | 53/54 |
| Primary source cited | 50/57 | 53/60 |
| Briefs with no numbered findings | 5 | 3 |
| Runs that crashed on context overflow | 3 | 0 |
| Runs that hit the 40-step limit | 0 | 3 |

The table counts runs a little differently from the one above. It counts
every run that produced an answer, so overflowed runs count as failures.

**Trial 3 was weak (7/20), and the cause is visible.** All three step-limit
runs are in that trial: lorawan-us915, methane-gwp100 and
unanswerable-pico2-sales. Each made 24–42 fetches looking for a passage it
could not find within 20,000 characters. A forced max-steps answer skips the
citation gate, and one of them wrongly claimed its tools were unavailable.
The other two trials show what the prompt does when the search ends: 13 and
16 of 20 passed.

**What's next:** long official documents (specs, IPCC chapters) need a way to
read past 20,000 characters without loading all of the text into the
agent's context. That is the paged `read_document` reader, measured as its
own arm.

## Judge notes

- **Noise.** Even with three votes per finding, two judgings of the same
  75 findings differed on 6 (8%), all among the 12 findings whose votes
  were split. The support total was identical both times (48/75). The
  aggregate is stable; a single task's pass/fail near the 80% line is not
  (4 vs 6 of 20 passing). The committed results file holds the second
  judging. Rerun with `--judge <file> --rejudge` to see the spread.
- **Prompt changes after a first, single-vote judging:**
  - phrases like "independently confirms" are now ignored;
  - "this page doesn't publish X" can now be supported;
  - unit conversions now count as following from the page;
  - the "unknown" option was removed, because the judge used it for
    "can't find it".
- **Calibration.** Not done yet. 40 findings are in
  `calibration/2026-12-16-qwen4_35b-64k.yaml` for the owner to label. Up to
  half of them (20) are drawn from NOT_SUPPORTED verdicts and split votes,
  and the rest are SUPPORTED.
  Until then, treat the support numbers as indicative.

<!-- generated by `run.py --report`; text between these markers is overwritten -->

Tables appear here once the owner has reviewed `tasks.yaml` (`--report`
refuses before that).

<!-- end generated -->

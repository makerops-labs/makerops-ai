# Model stack reference

Snapshot of the installed Ollama models, what each is for, and when *not*
to reach for it. Assignments follow the lead-per-domain / reviewer-diversity
convention (see [Model hierarchy](#model-hierarchy) below): the
best benchmark performer that runs acceptably on this hardware leads a
domain; same-expertise models plus one cross-lineage model (`gpt-oss:20b`,
OpenAI) review to catch the lead's blind spots. Leads switch on published
benchmark evidence, not local A/B tests; the old lead becomes a reviewer.

Hardware envelope: RTX 4070 Ti SUPER (16 GB VRAM), WSL2 capped at 24 GB
RAM. Models >16 GB partially offload to CPU — cheap for MoE models (few
active parameters), expensive for dense ones. Stop `trellis` before loading
any `qwen4-35b` model (host-RAM starvation; see CLAUDE.md).

Last updated: 2026-12-15.

## Model hierarchy

The stack follows a **lead-per-domain** convention: each expertise domain has
one lead model (the best benchmark performer that runs on this hardware), and
multi-model review uses same-expertise models with *lower* benchmark scores as
supplementary reviewers to catch the lead's blind spots. Reviewer pools
deliberately include a different lineage (gpt-oss, OpenAI) so the models don't
share training blind spots. Since 2026-08-26, "best that runs on this
hardware" splits by **workload latency sensitivity**, not just by domain:
interactive/chat-facing roles keep the fastest good-enough model, while
unattended background queues (devteam engineer phases, the hardware
specialist below, reviewers) can afford a slower, higher-benchmark model —
the machine sits idle between jobs anyway. See this file's
2026-08-26 pass. **Any `qwen3.8:27b` usage in this stack means the
`-64k` derivative, never the bare tag** — the bare tag's reasoning
exhausts Ollama's 4k default context before producing output (observed
2026-08-28; see that doc's 2026-08-28 note).

| Domain | Lead | Reviewers |
| --- | --- | --- |
| Coding (interactive — chat coder, Coding Assistant preset) | `qwen4:35b-64k` (2026-12-14 pass: DeepSWE v1.1 61.8 vs 42.2 for qwen3.8:27b; ~50 tok/s) | `qwen3.8:27b-64k`, `gpt-oss:20b` |
| Coding (background — devteam engineer phases) | `qwen4:35b-64k` (highest-benchmark coding model that fits; pinned explicitly via `DEVTEAM_ENGINEER_MODEL_ID`; 2026-12-14, previously `qwen3.8:27b-64k`) | `qwen3.8:27b-64k`, `gpt-oss:20b` (via the coding reviewer pool) |
| KiCad build-plans (hardware specialist) | `qwen4:35b-64k` (same pin reasoning as background coding; 2026-12-14, previously `qwen3.8:27b-64k`) | — |
| Default chat / task dispatch | `qwen4:35b-64k` (Qwen4-35B-A3B on llama.cpp; Open WebUI id `qwen4-35b-64k`; 2026-12-12) | `qwen3.8:27b-64k`, `gpt-oss:20b` |
| General / agents / planning | `qwen4:35b-64k` (same model — one resident general model for chat and agents; text-only here) | `qwen3.8:27b-64k`, `gpt-oss:20b` |
| Vision understanding | `qwen3.8:27b-64k` (Qwen4 runs text-only here; natively multimodal; ~7.8 tok/s, 2026-12-17) | — |
| Image generation | Retired 2026-12-13 — ComfyUI removed (upstream image unmaintained since 2024-11, unused) | — |
| Image-to-3D | `TRELLIS-image-large` 1.2B (trellis service, GPU on-demand) | — |
| Speech (TTS, agent-usable) | Kokoro-82M (speech service, CPU) | — |
| Embeddings (RAG) | `qwen3-embedding:0.6b` | — |

The review workflow is exposed two ways: the **Code Auditor / General
Auditor** presets in [openwebui/contexts/](../openwebui/contexts/) (manual), and
the smolagents **auditor** agent (automated — see
[smolagents/README.md](../smolagents/README.md)). When a new model release beats
a lead on domain benchmarks and fits the hardware, the old lead becomes a
reviewer candidate and configs move on: `SMOLAGENTS_*_MODEL_ID` env vars, the
context presets, and this table.

The **debate** system (below) applies the same reviewer-decorrelation
reasoning to a different kind of task: its entrepreneur and monitor personas
default to the default-chat lead `qwen4:35b-64k` (both make judgment calls
where quality matters more than the multi-minute VRAM-swap cost, which is
fine for an unattended background tool), while its critic persona defaults to
`gpt-oss:20b-32k` — a context-bumped derivative (checklist §5h) of the same
cross-lineage model used in the reviewer pools — specifically so it doesn't
share the other two personas' blind spots. (The derivative exists because
the base model serves at Ollama's 4k default context, which truncates a
debate turn mid-answer; the reviewer pools still use base `gpt-oss:20b`,
whose short review prompts fit, but a long artifact review would hit the
same ceiling — switch the pool to the -32k derivative if that shows up.)

## Inference engine per model (2026-11-27)

Two engines run side by side. A model's engine is chosen on a same-day, same-conditions
bench plus at least two ops-eval runs.
- **Ollama** (makerops-core `ai/ollama`, :11434).
- **llama.cpp router** (makerops-core `ai/llamacpp`, :8110). Idle-sleeps after 300 s so the
  two engines share the GPU.

smolagents sends a model to llama.cpp only when its id is listed in
`SMOLAGENTS_LLAMACPP_MODELS` (see `smolagents/.env.example`). Open WebUI has both: Ollama
and an OpenAI-compatible connection to the router (`http://host.docker.internal:8110/v1`, key `no-key`).

| Model | Engine | Evidence |
|---|---|---|
| `qwen4-35b-64k` (smolagents `qwen4:35b-64k`) | **llama.cpp** | Only runs there (no Ollama build). `--n-cpu-moe 20` (16 spills VRAM, 16.7 GB > 15.1 GB free; 24/28 slower). Decode ~50 vs qwen3.6 ~70 tok/s; prefill 2200–3350 vs ~3525 at 25k tokens. Ops eval same day on llama.cpp b13024: Qwen4 26 & 26/29 vs qwen3.6 21 & 23/29; run time ~18 vs 16–18 min. Both fail ask-ambiguous-qty, ask-unknown-part, decline-zero-stock (they act instead of asking). Text-only (no mmproj; VRAM split leaves no room). **MTP speculative decoding since 2026-12-15** (official ggml-org Q4_0 sidecar, `spec-draft-cpu-moe`, +1.1 GB VRAM, peak 15.8/16.4 GB): decode 73–86 vs 53–55 tok/s on code/structured output, 62–68 vs 53 at a 23k-token context, prose ~unchanged; ops eval 24\*, 26, 26/29 (same three failures as baseline; \*one scorer miss on "could not" + one draft-only write on decline-email-customer-list), run time 11.0–11.7 vs 17.8–18.3 min (−38%). ngram-mod: only 0–8%. Results: `evals/results/2026-12-15-qwen4_35b-64k.json` (the three runs merged as trials 1–3, the first pass^3 row in `evals/RESULTS.md`). |
| `qwen3.6:35b-64k` | **llama.cpp** (retired 2026-12-15; GGUF removed) | Decode 66 vs 50 tok/s; prefill 2445 vs 1364 tok/s at 18k tokens; ~2.6 vs ~14.5 GiB locked host RAM; ops eval 22 & 24 vs 22 & 22/29. Text-only there: vision for this model stays on Ollama (adding the projector would overflow the tuned VRAM split). |
| `qwen3.6:35b` (coding tag) | Ollama (retired 2026-12-15) | Never moved; removed with the -64k entry. |
| `qwen3.5:9b-64k` | Ollama | Tie: decode 87.5 vs 85.5 tok/s, equal prefill. |
| `gpt-oss:20b-32k` | Ollama | llama.cpp decodes +27% (149 vs 117 tok/s), but its gpt-oss (harmony) parser returns HTTP 500 on ~22% of tool-calling turns ("does not match the expected peg-native format"): ops eval 5 & 7 vs 15 & 18/29. Plain completions are at parity. Re-test when the parser changes. |
| `qwen3.8:27b-64k` | Ollama | Ollama decodes 7.8 tok/s. Best llama.cpp was 6.5 (40 GPU layers + MTP draft); plain split 3.2–4.5. Ollama's Modelfile already uses the model's MTP heads (`draft_num_predict 4`). |
| `qwen3-embedding:0.6b` | Ollama | Tie: outputs equivalent (cosine ≥ 0.9996). Same file on both engines. |

**llama.cpp gotchas** (each one cost hours):
- smolagents' default `tool_choice: "required"` makes llama.cpp loop until the context
  fills; `agents/model.py` omits the field.
- Router model ids must not contain `:`.
- Ollama's GGUF blobs don't load in upstream llama.cpp.
- llama-server's 8 GB default host prompt cache is turned off (`cache-ram = 0`). Ollama
  doesn't expose it, and it caused 35b OOM kills.

## Installed models

| Model | Params / arch | Quant | Disk | Max ctx | Capabilities | Strengths | Weaknesses | Best for | Avoid for |
|---|---|---|---|---|---|---|---|---|---|
| `qwen4-35b` (router `qwen4-35b-64k`) | 35B MoE, 3B active + 20B n-gram PLE table lazy-loaded from disk | Q4_K_M (ggml-org) | 32.9 GB (`~/models/gguf/qwen4-35b`) | 1M native, run at 64k | text (image+text upstream; text-only here), tools, thinking | Beats qwen3.6:35b-64k on the ops eval (26 & 26 vs 21 & 23 /29); Apache-2.0 | Slower than qwen3.6:35b (decode ~50 vs ~70 tok/s) but ~6x faster than qwen3.8:27b-64k (~7.8 tok/s); llama.cpp only. 2026-12-14 evidence (model card huggingface.co/Qwen/Qwen4-35B-A3B) vs Qwen3.8-27B: DeepSWE v1.1 61.8 vs 42.2, Terminal Bench 4.1 21.2 vs 5.6, FrontierCode-AA 2.0 16.1 vs 14.9, NL2Repo 51.7 vs 42.3 | **General/agents/planning lead AND default chat/dispatch** (2026-12-12), **coding lead** + devteam engineer + KiCad specialist + n8n_builder (2026-12-14) — manager, web_researcher, coder, debate entrepreneur/monitor, most presets | Vision (no mmproj here); asking clarifying questions (acts instead) |
| `qwen3.6:27b` | 27B dense | Q4_K_M | 17 GB | 256K | text, vision, tools, thinking | Best coding quality in the stack as of 2026-08-08 | Superseded by `qwen3.8:27b-64k` below (2026-08-26) — nothing references this tag anymore | — | Removed 2026-12-13 (`ollama rm`), per docs/upgrade-policy.md |
| `qwen3.8:27b-64k` | 27B dense, num_ctx 64000 | Q4_K_M | 20 GB | 64K pinned | text, vision, tools, thinking | Successor to `qwen3.6:27b` (2026-08-26): SWE-bench Pro 61.7% (vs 53.5%), Terminal-Bench 2.1 73.0% (vs 63.4%); dense structure-precision; native multi-token prediction | Dense + CPU offload = ~7-8 tok/s generation at 64k context (measured 2026-08-28, real research-brief prompt: 1215 tokens/165s) — slower than the 3.6 generation's ~14 tok/s, likely the larger KV cache; **the bare `qwen3.8:27b` tag is unusable for any real prompt** — its reasoning burns Ollama's 4k default context before ever producing content (`done_reason` never resolves to a real answer) | **Vision lead** (plain chat, 2026-12-17; Studio moved to qwen4 the same day), **general reviewer** and **coding reviewer** / debate-adjacent model (2026-12-14; was hardware/KiCad specialist, devteam engineer and n8n_builder pin) — unattended quality-over-latency work | Interactive chat where a human is waiting seconds, not minutes, for an answer — confirm the tradeoff is acceptable before pointing a live chat preset at it |
| `gpt-oss:20b` | 20.9B MoE, 3.6B active | MXFP4 | 13 GB | 128K | text, tools, thinking | Only non-Qwen lineage in the stack → decorrelated blind spots; strong reasoning; fits VRAM entirely | Fumbles smolagents' tool-calling protocol (runs as RAW persona); raw-mode tool-mention footgun (empty output); no vision; 4k default ctx truncates long work | **Cross-lineage reviewer** in both audit pools; Code Auditor + General Auditor presets | Driving ToolCallingAgents; anything needing vision; long outputs on the base tag (use -32k) |
| `gpt-oss:20b-32k` | same weights, num_ctx 32768 | MXFP4 | shares 20b blobs | 32K pinned | text, tools, thinking | Same model without the 4k-context truncation | Same as 20b | **Debate critic** (RAW persona); long artifact reviews | Same as 20b |
| `qwen3-embedding:0.6b` | 0.6B | Q8_0 | 0.6 GB | 32K | embedding | Tiny, fast, good retrieval quality | Embeddings only | **RAG** — Open WebUI knowledge/embedding model | Anything generative |

## Removed models

| Model | Removed | Why |
|---|---|---|
| `qwen3-coder:30b` | 2026-07-16 | Superseded by the qwen3.6 generation; its hardware-specialist pin and coding-reviewer slot moved to `qwen3.6:27b` (higher benchmarks, smaller disk, adds vision). Freed 18.6 GB. |
| `gemma4:12b` | 2026-07-16 | Weak agentic benchmarks (17.4% SWE-bench Verified) and documented tool refusals; its cross-lineage general-auditor role was redundant with `gpt-oss:20b`, which now holds it. Freed 7.6 GB. |
| `qwen3.6:35b-32k` | 2026-07-16 | Orphaned num_ctx derivative — referenced by no preset, env var, or doc after the general lead standardized on `-64k`. |
| `qwen3.6:35b` | 2026-12-15 | Superseded by `qwen4:35b-64k` (general + all coding roles since 2026-12-12/14); the llama.cpp fallback was never used after the switch; its vision role was nominal (no preset or agent used it for images — `qwen3.5:9b` leads vision presets, `qwen3.8:27b-64k` is also natively multimodal for heavier vision); as a coding reviewer it shared Qwen lineage with qwen3.8 and added no diversity beyond `gpt-oss:20b`. Retired 17 days ahead of the planned 2026-12-26 date. Freed ~45 GB (Ollama blobs + llama.cpp GGUF). |
| `qwen3.5:9b`, `qwen3.5:9b-64k` | 2026-12-17 | Retired: vision lead → `qwen3.8:27b-64k` (verified: Ollama reports vision, described a test image; ~7.8 tok/s), general reviewer → `qwen3.8:27b-64k`; light presets already ran on `qwen4:35b-64k`. |
| `qwen3.6:35b-64k` (Ollama derivative and llama.cpp preset `qwen3.6-35b-64k`) | 2026-12-15 | Retired with `qwen3.6:35b` (same weights; see above). |

## Evaluated and rejected (2026-07 research pass)

- **GLM-5.2** (744B MoE) / **Kimi K2.7 Code** (1T MoE) — top open coders,
  need 300+ GB; not runnable here.
- **Llama 4 Scout** (109B total) — ~60 GB at Q4; doesn't fit.
- **Gemma 4 26B-A4B** — fast but far behind on agentic quality; same
  agent-reliability issues as its 12B sibling.
- **Laguna XS 2.1** (Poolside 33B MoE, 3B active) — credible agentic-coding
  specialist (70.9% SWE-bench Verified, interleaved thinking between tool
  calls) but scores below both qwen3.6 variants and lacks vision; revisit
  if a point release overtakes them.
- **Granite 4.1 8B / Phi-4-reasoning-vision 15B** — peers of `qwen3.5:9b`,
  not upgrades.

## Evaluated and rejected (2026-08-08 research pass)

- **Qwen3.8-Max** (2.4T MoE, ~95B active) — Alibaba's new flagship
  (announced 2026-08-03); far past any local fit.
- **Kimi K2.6** (1T MoE, 32B active) / **Kimi K3** (2.8T MoE) — Moonshot's
  latest; both need hundreds of GB even quantized.
- **DeepSeek V3.2** (671B MoE) / **V4-Flash** (284B) / **V4-Pro** (1.6T) —
  all far past the hardware envelope; R2 still unreleased.
- **GLM-5.2** (744B MoE) — still the top open-weights coder per public
  benchmarks, still the same rejected size class as the July pass.
- **GPT-OSS-120b** (117B) — needs a single 80 GB GPU; `gpt-oss:20b`
  remains the only GPT-OSS variant that fits.
- **Devstral Small 2** (24B, ~15-19 GB at Q4_K_M) — fits the VRAM envelope
  but scores 68% SWE-bench Verified, below both `qwen3.6:35b` (73.4%) and
  `qwen3.6:27b` (77.2%). No win.
- **Llama 4 Maverick** (~400B) — too big; Scout (109B) already rejected in
  the July pass.
- **Gemma 4 31B dense** — trails `qwen3.5:27b` (predecessor of the current
  leads) on SWE-bench Verified per its own release benchmarks.

**Resolved from prior pending:** **Qwen3.8-27B** — announced alongside
Max, open weights targeted for the week of 2026-08-10. Not yet published
as of the 2026-08-08 pass; see the 2026-08-26 pass below for the outcome.

## Evaluated (2026-08-26 research pass)

- **Qwen3.8-27B** (dense, shipped 2026-08-14, Apache 2.0) — **recommended
  swap for the `qwen3.6:27b` slot** (hardware/KiCad specialist + coding
  reviewer). Identical architecture and footprint to `qwen3.6:27b`
  (same 64 layers/hidden size/hybrid Gated DeltaNet+attention layout;
  Q4_K_M still ~17 GB, still needs partial CPU offload on 16 GB VRAM) —
  a drop-in, not a re-plan. Same param count, all gains from post-training:
  SWE-bench Pro 53.5→61.7, Terminal-Bench 2.1 63.4→73.0, LiveCodeBench v6
  83.9→90.3, OSWorld-Verified 63.9→84.3. Adds native multi-token
  prediction, reported at 65 tok/s decode — but every fast number found is
  full-GPU-residency on a 24 GB card; this hardware's 27B-class bottleneck
  is CPU-offload latency (measured ~14 tok/s gen on the 3.6 dense model),
  which MTP doesn't obviously fix. Treat as a same-role upgrade, not a
  fix for the "too slow to lead agentic loops" weakness. Not yet pulled —
  swap requires `ollama pull qwen3.8:27b`, then updating
  `HARDWARE_SPECIALIST_MODEL_ID`, the coding-reviewer pool, and
  `openwebui/contexts/kicad-specialist.md` per the model hierarchy doc.
- **No Qwen3.8 MoE variant exists yet.** The community is requesting a
  `35B-A3B` successor (parallel to `qwen3.6:35b`, which actually leads
  coding/general here) but Alibaba hasn't shipped one — nothing to
  evaluate against the current leads this pass.
- **"Ox Alpha"** (stealth model, topped OpenRouter/OpenCode rankings
  starting 2026-08-20) — confirmed 2026-08-26 as a Z.ai GLM-family model;
  weights promised public 2026-08-28. Decode-speed fingerprinting by the
  community suggests ~40B active / ~744B total MoE (GLM-5V-Turbo class) —
  the same size class as **GLM-5.2**, already rejected in the 2026-07 pass
  for needing 300+ GB. Open-weighting it doesn't change that arithmetic.
  Not runnable here regardless of license; confirm official card once
  published and close this out rather than re-researching from scratch.
- **Kimi K3** (2.8T MoE, shipped 2026-07-27, 76.8% SWE-bench Verified) —
  same rejected size class as **Kimi K2.7 Code**/**Kimi K2.6** from prior
  passes; still needs hundreds of GB.

## 2026-12-14 pass (upgrade Phase 5): Qwen4 leads coding

Qwen4-35B-A3B vs Qwen3.8-27B on the official model card
(huggingface.co/Qwen/Qwen4-35B-A3B): DeepSWE v1.1 61.8 vs 42.2, Terminal
Bench 4.1 21.2 vs 5.6, FrontierCode-AA 2.0 16.1 vs 14.9, NL2Repo 51.7 vs
42.3. qwen3.8:27b already beat qwen3.6:35b on every agentic coding benchmark,
so Qwen4 now leads both, and it decodes ~50 tok/s here vs ~7.8 for
qwen3.8:27b-64k on Ollama — so the "slower but higher-benchmark for
background work" rationale for pinning 27b no longer applies. Switched to
`qwen4:35b-64k`: coding lead (`SMOLAGENTS_CODING_MODEL_ID`), devteam engineer
phases, hardware/KiCad specialist, n8n_builder. Old leads become coding
reviewers (`qwen3.8:27b-64k`, `qwen3.6:35b`, `gpt-oss:20b`); qwen3.6:35b also
stays a vision model (alongside `qwen3.5:9b`). The qwen3.6:35b-64k fallback and its 2026-12-26
retirement are unchanged.

Follow-up (2026-12-15): qwen3.6:35b and its fallback were retired early, on
2026-12-15 (see Removed models); the reviewer pool is now `qwen3.8:27b-64k`,
`gpt-oss:20b`, and vision is `qwen3.5:9b` / `qwen3.8:27b-64k`.

Follow-up (2026-12-17): qwen3.5 retired; vision → `qwen3.8:27b-64k` (plain
chat; the Studio preset moved to `qwen4-35b-64k` instead — its vision
capability was off and its work is tool-driven; Ollama reports vision, described a test image correctly; ~7.8 tok/s,
first call ~67 s incl. cold load, so image chats are slower); general
reviewer pool → `qwen3.8:27b-64k` + `gpt-oss:20b` (old lead becomes
reviewer; background audits tolerate the slower model). Light presets already
ran on `qwen4:35b-64k`.

## Runtime note (2026-08-28): qwen3.8:27b needs the -64k derivative

The 2026-08-26 pass recommended `qwen3.8:27b` as a same-footprint upgrade
over `qwen3.6:27b` but didn't create a context derivative (`qwen3.6:27b`
had never needed one). Pointing the Researcher openwebui preset at the
bare tag surfaced a real bug: the model reasoned internally and returned
**no content** — `qwen3.8:27b`'s reasoning is verbose enough (this stack's
system prompts routinely run several hundred tokens, before tool schemas
or conversation history) to exhaust Ollama's 4k default context before
ever emitting an answer. This is the same class of bug already fixed
elsewhere in this stack (`qwen3.6:35b`, `qwen3.5:9b`, `gpt-oss:20b` all
needed `-64k`/`-32k` derivatives for the same reason) — it just hadn't
been hit for this specific model yet.

Fix: created `qwen3.8:27b-64k` (`ollama create` with `PARAMETER num_ctx
64000`, per `docs/ai-setup-checklist.md`'s convention) and repointed
every reference to `qwen3.8:27b` across the stack to the `-64k` tag —
`HARDWARE_SPECIALIST_MODEL_ID`, `DEVTEAM_ENGINEER_MODEL_ID`,
`CODING_REVIEW_MODEL_IDS`, the KiCad Specialist preset, and the Code
Auditor doc's suggested second-copy model. Verified fixed with a
research-brief-shaped prompt via native `/api/chat`: full, correctly
formatted content, `done_reason: stop`, no truncation
(`total_duration=165s` for `eval_count=1215` tokens, ~7-8 tok/s — slower
than the 3.6 generation's ~14 tok/s, plausibly the larger 64k KV cache).
**Takeaway for future model swaps in this stack: any newly pulled model
being used for real work needs a context-derivative check before being
trusted, not just a benchmark comparison** — a bare tag silently failing
this way (no error, no timeout, just an empty answer) is worse than an
outright crash.

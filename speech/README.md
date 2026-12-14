# speech — Text-to-Speech

An OpenAI-compatible text-to-speech service that gives the AI stack a voice:
the mcp-tools `speech` domain (`speech_generate_audio`) renders scripts
through it, and Open WebUI can read replies aloud with it.

| Service | Engine | Host port | Endpoint |
| --- | --- | --- | --- |
| `speech-tts` | [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) (Kokoro-82M) | 8093 | `/v1/audio/speech` |

It runs **CPU-only on purpose** — Kokoro (82M parameters) is fast enough on
CPU, and this keeps the GPU's VRAM free for the LLMs (see the model
hierarchy in [README.md](../README.md)).

**Speech-to-text** is Open WebUI's built-in local Whisper (faster-whisper,
CPU, inside the openwebui container; Admin Settings → Audio → engine
"Whisper (Local)"). A separate speaches service lived here until 2026-12-14;
it was retired because upstream stopped publishing (last final release
2025-09).

---

## Attribution

**Kokoro-FastAPI** is open-source software developed and maintained by the [Kokoro-FastAPI contributors](https://github.com/remsky/Kokoro-FastAPI/graphs/contributors), made freely available under the [Apache 2.0 License](https://github.com/remsky/Kokoro-FastAPI/blob/master/LICENSE). The underlying [Kokoro-82M model](https://huggingface.co/hexgrad/Kokoro-82M) is released under the Apache 2.0 License.

---

## Setup

### Start

```bash
./start.sh
```

On first run this copies `.env.example` → `.env` (no secrets to generate),
pulls the image, and starts the container. Kokoro's voice model ships in
the image.

### Wire into Open WebUI

**Admin Settings → Audio** (UI-side config — Open WebUI stores it in its
database; recreate from here after a reset):

- **Speech-to-Text**: engine `Whisper (Local)`, model `base` (`small` is
  more accurate and slower on CPU; downloaded on first use).
- **Text-to-Speech**: engine `OpenAI`, URL
  `http://host.docker.internal:8093/v1`, API key `no-key`, voice
  `af_heart`.

Then in a chat: microphone button to dictate, speaker icon on a reply to
hear it.

---

## Local Access

| | |
| --- | --- |
| **TTS API** | <http://localhost:8093/v1/audio/speech> |
| **Via name-proxy** | <http://tts.localhost> |

### Smoke test

```bash
curl -s http://localhost:8093/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"kokoro","input":"Hello from the maker ops stack.","voice":"af_heart"}' \
  -o out.wav
```

### Tuning

- **TTS voices**: Kokoro ships 50+ voices across 8 languages —
  `GET http://localhost:8093/v1/audio/voices` lists them.

---

## Files

| File | Purpose |
| --- | --- |
| `docker-compose.yml` | Single-container stack definition (tts) |
| `.env.example` | Configuration template |
| `start.sh` | Pull the image and start |
| `stop.sh` | Stop |
| `teardown.sh` | Full wipe with confirmation |

---

## Architecture

```text
mcp-tools speech domain / Open WebUI (Admin Settings → Audio)
  └─► host.docker.internal:8093/v1  → speech-tts  (Kokoro-FastAPI, CPU)

Browser (direct API use)
  └─► localhost:8093  /  tts.localhost  (via name-proxy)
```

---

## Cheat Sheet

### Logs

```bash
docker compose -p speech logs -f
```

### Upgrade

```bash
./stop.sh && ./start.sh   # pulls the tags pinned in docker-compose.yml; bump them there
```

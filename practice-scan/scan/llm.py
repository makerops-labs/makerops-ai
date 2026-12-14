"""Local model calls: the llama.cpp router (core ai/llamacpp, :8110), JSON-schema
constrained, thinking off. No cloud model anywhere in the scan.

`engine_session()` refuses to run while trellis is up (it holds ~5.4 GB host RAM, which
OOM-kills the 35b-class load; see makerops-ai CLAUDE.md), starts the llamacpp container
if it is stopped, and stops it again afterwards only if it started it.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime

from . import STATE

BASE = os.environ.get("PRACTICE_SCAN_LLAMACPP_BASE", "http://localhost:8110")
MODEL = os.environ.get("PRACTICE_SCAN_MODEL", "qwen4-35b-64k")
USAGE = STATE / "llm-usage.jsonl"


class Deferred(RuntimeError):
    """The run can't use the model now; try again later (the timer is Persistent)."""


class Truncated(ValueError):
    """The model hit max_tokens before finishing."""


def _healthy() -> bool:
    try:
        with urllib.request.urlopen(BASE + "/health", timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def _running(container: str) -> bool:
    out = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", container],
                         capture_output=True, text=True)
    return out.stdout.strip() == "true"


@contextmanager
def engine_session(wait_s: int = 180):
    if _running("trellis"):
        raise Deferred("trellis is running; stop it before the scan (host-RAM starvation)")
    started = False
    if not _healthy():
        if subprocess.run(["docker", "start", "llamacpp"], capture_output=True).returncode != 0:
            raise Deferred("llama.cpp router is down and `docker start llamacpp` failed")
        started = True
        deadline = time.monotonic() + wait_s
        while not _healthy():
            if time.monotonic() > deadline:
                raise Deferred(f"llama.cpp router not healthy after {wait_s}s")
            time.sleep(2)
    try:
        yield
    finally:
        if started:
            subprocess.run(["docker", "stop", "-t", "30", "llamacpp"], capture_output=True)


def chat_json(system: str, user: str, schema: dict, *, step: str, max_tokens: int = 4000,
              temperature: float = 0.3, timeout_s: int = 900) -> dict:
    body = {"model": MODEL, "max_tokens": max_tokens, "temperature": temperature, "stream": False,
            "reasoning_effort": "off",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": step, "strict": True, "schema": schema}}}
    req = urllib.request.Request(BASE + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout_s) as r:
        out = json.loads(r.read())
    choice = out["choices"][0]
    usage = out.get("usage") or {}
    STATE.mkdir(parents=True, exist_ok=True)
    with USAGE.open("a") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "step": step,
                            "model": MODEL, "prompt_tokens": usage.get("prompt_tokens"),
                            "completion_tokens": usage.get("completion_tokens"),
                            "seconds": round(time.monotonic() - t0, 1),
                            "finish": choice.get("finish_reason")}) + "\n")
    if choice.get("finish_reason") == "length":
        raise Truncated(f"{step}: hit max_tokens={max_tokens}")
    return json.loads(choice["message"].get("content") or "{}")

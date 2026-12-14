"""Trim candidates: things on this machine that nothing in the stack uses any more.

Reported in the brief for a person to act on; nothing here deletes anything. Every
check is code over local state (Ollama's model list, Docker's image and container
lists, git worktrees, the repos' files), so a candidate is a fact, not an opinion.
A check that cannot run (service down, no Docker) is skipped, never fatal.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

from . import WORKSPACE

OLLAMA_URL = os.environ.get("PRACTICE_SCAN_OLLAMA_URL", "http://localhost:11434")
# Where model names and image tags are referenced. Markdown and eval results are
# history (they name retired models on purpose), so they do not count as use.
CONFIG_ROOTS = ("makerops-ai", "makerops-core")
SKIP_DIRS = {".git", "data", "node_modules", "results", "__pycache__", ".venv"}
CONFIG_SUFFIXES = {".yml", ".yaml", ".py", ".sh", ".env", ".example", ".ini", ".json", ".toml", ""}


def _run(cmd: list[str], timeout: int = 60) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True).stdout


def config_files(roots=CONFIG_ROOTS) -> list[Path]:
    out = []
    for root in roots:
        base = WORKSPACE / root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.suffix in CONFIG_SUFFIXES or fn == ".env" or fn.startswith("docker-compose"):
                    out.append(p)
    return out


def live_text(files: list[Path]) -> str:
    """All non-comment lines of the config files: a commented-out model is not in use."""
    lines = []
    for p in files:
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        lines += [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    return "\n".join(lines)


def referenced(name: str, text: str) -> bool:
    """`qwen3.6:35b` is referenced by `qwen3.6:35b` but not by `qwen3.6:35b-64k`.
    `x:latest` is also referenced by a bare `x`."""
    names = [name] + ([name.removesuffix(":latest")] if name.endswith(":latest") else [])
    return any(re.search(rf"(?<![\w.:/-]){re.escape(n)}(?![\w.:-])", text) for n in names)


def ollama_models() -> list[tuple[str, float]]:
    with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=20) as r:
        return [(m["name"], m["size"] / 1e9) for m in json.load(r)["models"]]


def openwebui_base_models() -> str:
    """Workspace-model presets live in Open WebUI's database, not in the repo."""
    try:
        return _run(["docker", "exec", "openwebui", "python3", "-c",
                     "import sqlite3;c=sqlite3.connect('/app/backend/data/webui.db');"
                     "print('\\n'.join(r[0] for r in c.execute("
                     "'select base_model_id from model where base_model_id is not null')))"])
    except (OSError, subprocess.SubprocessError):
        return ""


def unused_models(models: list[tuple[str, float]], text: str) -> list[tuple[str, float]]:
    return [(n, gb) for n, gb in models if not referenced(n, text)]


_VAR = re.compile(r"\$\{(\w+)(?::?-([^}]*))?\}")


def _env_file(path: Path) -> dict[str, str]:
    env = {}
    try:
        for ln in path.read_text().splitlines():
            m = re.match(r"\s*([A-Za-z_]\w*)=(.*)", ln)
            if m and not ln.lstrip().startswith("#"):
                env[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass
    return env


def compose_image_refs(files: list[Path]) -> set[str]:
    """Every image a compose file in the workspace names, with ${VAR:-default} resolved
    from the .env beside it (what `docker compose` itself would pull)."""
    refs = set()
    for f in files:
        if not f.name.startswith("docker-compose"):
            continue
        env = _env_file(f.parent / ".env")
        for m in re.finditer(r"^\s*image:\s*['\"]?([^'\"\s]+)", f.read_text(), re.M):
            ref = _VAR.sub(lambda v: env.get(v.group(1)) or v.group(2) or "", m.group(1))
            ref = ref.split("@")[0]
            refs.add(ref if ":" in ref.split("/")[-1] else ref + ":latest")
    return refs


def _repo_tag(ref: str) -> tuple[str, str]:
    last = ref.split("/")[-1]
    if ":" in last:
        repo, tag = ref.rsplit(":", 1)
        return repo, tag
    return ref, "latest"


def superseded_images(images: list[tuple[str, float, str]], in_use: set[str], refs: set[str]) -> list[tuple[str, float]]:
    """An image tag no container uses (matched by image ID, so a digest-pinned image's
    local tag counts) and no compose file names, while another tag of the same repository
    is named: an older version left behind by an upgrade."""
    keep_repos = {_repo_tag(r)[0] for r in refs}
    return [(ref, gb) for ref, gb, image_id in images
            if image_id not in in_use and ref not in refs and _repo_tag(ref)[0] in keep_repos]


_UNITS = {"B": 1e-9, "KB": 1e-6, "kB": 1e-6, "MB": 1e-3, "GB": 1.0, "TB": 1e3}


def docker_images() -> tuple[list[tuple[str, float, str]], set[str]]:
    """([(repo:tag, GB, image id)], {image ids any container, running or stopped, uses})."""
    rows = _run(["docker", "images", "--no-trunc", "--format",
                 "{{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.ID}}"]).splitlines()
    images = []
    for row in rows:
        ref, size, image_id = row.split("\t")
        if ref.endswith(":<none>"):
            continue
        m = re.match(r"([\d.]+)\s*([kKMGT]?B)", size)
        images.append((ref, float(m.group(1)) * _UNITS.get(m.group(2), 0) if m else 0.0, image_id))
    containers = _run(["docker", "ps", "-aq"]).split()
    in_use = set(_run(["docker", "inspect", "--format", "{{.Image}}", *containers]).split()) if containers else set()
    return images, in_use


def gone_worktrees(repos=("makerops-ai", "makerops-core")) -> list[str]:
    """Linked worktrees whose branch's upstream was deleted (merged PRs)."""
    out = []
    for repo in repos:
        try:
            listing = _run(["git", "-C", str(WORKSPACE / repo), "worktree", "list", "--porcelain"])
        except (OSError, subprocess.SubprocessError):
            continue
        paths = [ln.split(" ", 1)[1] for ln in listing.splitlines() if ln.startswith("worktree ")]
        for p in paths[1:]:  # the first entry is the main checkout
            try:
                head = _run(["git", "-C", p, "status", "-sb"]).splitlines()[0]
            except (OSError, subprocess.SubprocessError, IndexError):
                continue
            if "[gone]" in head:
                out.append(p)
    return out


def candidates() -> tuple[dict[str, list], list[str]]:
    """({check: [rows]}, [checks that could not run])."""
    found: dict[str, list] = {}
    skipped: list[str] = []
    files = config_files()
    text = live_text(files)
    try:
        found["models"] = unused_models(ollama_models(), text + "\n" + openwebui_base_models())
    except OSError as exc:
        skipped.append(f"Ollama models: {exc}")
    try:
        images, in_use = docker_images()
        found["images"] = superseded_images(images, in_use, compose_image_refs(files))
    except (OSError, subprocess.SubprocessError) as exc:
        skipped.append(f"Docker images: {exc}")
    found["worktrees"] = gone_worktrees()
    return found, skipped


def brief_section(found: dict[str, list], skipped: list[str]) -> list[str]:
    models, images, trees = found.get("models", []), found.get("images", []), found.get("worktrees", [])
    if not (models or images or trees or skipped):
        return []
    out = ["## Trim candidates", "",
           "Nothing here is deleted automatically. Check each against docs/upgrade-policy.md, then remove it.", ""]
    for name, gb in models:
        out.append(f"- Ollama model `{name}` ({gb:.1f} GB): no config, .env or preset uses it. "
                   f"`docker exec ollama ollama rm {name}`")
    if images:
        total = sum(gb for _, gb in images)
        out.append(f"- {len(images)} superseded image tag(s), about {total:.1f} GB: "
                   + ", ".join(f"`{r}`" for r, _ in images[:12]) + (" …" if len(images) > 12 else "")
                   + ". `docker rmi <tag>`")
    for p in trees:
        out.append(f"- Git worktree `{p}`: its branch was merged and deleted upstream. `git worktree remove {p}`")
    for s in skipped:
        out.append(f"- (check skipped) {s}")
    return out + [""]

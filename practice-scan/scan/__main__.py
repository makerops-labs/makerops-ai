"""python3 -m scan run | record <card> <outcome> --evidence ... | cards

Exit 75 = deferred (trellis up or the model engine unavailable); the systemd unit
retries that code every 30 minutes and treats any other failure as final.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import sys
import traceback
from datetime import date

from . import DATA, STATE
from . import collect as C
from . import report as R
from . import trim as T
from .fetch import primary_text
from .grade import grade_item, screen, stack_profile, summarize_releases
from .llm import Deferred, engine_session
from .notify import send

EX_DEFERRED = 75
def _kind(item: dict) -> str:
    return item["source"].split(":", 1)[0]


def round_robin(items: list[dict]) -> list[dict]:
    """Interleave source kinds (arxiv, hn, hf, reddit) so one high-volume source can't
    take the whole grading budget; each kind keeps its own order."""
    queues: dict[str, list[dict]] = {}
    for it in items:
        queues.setdefault(_kind(it), []).append(it)
    out: list[dict] = []
    while any(queues.values()):
        for q in queues.values():
            if q:
                out.append(q.pop(0))
    return out


def run(days: int, max_screen: int, max_grade: int, email: bool) -> int:
    today = date.today()
    since = C.window_start(days, today)
    cfg = C.load_sources()
    items, status, errors = C.collect(cfg, since, today)
    seen = R.load_seen()
    fresh = [it for it in items if it["url"] not in seen]
    releases = [it for it in fresh if _kind(it) == "github"]
    new = round_robin([it for it in fresh if _kind(it) != "github"])[:max_screen]
    for n, it in enumerate(new, 1):
        it["id"] = f"I{n}"
    profile = stack_profile(status)

    findings: list[dict] = []
    release_notes: list[dict] = []
    done_urls: list[str] = []
    with engine_session():
        for comp in status:
            mine = [r for r in releases if r["source"] == f"github:{comp['repo']}"]
            if not mine:
                continue
            try:
                release_notes.append(summarize_releases(comp, mine, profile))
                done_urls += [r["url"] for r in mine]
            except Exception as exc:  # noqa: BLE001
                errors.append(f"releases {comp['repo']}: {type(exc).__name__}: {str(exc)[:200]}")
        relevant = screen(new, profile) if new else []
        relevant_urls = {it["url"] for it in relevant}
        done_urls += [it["url"] for it in new if it["url"] not in relevant_urls]
        watch = R.load_watch(today)
        for it in round_robin(relevant)[:max_grade]:
            try:
                findings.append(grade_item(it, primary_text(it), profile, watch))
                done_urls.append(it["url"])
            except Exception as exc:  # noqa: BLE001 — one bad item never sinks the run
                errors.append(f"grade {it['url']}: {type(exc).__name__}: {str(exc)[:200]}")

    cards = [R.write_card(f, today) for f in findings if f["grade"] in ("A", "B")]
    watch_added = R.update_watch(findings, today)
    R.mark_seen(done_urls, today)
    fpath = DATA / "findings" / f"{today.isoformat()}.jsonl"
    fpath.parent.mkdir(parents=True, exist_ok=True)
    with fpath.open("a") as fh:
        for f in findings:
            fh.write(json.dumps(f, ensure_ascii=False) + "\n")

    text = R.brief(today, collected=len(items), new=len(new), screened=relevant, findings=findings,
                   cards=cards, watch_added=watch_added, status=status, releases=release_notes,
                   unwatched=C.unwatched_images(cfg), errors=errors, since=since,
                   trim=T.brief_section(*T.candidates()))
    path = R.save_brief(text, today)
    print(f"brief: {path}")
    if email:
        print(f"delivery: {send(f'weekly brief {today.isoformat()}, {len(cards)} new card(s)', text)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scan")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="collect, screen, grade, write cards and the brief")
    r.add_argument("--days", type=int, default=8, help="look-back window (seen items are skipped)")
    r.add_argument("--max-screen", type=int, default=150)
    r.add_argument("--max-grade", type=int, default=25, help="relevant items graded per run; the rest wait")
    r.add_argument("--no-email", action="store_true")
    rec = sub.add_parser("record", help="record an experiment card's outcome")
    rec.add_argument("card")
    rec.add_argument("outcome", choices=R.OUTCOMES)
    rec.add_argument("--evidence", required=True, help="eval result files, benchmark numbers or a PR")
    sub.add_parser("cards", help="list cards waiting for a run")
    a = ap.parse_args(argv)

    if a.cmd == "record":
        R.record(a.card, a.outcome, a.evidence, date.today())
        return 0
    if a.cmd == "cards":
        for cid, title in R.open_cards():
            print(f"{cid}  {title}")
        return 0

    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "run.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another scan is running", file=sys.stderr)
            return EX_DEFERRED
        try:
            return run(a.days, a.max_screen, a.max_grade, not a.no_email)
        except Deferred as exc:
            print(f"deferred: {exc}", file=sys.stderr)
            return EX_DEFERRED
        except Exception:
            tb = traceback.format_exc()
            print(tb, file=sys.stderr)
            if not a.no_email:
                send("run FAILED", tb)
            return 1


if __name__ == "__main__":
    sys.exit(main())

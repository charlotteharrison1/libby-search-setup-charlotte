#!/usr/bin/env python3
"""AI filtering of a topic's collected groups, with explicit prompt versions.

  stage 1  prompts.json -> stage1_filter       group name (+ About text if pulled)
  stage 2  prompts.json -> stage2_with_posts   stage-1 "Unsure" groups that have sampled posts

Every verdict belongs to a (stage, version). A version is a snapshot of the prompt
(+ model) it was run with, so you choose what each run means:

  --mode new        start version N+1 (snapshots the current prompt) and judge ALL candidates.
                    Use when you've changed the prompt, or want a deliberate repeat run.
  --mode continue   keep adding to the LATEST version, judging only groups it has no verdict
                    for yet (new groups after a re-scrape, API failures, a --limit run).
                    Refuses if the prompt/model changed since that version started — that
                    would silently mix two prompts under one version number.

The group log shows each group's verdict from the latest version that judged it.

    python -m third_sector.filtering --topic uk_environmental_groups --stage 1 --mode new --note "first pass"
    python -m third_sector.filtering --topic uk_environmental_groups --stage 1 --mode continue
    python -m third_sector.filtering --topic uk_environmental_groups --stage 1 --compare 1 2

Files (third_sector/data/verdicts/): <slug>_versions.json, <slug>.jsonl (append-only verdicts).
Optional inputs: data/about_pages/<slug>_about.csv, data/posts/<slug>_posts.csv (url, posts).
"""

import argparse
import difflib
import hashlib
import json
import logging
import sys
from collections import Counter
from datetime import datetime

import pandas as pd

from libby_core import ai
from third_sector import config
from third_sector.generate_search import DEFAULT_MODEL
from third_sector.pipeline import GROUP_LOG_COLUMNS, num, upsert_group_log
from third_sector.settings import ABOUT_DIR, OUTPUT_DIR, POSTS_DIR, VERDICTS_DIR
from uk import about_context

logger = logging.getLogger(__name__)

STAGE_PROMPTS = {1: "stage1_filter", 2: "stage2_with_posts"}
CHUNK = 100  # verdicts are saved every CHUNK groups, so an interrupted run loses little


# ── storage ─────────────────────────────────────────────────────────────

def _versions_path(slug):
    return VERDICTS_DIR / f"{slug}_versions.json"


def _verdicts_path(slug):
    return VERDICTS_DIR / f"{slug}.jsonl"


def versions(slug: str, stage: int) -> list[dict]:
    p = _versions_path(slug)
    allv = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    return [v for v in allv if v["stage"] == stage]


def _add_version(slug: str, v: dict) -> None:
    p = _versions_path(slug)
    allv = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    p.write_text(json.dumps(allv + [v], indent=1, ensure_ascii=False), encoding="utf-8")


def all_verdicts(slug: str) -> list[dict]:
    p = _verdicts_path(slug)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def verdicts(slug: str, stage: int, version: int) -> dict[str, dict]:
    """{url: record} for one version (a later line for the same url wins)."""
    return {r["url"]: r for r in all_verdicts(slug) if r["stage"] == stage and r["version"] == version}


def latest_verdicts(slug: str, stage: int) -> dict[str, dict]:
    """{url: record} using, for each group, the highest version that judged it."""
    out: dict[str, dict] = {}
    for r in sorted((r for r in all_verdicts(slug) if r["stage"] == stage), key=lambda r: r["version"]):
        out[r["url"]] = r
    return out


# ── prompts ─────────────────────────────────────────────────────────────

class _Keep(dict):
    def __missing__(self, k):
        return "{" + k + "}"


def snapshot(topic: dict, stage: int) -> tuple[str, str]:
    """(template, readable text with the topic filled in and per-group fields left as {placeholders})."""
    template = config.prompt_for(topic, STAGE_PROMPTS[stage])
    return template, template.format_map(_Keep(topic=topic["name"], topic_description=topic["description"]))


def prompt_hash(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:8]


def parse_verdict(reply) -> str | None:
    words = str(reply or "").strip().split()
    word = words[0].strip(".,:;!'\"*").casefold() if words else ""
    return {"yes": "Yes", "no": "No", "unsure": "Unsure"}.get(word)


# ── inputs ──────────────────────────────────────────────────────────────

def _url(u) -> str:
    return str(u).strip().rstrip("/") + "/"


def load_raw(slug: str) -> pd.DataFrame:
    path = OUTPUT_DIR / f"raw_{slug}.csv"
    if not path.exists():
        sys.exit(f"No collected groups at {path} — run 'Collect groups' first.")
    return pd.read_csv(path, encoding="utf-8", encoding_errors="surrogatepass")


def candidates(slug: str, stage: int) -> pd.DataFrame:
    raw = load_raw(slug)
    if stage == 1:
        return raw.reset_index(drop=True)
    unsure = {u for u, r in latest_verdicts(slug, 1).items() if r["verdict"] == "Unsure"}
    p = POSTS_DIR / f"{slug}_posts.csv"
    posts = {}
    if p.exists():
        pf = pd.read_csv(p, dtype=str).dropna(subset=["url", "posts"])
        posts = {_url(u): t for u, t in zip(pf["url"], pf["posts"])}
    out = raw[raw["url"].isin(unsure)].copy()
    out["posts"] = out["url"].map(posts)
    logger.info("stage 2: %d stage-1 Unsure groups, %d with sampled posts", len(out), out["posts"].notna().sum())
    return out.dropna(subset=["posts"]).reset_index(drop=True)


# ── running ─────────────────────────────────────────────────────────────

def run(slug: str, stage: int, mode: str, limit: int = 0, note: str = "", model: str = DEFAULT_MODEL) -> None:
    topic = config.get_topic(slug)
    template, text = snapshot(topic, stage)
    h = prompt_hash(text)
    vs = versions(slug, stage)

    if mode == "continue":
        if not vs:
            sys.exit(f"No stage {stage} version exists yet — start one with 'new version'.")
        ver = vs[-1]
        if ver["prompt_hash"] != h or ver["model"] != model:
            sys.exit(
                f"The stage {stage} prompt or model has changed since v{ver['version']} started "
                f"(v{ver['version']}: {ver['prompt_hash']} / {ver['model']}, now: {h} / {model}).\n"
                f"Start a NEW version to use the new prompt, or revert the prompt to continue v{ver['version']}."
            )
    else:
        ver = {"stage": stage, "version": len(vs) + 1, "created": datetime.now().isoformat(timespec="seconds"),
               "model": model, "prompt": text, "prompt_hash": h, "note": note}
        if vs and vs[-1]["prompt_hash"] == h and vs[-1]["model"] == model:
            logger.info("note: same prompt and model as v%d — this is a repeat run (its differences are noise)", vs[-1]["version"])
        _add_version(slug, ver)

    cands = candidates(slug, stage)
    done = verdicts(slug, stage, ver["version"])
    todo = cands[~cands["url"].isin(done)]
    logger.info("stage %d v%d: %d candidates, %d already judged in this version, %d to do",
                stage, ver["version"], len(cands), len(cands) - len(todo), len(todo))
    if limit:
        todo = todo.head(limit)
        logger.info("--limit %d: judging the %d largest of those", limit, len(todo))

    about = {}
    ap = ABOUT_DIR / f"{slug}_about.csv"
    if ap.exists():
        about = {_url(u): t for u, t in about_context.load_about_context(ap).items()}

    def get_prompt(row):
        name = about_context._clean_text(str(row["url"] if pd.isna(row.get("name")) else row["name"]))
        ctx = about.get(row["url"], "")
        return template.format(
            topic=topic["name"], topic_description=topic["description"], group_name=name,
            about_context=f'Additional context — an excerpt from this group\'s own Facebook About page: "{ctx}"\n\n' if ctx else "",
            posts=about_context._clean_text(str(row.get("posts", ""))),
        )

    counts, failed = Counter(), 0
    for i in range(0, len(todo), CHUNK):
        chunk = ai.iterate_df_rows(todo.iloc[i:i + CHUNK].copy(), get_prompt, "reply", model=model)
        if "reply" not in chunk.columns:
            failed += len(chunk)
            continue
        lines = []
        for r in chunk.to_dict("records"):
            v = parse_verdict(r.get("reply"))
            if v is None:  # API error or unparseable: leave it undone so 'continue' retries it
                failed += 1
                continue
            counts[v] += 1
            lines.append(json.dumps({"stage": stage, "version": ver["version"], "url": r["url"], "name": r.get("name", ""),
                                     "verdict": v, "ts": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False))
        with open(_verdicts_path(slug), "a", encoding="utf-8") as f:
            f.writelines(l + "\n" for l in lines)
        logger.info("  %d/%d judged", min(i + CHUNK, len(todo)), len(todo))

    logger.info("stage %d v%d done: %s%s", stage, ver["version"], dict(counts), f", {failed} failed (re-run 'continue' to retry)" if failed else "")
    sync_log(slug)


# ── group log ───────────────────────────────────────────────────────────

def sync_log(slug: str) -> None:
    """Rebuild this topic's group-log rows from the collected groups + latest verdicts."""
    topic = config.get_topic(slug)
    raw = load_raw(slug)
    s1, s2 = latest_verdicts(slug, 1), latest_verdicts(slug, 2)
    rows = []
    for r in raw.to_dict("records"):
        rec, stage = (s2[r["url"]], "stage2") if r["url"] in s2 else (s1.get(r["url"]), "stage1")
        if rec:
            verdict = rec["verdict"]
            accepted = {"Yes": "Y", "No": "N"}.get(verdict, "")
            reason = f"{stage} v{rec['version']}: {verdict}"
        else:
            stage, accepted, reason = "collected", "", ""
        rows.append({
            "group": r.get("name", ""), "group_url": r["url"], "area_type": "topic", "area_name": topic["name"],
            "accepted": accepted, "stage": stage, "reason": (reason + " · " if reason else "") + f"Found by: {r['found_by']}",
            "members": num(r.get("member_count")),
            "posts_a_month": num(r["posts_per_day"] * 30) if pd.notna(r.get("posts_per_day")) else "",
        })
    upsert_group_log(topic["name"], rows)


# ── summaries & comparison ──────────────────────────────────────────────

def summary(slug: str, stage: int) -> list[dict]:
    """Each version with its verdict counts, plus whether the prompt has changed since."""
    topic = config.get_topic(slug)
    now = prompt_hash(snapshot(topic, stage)[1])
    allv = [r for r in all_verdicts(slug) if r["stage"] == stage]
    out = []
    for v in versions(slug, stage):
        mine = {r["url"]: r["verdict"] for r in allv if r["version"] == v["version"]}
        c = Counter(mine.values())
        out.append({k: v[k] for k in ("version", "created", "model", "prompt_hash", "note")}
                    | {"judged": len(mine), "yes": c["Yes"], "unsure": c["Unsure"], "no": c["No"],
                       "prompt_changed_since": v["prompt_hash"] != now})
    return out


def compare(slug: str, stage: int, a: int, b: int) -> dict:
    """Group-level diff of two versions, over the groups both judged."""
    va, vb = verdicts(slug, stage, a), verdicts(slug, stage, b)
    both = va.keys() & vb.keys()
    flips = sorted(({"url": u, "name": vb[u].get("name", ""), "a": va[u]["verdict"], "b": vb[u]["verdict"]}
                    for u in both if va[u]["verdict"] != vb[u]["verdict"]), key=lambda f: (f["a"], f["b"], f["name"]))
    meta = {v["version"]: v for v in versions(slug, stage)}
    pa, pb = meta[a], meta[b]
    return {
        "a": a, "b": b, "overlap": len(both), "only_a": len(va.keys() - vb.keys()), "only_b": len(vb.keys() - va.keys()),
        "same_prompt": (pa["prompt_hash"], pa["model"]) == (pb["prompt_hash"], pb["model"]),
        "pct_changed": round(100 * len(flips) / len(both), 1) if both else None,
        "transitions": dict(Counter(f"{va[u]['verdict']} → {vb[u]['verdict']}" for u in both)),
        "flips": flips,
        "prompt_diff": [] if pa["prompt"] == pb["prompt"] else list(difflib.unified_diff(
            pa["prompt"].splitlines(), pb["prompt"].splitlines(), f"v{a}", f"v{b}", lineterm="", n=1)),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--topic", required=True)
    p.add_argument("--stage", type=int, choices=[1, 2], required=True)
    p.add_argument("--mode", choices=["new", "continue"])
    p.add_argument("--limit", type=int, default=0, help="Judge at most this many groups (largest first)")
    p.add_argument("--note", default="", help="Label for a new version")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--compare", nargs=2, type=int, metavar=("A", "B"))
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.compare:
        r = compare(a.topic, a.stage, *a.compare)
        print({k: v for k, v in r.items() if k not in ("flips", "prompt_diff")})
        print("\n".join(r["prompt_diff"]))
    elif a.mode:
        run(a.topic, a.stage, a.mode, a.limit, a.note, a.model)
    else:
        p.error("give --mode new|continue or --compare A B")


if __name__ == "__main__":
    main()

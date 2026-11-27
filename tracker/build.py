#!/usr/bin/env python3
"""Build the one-off-scrape tracker site into tracker/site/ (see tracker/update.sh).

Reads the ranked seat list (uk/data/search_targets/labour_by_majority.tsv),
local status (search files, scraped files, group_log.csv) and, in one SSH
call, libby's queue state (pushed folders, data/.done markers,
queue_progress.log). Writes site/data.json plus site/seats/<slug>.json (the
reviewed groups) for every processed seat, and the raw collected groups
(not yet assessed) for every seat scraped but not processed yet. Also writes tracker/to_prep.txt
(next unprepped seats, in rank order) and tracker/to_sync.txt (scraped on
libby but not processed here) for update.sh --daily.

    python3 tracker/build.py
"""

import csv
import io
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from uk.parsing import parse_details  # noqa: E402
HERE = ROOT / "tracker"
SITE = HERE / "site"
RANKED = ROOT / "uk/data/search_targets/labour_by_majority.tsv"
SEARCH_TARGETS = ROOT / "uk/data/search_targets"
SCRAPED = ROOT / "uk/data/scraped"
GROUP_LOG = ROOT / "uk/output/group_log.csv"
PREP_AHEAD = 30  # keep this many seats pushed and waiting; scraping does 10-14 a day on work days

REMOTE = r"""cd /home/pub/libby_download
for d in constituencies/*/; do s=$(basename "$d"); [ -f "$d${s}_search_targets.csv" ] && echo "P $s"; [ -f "${d}data/.done" ] && echo "D $s"; done
pgrep -f run_queue.sh >/dev/null && echo "R running" || echo "R stopped"
tail -n 2000 queue_progress.log 2>/dev/null | sed 's/^/L /'"""


def libby_state():
    out = subprocess.run(["ssh", "-o", "ConnectTimeout=15", "libby", REMOTE],
                         capture_output=True, text=True, timeout=120, check=True).stdout
    pushed, done, log, loop = set(), set(), [], "unknown"
    for line in out.splitlines():
        tag, _, rest = line.partition(" ")
        if tag == "P": pushed.add(rest)
        elif tag == "D": done.add(rest)
        elif tag == "R": loop = rest
        elif tag == "L": log.append(rest)
    return pushed, done, log, loop


def last_events(log):
    """slug -> (event, timestamp, message) for its latest START/DONE/FAIL/STOP line."""
    ev = {}
    for line in log:
        parts = line.split(maxsplit=4)
        if len(parts) >= 4 and parts[2] in ("START", "DONE", "FAIL", "STOP"):
            ev[parts[3].rstrip(":")] = (parts[2], f"{parts[0]} {parts[1]}", parts[4] if len(parts) > 4 else "")
    return ev


def alerts(log, loop, rows):
    """Problems worth a red banner on the site. libby's log clock is UTC."""
    out = []
    if any(r["status"] not in ("processed", "scraped") for r in rows) and loop != "running":
        out.append("Scraper loop is NOT running on libby — nothing is being scraped. "
                   "Restart: ssh libby, cd /home/pub/libby_download && nohup ./run_queue.sh >/dev/null 2>&1 &")
    if not log:
        return out
    last = log[-1]
    event = last.split()[2] if len(last.split()) > 2 else ""
    if event == "STOP":
        out.append("Scraper stopped: " + last)
    elif event == "FAIL":
        out.append("Last seat failed (the loop will retry it, up to 3 times): " + last)
    elif event == "WAIT" and "not pushed" in last:
        waits = 0
        for line in reversed(log):
            if " WAIT " not in line or "not pushed" not in line:
                break
            waits += 1
        if waits >= 12:
            out.append(f"Scraper has waited {waits * 10} min for the next seat to be pushed — prep is behind "
                       "(run tracker/update.sh --daily on the Mac).")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        idle = (now - datetime.strptime(" ".join(last.split()[:2]), "%Y-%m-%d %H:%M:%S")).total_seconds() / 60
    except ValueError:
        idle = 0
    if loop == "running" and event not in ("QUIET", "FINISHED") and 9 <= now.hour < 22 and idle > 90:
        out.append(f"No scraper activity for {idle:.0f} min — it may be stuck. Check queue_logs/ on libby and VNC (:2).")
    return out


def daily_alerts(path=HERE / "logs/daily.log"):
    """Problems from the last `update.sh --daily` run (prep / sync / archive),
    and a warning if it hasn't run for over 26 h. Only where that log exists
    (the machine running the daily job)."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("=== ") and l.rstrip().endswith("--daily")]
    if not starts:
        return []
    header, block = lines[starts[-1]], lines[starts[-1] + 1:]
    out = []
    try:
        ran = datetime.strptime(" ".join(header.split()[1:3]), "%Y-%m-%d %H:%M:%S")
        hours = (datetime.now() - ran).total_seconds() / 3600   # same machine, same clock
        if hours > 26:
            out.append(f"The daily job (prep, processing, archive) last ran {hours:.0f} h ago — check cron on cl1.")
    except ValueError:
        pass
    problems = [l.strip() for l in block if "failed for:" in l or l.startswith("Traceback") or "RuntimeError" in l]
    if problems:
        out.append(f"Last daily run ({header.split()[1]}) had problems — they'll be retried next run; "
                   "see tracker/logs/daily.log on cl1: " + " | ".join(dict.fromkeys(problems))[:600])
    return out


def today_plan(log):
    """e.g. "Today: up to 12 seats, 3 done" / "Today: rest day" (libby's clock = UTC)."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    plan = next((l.split(": ", 1)[1] for l in reversed(log) if l.startswith(today) and " DAY " in l), "")
    if not plan:
        return ""
    done = sum(1 for l in log if l.startswith(today) and " DONE " in l)
    return f"Today: {plan}" + ("" if plan == "rest day" else f", {done} done")


def raw_groups(slug):
    """Every distinct group a scraped-but-unprocessed seat's searches found, in
    the seats/<slug>.json shape, outcome "raw". Reads the local scraped copy if
    the daily sync already pulled it, else libby's file. None if unavailable."""
    local = SCRAPED / f"{slug}_search_targets.csv"
    try:
        if local.exists():
            text = local.read_text(encoding="utf-8", errors="replace")
        else:
            text = subprocess.run(
                ["ssh", "-o", "ConnectTimeout=15", "libby",
                 f"cat /home/pub/libby_download/constituencies/{slug}/data/{slug}_search_targets.csv"],
                capture_output=True, text=True, errors="replace", timeout=120, check=True).stdout
        df = pd.read_csv(io.StringIO(text), dtype=str)
        found = {}
        for search, groups in zip(df.search_string, df.groups):
            if isinstance(groups, str) and groups.strip():
                for g in json.loads(groups):
                    found.setdefault(g["url"], [g.get("name", ""), g.get("details", ""), []])[2].append(search)
    except Exception as e:  # display only — never break the build over one seat
        print(f"raw groups for {slug} unavailable: {e}")
        return None
    out = []
    for url, (name, details, searches) in found.items():
        d = parse_details(details)
        private = "Private · " if d.public_y_n is False else ""
        searches = list(dict.fromkeys(searches))
        found_by = f"Found by {len(searches)} search{'es' * (len(searches) > 1)}: " + "; ".join(searches[:3]) + ("; …" if len(searches) > 3 else "")
        out.append([name, url, "raw", private + found_by,
                    d.members or "", d.posts_a_month or ""])
    return out


def outcome(r):
    if r["accepted"] == "Y":
        return "accepted"
    if r["stage"] == "ai_assessment" or (not r["stage"] and r["reason"].startswith("AI assess")):
        return "ai"
    return "auto"


def main():
    seats = list(csv.DictReader(open(RANKED), delimiter="\t"))
    pushed, done, log, loop = libby_state()
    events = last_events(log)

    gl = pd.read_csv(GROUP_LOG, dtype=str, encoding="utf-8", encoding_errors="replace").fillna("")  # display only
    gl = gl[gl.area_type == "constituency"]
    by_seat = {name: g for name, g in gl.groupby("area_name")}

    shutil.rmtree(SITE, ignore_errors=True)
    (SITE / "seats").mkdir(parents=True)
    shutil.copy(HERE / "index.html", SITE / "index.html")

    rows, to_prep, to_sync = [], [], []
    for s in seats:
        slug, name = s["slug"], s["name"]
        ev, ev_at, ev_msg = events.get(slug, ("", "", ""))
        g = by_seat.get(name)
        local_scraped = (SCRAPED / f"{slug}_search_targets.csv").exists()
        if g is not None:
            status = "processed"
        elif slug in done or local_scraped:
            status = "scraped"
        elif ev in ("START", "FAIL", "STOP"):
            status = {"START": "scraping", "FAIL": "failed", "STOP": "stopped"}[ev]
        elif slug in pushed:
            status = "pushed"
        elif (SEARCH_TARGETS / f"{slug}_search_targets.csv").exists():
            status = "prepared"
        else:
            status = "queued"

        row = {"rank": int(s["rank"]), "name": name, "slug": slug, "majority": int(s["majority"]),
               "status": status, "at": ev_at,
               "note": ev_msg if status in ("failed", "stopped") else ""}
        if g is not None:
            oc = g.apply(outcome, axis=1)
            row.update(accepted=int((oc == "accepted").sum()), rejected=int((oc != "accepted").sum()))
            (SITE / "seats" / f"{slug}.json").write_text(json.dumps(
                [[r.group, r.group_url, o, r.reason, r.members, r.posts_a_month]
                 for r, o in zip(g.itertuples(), oc)], ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8", errors="replace")
        elif status == "scraped":
            raw = raw_groups(slug)
            if raw is not None:
                row["collected"] = len(raw)
                (SITE / "seats" / f"{slug}.json").write_text(json.dumps(
                    raw, ensure_ascii=False, separators=(",", ":")), encoding="utf-8", errors="replace")
        rows.append(row)

        if status in ("queued", "prepared"):  # prepared = generated but push never landed
            to_prep.append(name)
        if slug in done and g is None:
            to_sync.append(name)

    (SITE / "data.json").write_text(json.dumps({
        "built": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "loop": loop,
        "alerts": alerts(log, loop, rows) + daily_alerts(),
        "today": today_plan(log),
        "log": log[-8:],
        "seats": rows,
    }, ensure_ascii=False), encoding="utf-8")
    waiting = sum(r["status"] == "pushed" for r in rows)
    (HERE / "to_prep.txt").write_text("".join(f"{n}\n" for n in to_prep[:max(0, PREP_AHEAD - waiting)]))
    (HERE / "to_sync.txt").write_text("".join(f"{n}\n" for n in to_sync))

    counts = pd.Series([r["status"] for r in rows]).value_counts().to_dict()
    print(f"built {SITE}: {counts}; loop {loop}; to_prep {max(0, min(len(to_prep), PREP_AHEAD - waiting))}; to_sync {len(to_sync)}")


if __name__ == "__main__":
    main()

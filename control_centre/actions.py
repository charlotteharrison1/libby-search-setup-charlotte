"""Fixed registry of commands the control centre can run. Deliberately NOT
a free-form shell box — every action builds an explicit argv list (never
shell=True / string interpolation of user input), so the UI can only ever
run one of these known commands, just with area-specific arguments filled
in. This is also what "show the command that's really running" means in
practice: build_command() returns the exact argv the UI displays and
subprocess actually executes — never a paraphrase.

Each action declares which area `type` (constituency/ward/either) it
applies to, since uk.pipeline and uk.pipeline_ward take different
arguments (a display name vs a scraped file path).
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEVICE = "libby"
REMOTE_BASE = "/home/pub/libby_download"


class UnknownAction(Exception):
    pass


def _ssh(remote_command: str, force_tty: bool = False) -> list[str]:
    # force_tty (-tt): a bare `ssh host "cmd"` never allocates a remote
    # pseudo-terminal, unlike a real interactive `ssh host` session. That
    # turned out to matter for run_remote_scrape specifically — script.py
    # launches Chrome successfully in a real interactive session but not
    # through a bare non-interactive one, and -tt is the standard fix for
    # this exact class of "remote GUI automation over SSH" problem. -tt
    # (not a single -t) forces allocation even though the LOCAL side (this
    # Flask subprocess) has no real terminal of its own to request one from.
    cmd = ["ssh"]
    if force_tty:
        cmd.append("-tt")
    cmd += [DEVICE, remote_command]
    return cmd


# Each builder takes (row: dict from status.build_status_table, params: dict
# from the request body) and returns an argv list. `cwd` is always REPO_ROOT
# except where noted.

def _build_prep(row, params):
    if row["type"] != "constituency":
        raise UnknownAction("Prep (generate+push) only supports constituencies — ward generation uses adhoc_wards.csv (see generate_search_ward.py) and isn't a one-name action.")
    cmd = [str(REPO_ROOT / "batch_pipeline.sh"), "prep"]
    if params.get("force"):
        cmd.append("--force")
    cmd.append(row["name"])
    return cmd


def _build_prep_bulk(row, params):
    # Doesn't use `row`/needs_area — the frontend's "Pick 5" resolves which
    # areas from the already-loaded status data (no server round-trip to
    # decide "next"), and sends the chosen names directly.
    names = params.get("names") or []
    if not names:
        raise UnknownAction("Bulk prep needs at least one area name (pick via \"Pick 5\" first)")
    cmd = [str(REPO_ROOT / "batch_pipeline.sh"), "prep"]
    if params.get("force"):
        cmd.append("--force")
    cmd.extend(names)
    return cmd


def _build_push(row, params):
    if row["type"] == "custom":
        raise UnknownAction("Push doesn't apply to custom regions — they have no scrape of their own (see uk/pipeline_custom.py); they reuse each member constituency's already-scraped data.")
    cmd = [str(REPO_ROOT / "sync_scrape.sh"), "push"]
    if row["type"] == "ward":
        cmd.append("--wards")
    cmd.append(row["name"])
    return cmd


def _build_pull(row, params):
    if row["type"] == "custom":
        raise UnknownAction("Pull doesn't apply to custom regions — they have no scrape of their own (see uk/pipeline_custom.py); they reuse each member constituency's already-scraped data.")
    cmd = [str(REPO_ROOT / "sync_scrape.sh"), "pull"]
    if params.get("force"):
        cmd.append("--force")
    if row["type"] == "ward":
        cmd.append("--wards")
    cmd.append(row["name"])
    return cmd


def _build_pull_bulk(row, params):
    # sync_scrape.sh pull --all already covers every constituency + ward
    # with a local search-targets file — and, since it skips anything
    # whose scraped file already exists, that's naturally "pull everything
    # not yet pulled" with no name list to build here. --force flips that
    # to "re-pull everything, replacing what's already there".
    cmd = [str(REPO_ROOT / "sync_scrape.sh"), "pull", "--all"]
    if params.get("force"):
        cmd.append("--force")
    return cmd


def _build_pull_about(row, params):
    if row["type"] == "custom":
        raise UnknownAction("Pull-about doesn't apply to custom regions — About-context is scraped per member constituency, not per region.")
    cmd = [str(REPO_ROOT / "pull_about.sh")]
    if row["type"] == "ward":
        cmd.append("--wards")
    cmd.append(row["name"])
    return cmd


def _build_run_pipeline(row, params):
    if row["type"] == "custom":
        # No --input, no scraped file of its own — uk.pipeline_custom pools
        # each member constituency's already-scraped data itself (see its
        # module docstring). `force` here means "re-resolve region
        # membership + regenerate the region overview", not "reprocess" —
        # there's no per-region resumability cache to bypass (every run
        # reprocesses fresh, same as uk.pipeline_ward).
        cmd = ["python3", "-m", "uk.pipeline_custom", "--area", row["name"]]
        if params.get("stop_before_ai_assessment"):
            cmd.append("--stop-before-ai-assessment")
        if params.get("force"):
            cmd.append("--force-membership")
        if params.get("about"):
            cmd.append("--about")
        elif params.get("context"):
            cmd.append("--context")
        return cmd
    if row["type"] == "constituency":
        # Must pass --input explicitly, pointing at this constituency's own
        # pulled scrape (uk/data/scraped/<slug>_search_targets.csv) — the
        # same file batch_pipeline.sh's "sync" mode uses. Without --input,
        # uk.pipeline falls back to its NEW_SCRAPE_PATH default
        # (master_constituency_place_data_file.csv), a single shared file
        # that's only ever correct for a full, all-constituencies run — not
        # for one constituency at a time.
        scraped_path = REPO_ROOT / "uk" / "data" / "scraped" / f"{row['slug']}_search_targets.csv"
        cmd = ["python3", "-m", "uk.pipeline", "--input", str(scraped_path), "--constituency", row["name"]]
        if params.get("stop_before_ai_assessment"):
            cmd.append("--stop-before-ai-assessment")
        if params.get("force"):
            # uk.pipeline_ward has no such flag — it always reprocesses fresh
            # (no per-ward resumability cache), so --force is constituency-only.
            cmd.append("--force")
    else:
        scraped_path = REPO_ROOT / "uk" / "data" / "scraped" / "wards" / f"{row['slug']}_search_targets.csv"
        cmd = ["python3", "-m", "uk.pipeline_ward", "--input", str(scraped_path)]
        if params.get("stop_before_ai_assessment"):
            cmd.append("--stop-before-ai-assessment")
    if params.get("about"):
        cmd.append("--about")
    elif params.get("context"):
        cmd.append("--context")
    return cmd


def _build_set_scrape_target(row, params):
    if row["type"] == "custom":
        raise UnknownAction("Custom regions have no remote scrape target — they have no scrape of their own (see uk/pipeline_custom.py).")
    remote_cmd = f"cd {REMOTE_BASE} && ./set_scrape_target.sh"
    if params.get("force"):
        remote_cmd += " --force"
    remote_cmd += f" {row['slug']}"
    return _ssh(remote_cmd)


def _build_view_scrape_target(row, params):
    # Read-only: just prints clacton.json so you can see what's currently
    # configured (master_file_name / output_directory) without having to
    # ssh in by hand to check.
    remote_cmd = f"cd {REMOTE_BASE} && cat clacton.json"
    return _ssh(remote_cmd)


def _build_pick_next_scrape_target(row, params):
    remote_cmd = f"cd {REMOTE_BASE} && ./pick_next_scrape_target.sh"
    if params.get("dry_run"):
        remote_cmd += " --dry-run"
    return _ssh(remote_cmd)


def _build_set_about_target(row, params):
    if row["type"] == "custom":
        raise UnknownAction("Custom regions have no remote About-scrape target — About-context is scraped per member constituency, not per region.")
    remote_cmd = f"cd {REMOTE_BASE} && ./set_about_target.sh"
    if params.get("force"):
        remote_cmd += " --force"
    remote_cmd += f" {row['slug']}"
    return _ssh(remote_cmd)


def _build_pick_next_about_target(row, params):
    remote_cmd = f"cd {REMOTE_BASE} && ./pick_next_about_target.sh"
    if params.get("dry_run"):
        remote_cmd += " --dry-run"
    return _ssh(remote_cmd)


def _build_run_remote_scrape(row, params):
    # Replaces the manual `ssh libby` -> script.py -> press Enter routine.
    # Deliberately does NOT set the scrape target itself — that's a
    # separate decision (set_scrape_target / pick_next_scrape_target,
    # already their own actions) from "run whatever's currently
    # configured", which is what you actually do most of the time (e.g.
    # resuming after script.py's own overnight pause, with the target
    # unchanged from before).
    #
    # Root cause of the SessionNotCreatedException, confirmed by hand:
    # settings.py hardcodes headless=False, so Chrome always opens a real
    # window and needs an actual X display — a plain ssh session (even
    # with a pty) has no DISPLAY at all. There's a persistent Xtigervnc
    # session on :2 on this device; DISPLAY=:2 is what a manual run
    # actually relies on. Confirmed directly: with DISPLAY=:2 set, Chrome
    # launches and script.py reaches its "Log in manually and press
    # Enter..." prompt, same as a manual run — no exception.
    #
    # force_tty=True is still needed on top of that: -tt allocates a real
    # pseudo-terminal so the underlying ssh command behaves like a normal
    # interactive session for the process's stdin, which the login prompt
    # below waits on.
    #
    # script.py's login prompt still needs a keypress once the browser's
    # up (the profile is already authenticated — no real credentials
    # involved); the process's stdin is left open for the whole run (see
    # server.py's /api/stdin) so you can send it yourself once you can see
    # in the log that it's actually ready, same as a real SSH session.
    remote_cmd = f"cd {REMOTE_BASE} && DISPLAY=:2 python3 script.py --params clacton.json"
    return _ssh(remote_cmd, force_tty=True)


# id -> (label, category, needs_area, builder)
# needs_area=False for actions that don't take a specific area (e.g. "pick
# next" scans the device itself for what to do next).
ACTIONS = {
    "prep":                    ("Generate + push (prep)",        "Prep",    True,  _build_prep),
    "prep_bulk":               ("Bulk prep (Pick 5)",            "Prep",    False, _build_prep_bulk),
    "push":                    ("Push",                          "Push",    True,  _build_push),
    "pull":                    ("Pull scraped groups",           "Pull",    True,  _build_pull),
    "pull_bulk":               ("Bulk pull (everything not yet pulled)", "Pull", False, _build_pull_bulk),
    "pull_about":              ("Pull About-scrape",             "Pull",    True,  _build_pull_about),
    "run_pipeline":            ("Run pipeline",                  "Process", True,  _build_run_pipeline),
    "set_scrape_target":       ("Set scrape target",             "Remote",  True,  _build_set_scrape_target),
    "view_scrape_target":      ("View current scrape target",    "Remote",  False, _build_view_scrape_target),
    "pick_next_scrape_target": ("Pick next scrape target",       "Remote",  False, _build_pick_next_scrape_target),
    "set_about_target":        ("Set About-scrape target",       "Remote",  True,  _build_set_about_target),
    "pick_next_about_target":  ("Pick next About-scrape target", "Remote",  False, _build_pick_next_about_target),
    "run_remote_scrape":       ("Run remote scrape (script.py, current target)", "Remote", False, _build_run_remote_scrape),
}


# ── Third sector (topic-based) ────────────────────────────────────────────
# Kept in a separate registry so they don't show up in the main page's area
# action list; the third-sector page lists them itself. They take
# params["topic"] (a slug from third_sector/prompts.json) instead of an area
# row. The remote actions that don't depend on a row (run_remote_scrape,
# view_scrape_target) are reused straight from ACTIONS.

def _topic(params):
    slug = params.get("topic") or ""
    if not re.fullmatch(r"[a-z0-9_]+", slug):
        raise UnknownAction("Pick a topic first")
    return slug


def _ts_generate(row, params):
    cmd = ["python3", "-m", "third_sector.generate_search", "--topic", _topic(params)]
    if params.get("terms"):
        cmd += ["--terms", params["terms"]]
    if params.get("force"):
        cmd.append("--force")
    return cmd


def _ts_consensus(row, params):
    n = max(2, min(int(params.get("n") or 5), 10))
    cmd = ["python3", "-m", "third_sector.generate_search", "--topic", _topic(params), "--consensus", str(n)]
    if params.get("min_agree"):
        cmd += ["--min-agree", str(max(1, min(int(params["min_agree"]), n)))]
    if params.get("force"):
        cmd.append("--force")
    return cmd


def _ts_baseline(row, params):
    n = str(max(2, min(int(params.get("n") or 3), 10)))
    return ["python3", "-m", "third_sector.generate_search", "--topic", _topic(params), "--baseline", n]


def _ts_push(row, params):
    return [str(REPO_ROOT / "sync_scrape.sh"), "push", "--topics", _topic(params)]


def _ts_pull(row, params):
    cmd = [str(REPO_ROOT / "sync_scrape.sh"), "pull"]
    if params.get("force"):
        cmd.append("--force")
    return cmd + ["--topics", _topic(params)]


def _ts_set_target(row, params):
    return _ssh(f"cd {REMOTE_BASE} && ./set_scrape_target.sh {_topic(params)}")


def _ts_collect(row, params):
    return ["python3", "-m", "third_sector.pipeline", "--topic", _topic(params)]


def _ts_filter(stage, mode):
    def build(row, params):
        cmd = ["python3", "-m", "third_sector.filtering", "--topic", _topic(params), "--stage", str(stage), "--mode", mode]
        if params.get("limit"):
            cmd += ["--limit", str(max(1, int(params["limit"])))]
        if mode == "new" and params.get("note"):
            cmd += ["--note", params["note"]]
        return cmd
    return build


TS_ACTIONS = {
    "ts_generate":   ("Generate search terms", "Prep",    False, _ts_generate),
    "ts_consensus":  ("Generate (consensus)",  "Prep",    False, _ts_consensus),
    "ts_baseline":   ("Noise baseline",        "Prep",    False, _ts_baseline),
    "ts_push":       ("Push to libby",         "Push",    False, _ts_push),
    "ts_set_target": ("Set scrape target",     "Remote",  False, _ts_set_target),
    "ts_pull":       ("Pull scraped groups",   "Pull",    False, _ts_pull),
    "ts_collect":    ("Collect groups (no AI)", "Process", False, _ts_collect),
    "ts_s1_new":      ("Stage 1 — NEW version",       "Process", False, _ts_filter(1, "new")),
    "ts_s1_continue": ("Stage 1 — continue latest",   "Process", False, _ts_filter(1, "continue")),
    "ts_s2_new":      ("Stage 2 — NEW version",       "Process", False, _ts_filter(2, "new")),
    "ts_s2_continue": ("Stage 2 — continue latest",   "Process", False, _ts_filter(2, "continue")),
    "ts_export":      ("Export final list → Clacton inputs/", "Export", False,
                       lambda row, params: ["python3", "-m", "third_sector.export", "--topic", _topic(params)]),
    "ts_promote":     ("Promote → Clacton groups/third_sector/", "Export", False,
                       lambda row, params: ["python3", "-m", "third_sector.export", "--topic", _topic(params), "--promote"]),
}


def build_command(action_id: str, row: dict | None, params: dict) -> list[str]:
    if action_id in TS_ACTIONS:
        return TS_ACTIONS[action_id][3](row, params)
    if action_id not in ACTIONS:
        raise UnknownAction(f"Unknown action: {action_id}")
    _, _, needs_area, builder = ACTIONS[action_id]
    if needs_area and row is None:
        raise UnknownAction(f"{action_id} requires an area")
    return builder(row, params)

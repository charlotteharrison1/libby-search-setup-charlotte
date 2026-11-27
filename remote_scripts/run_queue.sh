#!/usr/bin/env bash
# Lives on the libby device at /home/pub/libby_download/run_queue.sh.
# (Source of truth is kept here in the repo — re-deploy after editing:
#   scp remote_scripts/run_queue.sh libby:/home/pub/libby_download/)
#
# Unattended scrape loop over queue.txt (see pick_next_scrape_target.sh's
# queue mode): pick next -> script.py -> check -> random 10-40 min gap -> repeat.
# One line per event in queue_progress.log (the tracker site reads it);
# script.py's own output goes to queue_logs/<slug>.log.
#
# Stops by itself (no .done written) when a seat looks like a logout or
# checkpoint: every search returned zero groups. Also stops after 3 failed
# attempts at the same seat. Fix the login over VNC (:2), then restart:
#   cd /home/pub/libby_download && nohup ./run_queue.sh >/dev/null 2>&1 &
# Stop it:  pkill -f run_queue.sh; pkill -f "script.py --params clacton.json"

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"
LOG="$HERE/queue_progress.log"
mkdir -p "$HERE/queue_logs"

log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

# Quiet hours that differ every day: no new seat after a random 20:00-21:30,
# wake at a random 07:30-09:00 (minutes since midnight; +0-59 s jitter on
# sleep). A seat takes 10-25 min, so it normally ends before script.py's own
# fixed 22:00 stop — that stays only as a backstop.
STOP_AT=$((1200 + RANDOM % 91)); WAKE_AT=$((450 + RANDOM % 91))
wait_for_daytime() {
    local now secs
    now=$(( 10#$(date +%H) * 60 + 10#$(date +%M) ))
    if (( now >= STOP_AT )); then
        WAKE_AT=$((450 + RANDOM % 91)); STOP_AT=$((1200 + RANDOM % 91))   # tomorrow's window
        secs=$(( (1440 - now + WAKE_AT) * 60 + RANDOM % 60 ))
    elif (( now < WAKE_AT )); then
        secs=$(( (WAKE_AT - now) * 60 + RANDOM % 60 ))
    else
        return
    fi
    log "QUIET — waking at $(printf '%02d:%02d' $((WAKE_AT / 60)) $((WAKE_AT % 60))), next stop after $(printf '%02d:%02d' $((STOP_AT / 60)) $((STOP_AT % 60)))"
    sleep "$secs"
}

log "LOOP started (pid $$)"
last_slug=""; fails=0
while true; do
    wait_for_daytime

    out="$(./pick_next_scrape_target.sh 2>&1)"; rc=$?
    case $rc in
        0) ;;
        3) log "WAIT ${out#Next in queue: } — retry in 10 min"; sleep 600; continue ;;
        4) log "FINISHED queue"; exit 0 ;;
        *) log "STOP pick_next failed ($rc): $(echo "$out" | tail -1)"; exit 1 ;;
    esac
    slug="$(sed -n 's/^Next: //p' <<<"$out")"
    data="constituencies/$slug/data/${slug}_search_targets.csv"

    # Never two Chromes on one profile (e.g. a manual run from the control centre).
    if pgrep -f "script.py --params" >/dev/null; then
        log "WAIT another script.py is running — retry in 5 min"; sleep 300; continue
    fi

    seatlog="queue_logs/$slug.log"; touch "$seatlog"
    offset=$(( $(wc -c < "$seatlog") + 1 ))
    log "START $slug"
    echo | DISPLAY=:2 python3 script.py --params clacton.json >> "$seatlog" 2>&1
    rc=$?

    # Facebook block / error pages this run (script.py's page_loaded_ok markers).
    # It skips its sleep on those, so stop at once rather than retry into a block.
    if tail -c +"$offset" "$seatlog" | grep -q "Page did not seem to load ok"; then
        log "STOP $slug: Facebook returned a block/error page — check the account over VNC (:2) before restarting"
        exit 2
    fi

    # searches / not-yet-processed / found groups / longest run of empty searches.
    # A real search is empty 0.6% of the time and never twice running, so 3+
    # empty in a row = checkpoint or silent block: those rows go back to
    # unprocessed (retried on restart) and the loop stops.
    read -r total todo hits streak < <(python3 - "$data" <<'PY' 2>/dev/null || echo "0 0 0 0"
import sys, pandas as pd
path = sys.argv[1]
d = pd.read_csv(path)
real = d.search_string.apply(lambda s: isinstance(s, str))
done = d.processed.astype(str).str.lower().eq("true")
empty = real & done & d.groups.isna()
runs, run, best = [], [], 0
for i in d.index:
    if empty[i]: run.append(i)
    else:
        if len(run) >= 3: runs += run
        run = []
    best = max(best, len(run))
if len(run) >= 3: runs += run
if runs:
    d.loc[runs, "processed"] = False
    d.to_csv(path, index=False)
print(int(real.sum()), int((real & ~d.processed.astype(str).str.lower().eq("true")).sum()), int((real & d.groups.notna()).sum()), best)
PY
)

    if (( streak >= 3 )); then
        log "STOP $slug: $streak empty searches in a row — likely checkpoint/block; check the account over VNC (:2), those searches will be retried"
        exit 2
    fi
    if (( rc == 0 && total > 0 && todo == 0 )); then
        touch "constituencies/$slug/data/.done"
        log "DONE $slug searches=$total with_groups=$hits"
        fails=0
    else
        [[ "$slug" == "$last_slug" ]] && fails=$((fails + 1)) || fails=1
        log "FAIL $slug (exit $rc, $todo of $total searches unfinished) — attempt $fails"
        (( fails >= 3 )) && { log "STOP $slug failed 3 times"; exit 1; }
    fi
    last_slug="$slug"

    gap=$(( 600 + RANDOM % 1801 ))   # 10-40 min between seats
    log "GAP $((gap / 60)) min"
    sleep "$gap"
done

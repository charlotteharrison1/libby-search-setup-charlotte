#!/usr/bin/env bash
# Memory watch for the one-off scrape: is libby's 2 GB RAM why Chrome freezes?
# Every 15 s while Chrome is running, appends to queue_logs/mem_watch.log:
#   time  avail_MB  chrome_MB  chrome_max_MB  chrome_procs  psi_some_avg10  psi_full_avg10  psi_full_total_ms
# (psi = kernel memory pressure: % of time tasks stalled waiting for memory.)
# Compare the minutes before a FAIL in queue_progress.log with normal seats.
#
# Start:  cd /home/pub/libby_download && nohup ./mem_watch.sh >/dev/null 2>&1 </dev/null &
# Stop:   pkill -f mem_watch.sh
cd "$(dirname "$0")"
OUT=queue_logs/mem_watch.log
[[ -s $OUT ]] || echo "time avail_MB chrome_MB chrome_max_MB chrome_procs psi_some_avg10 psi_full_avg10 psi_full_total_ms" > $OUT
while true; do
    if pgrep -x chrome >/dev/null; then
        avail=$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)
        chrome=$(ps -C chrome -o rss= | awk '{s+=$1; if($1>m)m=$1} END{printf "%d %d %d", s/1024, m/1024, NR}')
        psi=$(awk '/^some/{split($2,a,"=")} /^full/{split($2,b,"=");split($5,t,"=")} END{printf "%s %s %d", a[2], b[2], t[2]/1000}' /proc/pressure/memory)
        echo "$(date -u '+%F %T') $avail $chrome $psi" >> $OUT
    fi
    sleep 15
done

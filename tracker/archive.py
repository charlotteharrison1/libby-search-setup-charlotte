#!/usr/bin/env python3
"""Archive the one-off Labour-seat scrape to gs://cl-fb-ingest/libby/dec2026/,
so the results outlive this repo, libby and the Macs.

    index.csv                   every seat: rank, majority, status, accepted/rejected counts
    <slug>/groups.csv           every group considered for the seat (group_log rows)
    <slug>/accepted.csv         just the accepted ones (the final list)
    <slug>/search_targets.csv   the searches that were run
    <slug>/scraped.csv          raw Facebook search results

Uploads only new or changed files (compared by MD5 with what's already there).
Files are copied byte for byte (surrogateescape), so mangled emoji in group
names survive. Nothing reads libby/ in this bucket — the political classifier
and Clacton only read raw/ and classification/.

Credentials: Clacton's second-stream service account (CL_GCS_CONFIG, default
Clacton-etc/cl_gcs_config.json). Run after tracker/build.py (reads site/data.json).

    python3 tracker/archive.py
"""

import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path

from google.cloud import storage
from google.oauth2 import service_account

ROOT = Path(__file__).resolve().parent.parent
BUCKET, PREFIX = "cl-fb-ingest", "libby/dec2026/"
CONFIG = Path(os.environ.get("CL_GCS_CONFIG", "/Users/charlotte/vs_code/Clacton-etc/cl_gcs_config.json"))
GROUP_LOG = ROOT / "uk/output/group_log.csv"
ENC = {"encoding": "utf-8", "errors": "surrogateescape"}


def csv_bytes(header, rows):
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode(**ENC)


def main():
    data = json.loads((ROOT / "tracker/site/data.json").read_text(encoding="utf-8"))
    seats = {s["name"]: s for s in data["seats"]}

    with open(GROUP_LOG, newline="", **ENC) as f:
        reader = csv.reader(f)
        header = next(reader)
        area_type, area_name, accepted = (header.index(c) for c in ("area_type", "area_name", "accepted"))
        by_seat = {}
        for row in reader:
            if row[area_type] == "constituency" and row[area_name] in seats:
                by_seat.setdefault(row[area_name], []).append(row)

    files = {"index.csv": csv_bytes(
        ["rank", "name", "slug", "majority", "status", "last_event_at", "accepted", "rejected"],
        [[s["rank"], s["name"], s["slug"], s["majority"], s["status"], s["at"],
          s.get("accepted", ""), s.get("rejected", "")] for s in data["seats"]])}
    for name, rows in by_seat.items():
        slug = seats[name]["slug"]
        files[f"{slug}/groups.csv"] = csv_bytes(header, rows)
        files[f"{slug}/accepted.csv"] = csv_bytes(header, [r for r in rows if r[accepted] == "Y"])
        for key, path in (("search_targets.csv", ROOT / f"uk/data/search_targets/{slug}_search_targets.csv"),
                          ("scraped.csv", ROOT / f"uk/data/scraped/{slug}_search_targets.csv")):
            if path.exists():
                files[f"{slug}/{key}"] = path.read_bytes()

    cfg = json.loads(CONFIG.read_text())
    client = storage.Client(project=cfg["project_id"],
                            credentials=service_account.Credentials.from_service_account_info(cfg))
    bucket = client.bucket(BUCKET)
    existing = {b.name: b.md5_hash for b in client.list_blobs(BUCKET, prefix=PREFIX)}

    uploaded = 0
    for rel, body in files.items():
        name = PREFIX + rel
        if existing.get(name) == base64.b64encode(hashlib.md5(body).digest()).decode():
            continue
        bucket.blob(name).upload_from_string(body, content_type="text/csv")
        uploaded += 1
    print(f"archive gs://{BUCKET}/{PREFIX}: {len(by_seat)} processed seats, "
          f"{uploaded} of {len(files)} files uploaded (rest unchanged)")


if __name__ == "__main__":
    main()

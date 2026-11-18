#!/usr/bin/env python3
"""Export a topic's final list (group-log rows with accepted == "Y") as
groups_<topic-name>.csv in the Clacton-etc inputs/ staging folder.
--promote moves that staged file into Clacton-etc/groups/third_sector/, which
data_collection.py reads from (billable Data365 calls) and uploads under the
third_sector bucket paths, separate from constituencies.

    python -m third_sector.export --topic uk_environmental_groups
    python -m third_sector.export --topic uk_environmental_groups --promote
"""

import argparse
import shutil
import sys

import pandas as pd

from third_sector import config
from third_sector.settings import GROUP_LOG_PATH
from uk.settings import CLACTON_GROUPS_DIR, CLACTON_INPUTS_DIR


def area_name(slug: str) -> str:
    """Topic name with spaces hyphenated: 'UK environmental groups' -> 'UK-environmental-groups'."""
    return "-".join(config.get_topic(slug)["name"].split())


def export(slug: str) -> None:
    name = config.get_topic(slug)["name"]
    if not GROUP_LOG_PATH.exists():
        sys.exit(f"No group log at {GROUP_LOG_PATH}. Run 'Collect groups' and the AI filter first.")
    log = pd.read_csv(GROUP_LOG_PATH, dtype=str, encoding="utf-8", encoding_errors="surrogatepass").fillna("")
    topic_rows = log[log["area_name"] == name]
    final = topic_rows[topic_rows["accepted"] == "Y"]
    if final.empty:
        sys.exit(f"No accepted groups for '{name}' ({len(topic_rows)} in the log). Run the AI filter first.")
    CLACTON_INPUTS_DIR.mkdir(parents=True, exist_ok=True)
    out = CLACTON_INPUTS_DIR / f"groups_{area_name(slug)}.csv"
    final.rename(columns={"group": "name", "group_url": "url"})[["name", "url", "members", "posts_a_month"]].to_csv(
        out, index=False, encoding="utf-8", errors="surrogatepass")
    print(f"{len(final)} accepted of {len(topic_rows)} groups → {out}")


def promote(slug: str) -> None:
    name = area_name(slug)
    src = CLACTON_INPUTS_DIR / f"groups_{name}.csv"
    if not src.exists():
        sys.exit(f"Nothing staged at {src}. Export first.")
    dst_dir = CLACTON_GROUPS_DIR / "third_sector"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    if dst.exists():
        print(f"Replacing existing {dst}")
    shutil.move(src, dst)
    print(f"Promoted → {dst} (data_collection.py will pick it up as area '{name}')")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--topic", required=True)
    p.add_argument("--promote", action="store_true", help="Move the staged file from inputs/ into groups/third_sector/")
    a = p.parse_args()
    (promote if a.promote else export)(a.topic)


if __name__ == "__main__":
    main()

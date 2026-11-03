"""Third-sector (topic-based) pipeline paths. Mirrors uk/settings.py's layout,
but keyed by topic ("UK environmental groups") instead of geography."""

from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent

DATA_DIR = _THIS_DIR / "data"
SEARCH_TARGETS_DIR = DATA_DIR / "search_targets"
SCRAPED_DIR = DATA_DIR / "scraped"
VERDICTS_DIR = DATA_DIR / "verdicts"      # filter verdicts + prompt versions, per topic
ABOUT_DIR = DATA_DIR / "about_pages"      # optional <slug>_about.csv (same shape uk/about_context.py reads)
POSTS_DIR = DATA_DIR / "posts"            # <slug>_posts.csv: url, posts — written by a future post sampler
OUTPUT_DIR = _THIS_DIR / "output"
GROUP_LOG_PATH = OUTPUT_DIR / "group_log.csv"

# Committed (not under data/ or output/): topics + prompts are source you edit.
PROMPTS_PATH = _THIS_DIR / "prompts.json"

for _d in (SEARCH_TARGETS_DIR, SCRAPED_DIR, OUTPUT_DIR, VERDICTS_DIR, ABOUT_DIR, POSTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

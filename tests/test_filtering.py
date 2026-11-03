import pandas as pd
import pytest

from third_sector import filtering

TOPIC = {"name": "T", "description": "d"}


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Everything on tmp paths with a fake LLM — never touches real data or the API."""
    for name in ("VERDICTS_DIR", "OUTPUT_DIR", "POSTS_DIR", "ABOUT_DIR"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(filtering, name, tmp_path / name)
    pd.DataFrame({"url": [f"https://f/{i}/" for i in range(4)], "name": list("abcd"), "found_by": "x",
                  "member_count": [4, 3, 2, 1], "posts_per_day": None}).to_csv(tmp_path / "OUTPUT_DIR" / "raw_t.csv", index=False)
    state = {"prompt": "Topic {topic}: {group_name}", "reply": "Yes"}
    monkeypatch.setattr(filtering.config, "get_topic", lambda slug: TOPIC)
    monkeypatch.setattr(filtering.config, "prompt_for", lambda topic, name: state["prompt"])
    monkeypatch.setattr(filtering, "upsert_group_log", lambda *a: None)

    def fake_llm(df, get_prompt, col, model):
        df = df.copy()
        df[col] = [state["reply"](r) if callable(state["reply"]) else state["reply"] for _, r in df.iterrows()]
        return df
    monkeypatch.setattr(filtering.ai, "iterate_df_rows", fake_llm)
    return state


def test_new_then_continue_skips_done(sandbox):
    filtering.run("t", 1, "new", limit=2)
    assert len(filtering.verdicts("t", 1, 1)) == 2
    filtering.run("t", 1, "continue")
    assert len(filtering.verdicts("t", 1, 1)) == 4  # only the 2 missing were judged
    assert len(filtering.all_verdicts("t")) == 4


def test_continue_refuses_after_prompt_change(sandbox):
    filtering.run("t", 1, "new")
    sandbox["prompt"] = "Edited {topic}: {group_name}"
    with pytest.raises(SystemExit):
        filtering.run("t", 1, "continue")
    filtering.run("t", 1, "new")  # explicit new version is fine
    assert [v["version"] for v in filtering.versions("t", 1)] == [1, 2]


def test_compare_flips_and_unparseable_left_undone(sandbox):
    filtering.run("t", 1, "new")
    sandbox["prompt"] = "Edited {topic}: {group_name}"
    sandbox["reply"] = lambda r: "No." if r["name"] == "a" else ("???" if r["name"] == "b" else "Yes")
    filtering.run("t", 1, "new")
    c = filtering.compare("t", 1, 1, 2)
    assert c["overlap"] == 3 and c["only_a"] == 1  # "b" was unparseable in v2, so not recorded
    assert [f["name"] for f in c["flips"]] == ["a"] and not c["same_prompt"]

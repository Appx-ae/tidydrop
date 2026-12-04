# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""The Rule builder: reading, saving and testing rules from the Settings window."""
import yaml

from tidydrop.config import DEFAULT_RULES_YAML, load_config, replace_rules
from tidydrop.settings_web import SettingsApi


def _head(text: str) -> str:
    return text[:text.index("\nrules:")]


def test_get_rules_reads_the_file(env):
    r = SettingsApi(env.config_dir).get_rules()
    assert r["ok"] and not r["error"]
    assert [x["name"] for x in r["rules"]] == ["Screenshots", "Invoices and receipts", "WeTransfer", "Acme"]
    assert "Documents" in r["categories"] and "Other" in r["categories"]
    assert r["commentLines"] == 6  # the commented example inside the list


def test_save_rules_keeps_everything_above_the_list(env):
    api = SettingsApi(env.config_dir)
    before = (env.config_dir / "rules.yaml").read_text(encoding="utf-8")
    got = api.get_rules()
    rules = got["rules"]
    rules[0], rules[1] = rules[1], rules[0]
    rules.append({"name": "Big videos: keep", "when": {"category": ["Videos"], "min_size_mb": 500},
                  "move_to": "Videos/Big", "rename": False, "expire_days": 30})
    r = api.save_rules(rules, got["version"])
    assert r["ok"], r
    after = (env.config_dir / "rules.yaml").read_text(encoding="utf-8")
    assert _head(after) == _head(before)  # comments, categories and settings untouched
    assert (env.config_dir / "rules.yaml.bak").read_text(encoding="utf-8") == before
    cfg = load_config(env.config_dir)
    assert [x.name for x in cfg.rules] == ["Invoices and receipts", "Screenshots", "WeTransfer", "Acme",
                                           "Big videos: keep"]
    big = cfg.rules[-1]
    assert big.when == {"category": "Videos", "min_size_mb": 500} and big.rename is False and big.expire_days == 30


def test_save_rules_refuses_mistakes_and_outside_changes(env):
    api = SettingsApi(env.config_dir)
    got = api.get_rules()
    before = (env.config_dir / "rules.yaml").read_text(encoding="utf-8")
    bad = api.save_rules([{"name": "Broken", "when": {"name_matches": "(unclosed"}}], got["version"])
    assert not bad["ok"] and "name_matches" in bad["error"]
    assert (env.config_dir / "rules.yaml").read_text(encoding="utf-8") == before

    (env.config_dir / "rules.yaml").write_text(before + "\n", encoding="utf-8")  # edited by hand meanwhile
    stale = api.save_rules(got["rules"], got["version"])
    assert not stale["ok"] and "changed outside" in stale["error"]


def test_replace_rules_without_a_list_and_before_another_key():
    assert yaml.safe_load(replace_rules("a: 1\n", [{"name": "X", "when": {}}]))["rules"][0]["name"] == "X"
    text = "rules:\n  - name: Old\n\n# about b\nb: [1]\n"
    out = replace_rules(text, [])
    assert out == "rules: []\n\n# about b\nb: [1]\n"
    data = yaml.safe_load(DEFAULT_RULES_YAML)
    assert yaml.safe_load(replace_rules(DEFAULT_RULES_YAML, data["rules"])) == data


def test_test_rules_explains_the_winner(env):
    env.settings()
    api = SettingsApi(env.config_dir)
    rules = api.get_rules()["rules"]
    shot = env.write("Screenshot 2026-01-02.png", b"x")
    r = api.test_rules(str(shot), rules)
    assert r["ok"] and r["winner"] == 0 and r["matches"][1:] == [False, False, False]
    assert r["reasons"] == ["the category is Images", "the name matches the pattern"]
    assert r["folder"].endswith("Images/Screenshots")

    note = env.write("acme notes.txt", "hello from acme")
    r = api.test_rules(str(note), rules)
    assert r["winner"] == 3 and r["reasons"] == ["it mentions “acme”"]

    other = env.write("plain.txt", "nothing here")
    r = api.test_rules(str(other), rules)
    assert r["winner"] is None and r["folder"].endswith("Documents")

    # unsaved rules on screen are what gets tested
    r = api.test_rules(str(other), [{"name": "Text", "when": {"extensions": ["txt"]}, "move_to": "T"}])
    assert r["winner"] == 0 and r["reasons"] == ["the file type is txt"] and r["folder"].endswith("/T")
    assert not api.test_rules(str(env.downloads / "gone.txt"))["ok"]

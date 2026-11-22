"""After a verified fix, the proposed cleanup that deletes the bad variant's code (Piranha-style)."""
import ast

from faultline import cleanup

SHOP = '''import os


class Old:
    def charge(self):
        return 1


class New:
    """The buggy one."""

    def charge(self):
        return 2


CLIENTS = {"v1": Old(), "v2": New()}


def pick(flag):
    return CLIENTS[flag.value]
'''


def test_the_variants_entry_and_the_class_only_it_used_are_removed():
    new, notes = cleanup.remove_variant(SHOP, "v2")
    assert 'CLIENTS = {"v1": Old()}' in new and "class New" not in new and "class Old" in new
    assert notes == ["line 16: the 'v2' entry", "line 9: class New, now unused"]
    ast.parse(new)


def test_an_if_on_the_variant_keeps_its_else_branch():
    src = '''def checkout(flow):
    if flow == "v2":
        return fast()
    else:
        total = slow()
        return total


def fast():
    return 0


def slow():
    return 1
'''
    new, notes = cleanup.remove_variant(src, "v2")
    assert new.startswith('def checkout(flow):\n    total = slow()\n    return total\n')
    assert "def fast" not in new and "def slow" in new and len(notes) == 2
    ast.parse(new)
    only_if = 'x = 1\nif mode == "v2":\n    x = 2\nprint(x)\n'
    assert cleanup.remove_variant(only_if, "v2")[0] == "x = 1\nprint(x)\n"


def test_the_last_entry_takes_the_comma_before_it():
    assert cleanup.remove_variant('C = {"v1": 1, "v2": 2}\n', "v2")[0] == 'C = {"v1": 1}\n'
    assert cleanup.remove_variant('C = {"v2": 2}\n', "v2")[0] == 'C = {}\n'


def test_the_plan_reads_only_files_that_mention_the_flag(tmp_path):
    (tmp_path / "pay.py").write_text('flag = get("new_payment_flow")\n' + SHOP)
    (tmp_path / "other.py").write_text('C = {"v2": 1}\n')
    (tmp_path / "broken.py").write_text('get("new_payment_flow")\ndef (:\n')
    p = cleanup.plan("new_payment_flow", "v2", tmp_path)
    assert [f["path"] for f in p["files"]] == ["pay.py"] and p["files"][0]["reads_flag_at"] == [1]
    assert p["diff"].startswith("--- a/pay.py\n+++ b/pay.py") and "-class New:" in p["diff"]
    assert p["skipped"][0].startswith("broken.py: can't parse")
    assert cleanup.plan("new_payment_flow", "v2", None)["files"] == []


def test_a_cleanup_is_kept_with_its_incident_once(fresh, tmp_path, monkeypatch):
    (tmp_path / "pay.py").write_text('flag = get("profile_v2_reads")\nC = {"on": 1, "off": 0}\n')
    monkeypatch.setenv("FLAGSMITH_CODE_DIR", str(tmp_path))
    first = cleanup.propose(fresh, "INC-302", "users", "profile_v2_reads", "on", "identity")
    assert first["created"] and cleanup.propose(fresh, "INC-302", "users", "profile_v2_reads", "on")["created"] is False
    [kept] = cleanup.for_incident(fresh, "INC-302")
    assert kept["files"] == ["pay.py: line 2: the 'on' entry"] and '+C = {"off": 0}' in kept["diff"]
    assert kept["flagsmith_step"].startswith("in Flagsmith, remove the variant 'on' from profile_v2_reads")

"""R64: an unrelated operation does not wipe an "Unfinished" mark."""
from affinity_manager import prefixstate, registry


def row(reg):
    entry = reg.by_name("P")
    assert entry is not None
    return entry


def reg_with(tmp_path):
    reg = registry.Registry(tmp_path / "prefixes.json")
    (tmp_path / "P").mkdir()
    reg.add("P", tmp_path / "P")
    reg.set_working("P", "Change Wine", log_offset=40)
    prefixstate.recover_interrupted(reg.entries)        # the manager died
    reg.save()
    return reg


def test_a_backup_after_an_interrupted_change_wine_leaves_it_unfinished(tmp_path):
    reg = reg_with(tmp_path)
    reg.set_working("P", "Backup", log_offset=90)
    reg.clear_state("P")
    entry = row(registry.Registry(tmp_path / "prefixes.json"))
    assert entry["state"] == "incomplete" and entry["operation"] == "Change Wine"
    assert entry["log_offset"] == 40 and "unfinished" not in entry


def test_running_the_same_operation_to_the_end_clears_it(tmp_path):
    reg = reg_with(tmp_path)
    reg.set_working("P", "Change Wine")
    reg.clear_state("P")
    entry = row(reg)
    assert "state" not in entry and "unfinished" not in entry


def test_a_crash_in_the_second_operation_keeps_the_first_for_later(tmp_path):
    reg = reg_with(tmp_path)
    reg.set_working("P", "Backup")
    prefixstate.recover_interrupted(reg.entries)
    assert row(reg)["operation"] == "Backup"
    reg.set_working("P", "Backup")
    reg.clear_state("P")
    assert row(reg)["operation"] == "Change Wine"

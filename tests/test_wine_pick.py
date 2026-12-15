"""R42: with no Wine link, the launch and the state panel pick the same build,
the newest by version (Joshua, 2026-12-15: "The installed/linked wine version
should be consonant in every case")."""
from affinity_manager import commands, maintenance, probe


def make(prefix, *names):
    for name in names:
        wine = prefix / name / "bin" / "wine"
        wine.parent.mkdir(parents=True)
        wine.write_text("")


def test_newest_by_version_not_by_spelling():
    names = ["ElementalWarrior-wine-11.9", "ElementalWarrior-wine-11.22", "11.22-r4", "11.22-r10",
             "12.0-rc1-r5", "12.0-rc2-r1", "ElementalWarrior-wine-11.16.stock-2026-09-08"]
    assert max(names, key=probe.build_rank) == "12.0-rc2-r1"
    assert max(["12.0-rc2-r1", "12.0"], key=probe.build_rank) == "12.0"
    assert max(["11.22-r4", "11.22-r10"], key=probe.build_rank) == "11.22-r10"
    assert max(["ElementalWarrior-wine-11.16.stock-2026-09-08", "ElementalWarrior-wine-11.16"],
               key=probe.build_rank) == "ElementalWarrior-wine-11.16"


def test_launch_and_state_agree_without_a_link(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "running_pids", lambda _p: [])
    make(tmp_path, "ElementalWarrior-wine-11.9", "ElementalWarrior-wine-11.22")
    name, wine = commands.launch_wine(tmp_path)
    assert name == "ElementalWarrior-wine-11.22"
    assert wine == tmp_path / name / "bin" / "wine"
    assert probe.active_wine(tmp_path) == name


def test_a_repaired_link_points_where_they_do(tmp_path):
    make(tmp_path, "ElementalWarrior-wine-11.9", "ElementalWarrior-wine-11.22")
    assert maintenance.fix_wine_symlink(tmp_path) == commands.launch_wine(tmp_path)[0]

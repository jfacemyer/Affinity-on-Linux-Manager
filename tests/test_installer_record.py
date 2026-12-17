"""Windows Installer's record of Affinity, carried by a Program-level backup
and put back by Undo update (R89), and what Undo update keeps (R91).

The registry here is modeled on what Serif's 3.3.3 and 3.3.4 setups wrote in
a clone (2026-12-17): each release is a product of its own under one upgrade
code, with its keys, its values in shared keys, a cached package and an icon
folder in C:\\windows\\Installer.
"""
import getpass
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager import backups, installrecord, probe, regfile, snapshots
from tests.test_backups import world  # noqa: F401 -- the fixture

OLD = "{FB0E36A2-C55C-4A91-886A-B7688D535781}"      # 3.3.3.5004
NEW = "{A7E94A77-9734-4A4D-8BC0-83994CB18B85}"      # 3.3.4.5118
UPGRADE = "4B9A5E2915D9BE546A8C583C0A04992B"
SHARED = "70FA191B4DD00D45E8DB0F9D3F0EF65C"         # Affinity.exe's component, in both
OLD_ONLY = "10967AE2BB5625D42B4A2FDA7B3BB481"
NEW_ONLY = "0BD90059143BDC94C884698081070530"
VC = "2A63E0BFC55C19A488A67B86D8357599"             # another product's value in SHARED
MSI = r"Software\\Microsoft\\Windows\\CurrentVersion\\Installer"
DATA = MSI + r"\\UserData\\S-1-5-18"


def product(guid, version, msi, component, data_version):
    p = installrecord.packed(guid)
    return rf'''[Software\\Classes\\Installer\\Features\\{p}] 1
"Common"="x"

[Software\\Classes\\Installer\\Products\\{p}] 1
#time=1
"PackageCode"="B5F61EC49DBD14745AD188A46F491771"
"ProductIcon"="C:\\windows\\Installer\\{guid}\\MyARPIcon"
"ProductName"="Affinity"
"Version"=dword:{data_version}

[Software\\Classes\\Installer\\Products\\{p}\\SourceList] 1
"PackageName"="Affinity.msi"

[{DATA}\\Components\\{component}] 1
"{p}"="C:\\Program Files\\Affinity\\Common\\x.dll"

[{DATA}\\Products\\{p}\\Features] 1
"Common"="y"

[{DATA}\\Products\\{p}\\InstallProperties] 1
"DisplayName"="Affinity"
"DisplayVersion"="{version}"
"LocalPackage"="C:\\windows\\Installer\\{msi}"

[Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{guid}] 1
"DisplayName"="Affinity"
"DisplayVersion"="{version}"
"UninstallString"=str(2):"MsiExec.exe /I{guid}"

'''


def registry(guid, version, msi, component, data_version, extra=""):
    p = installrecord.packed(guid)
    return ("WINE REGISTRY Version 2\n;; All keys relative to \\\\Machine\n\n#arch=win64\n\n"
            + rf'''[Software\\Classes\\Installer\\UpgradeCodes\\{UPGRADE}] 1
"{p}"=""

[{MSI}\\UpgradeCodes\\{UPGRADE}] 1
"{p}"=""

[{DATA}\\Components\\{SHARED}] 1
"{VC}"="C:\\windows\\system32\\vcruntime140.dll"
"{p}"="C:\\Program Files\\Affinity\\Affinity\\Affinity.exe"

[Software\\Serif\\Affinity\\Affinity] 1
"Affinity Install Path"="C:\\Program Files\\Affinity\\Affinity\\"

'''
            + product(guid, version, msi, component, data_version) + extra)


def entries(text, key) -> dict:
    found = text.find(key)
    assert found is not None, key
    return found.entries()


def exe(version: str) -> bytes:
    return b"MZ" + ("ProductVersion\0" + version + "\0").encode("utf-16-le") + b"x" * 64


@pytest.fixture
def affinity(world):  # noqa: F811
    """world's prefix with Affinity 3.3.3 installed by Serif's setup, and
    settings to snapshot."""
    pfx = world.prefix
    app = pfx / "drive_c" / "Program Files" / "Affinity" / "Affinity"
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_bytes(exe("3.3.3.5004"))
    (pfx / "system.reg").write_text(registry(OLD, "3.3.3.5004", "7d61.msi", OLD_ONLY, "03030003"),
                                    encoding="latin-1")
    inst = pfx / "drive_c" / "windows" / "Installer"
    (inst / OLD).mkdir(parents=True)
    (inst / OLD / "MyARPIcon").write_bytes(b"old icon")
    (inst / "7d61.msi").write_bytes(b"the 3.3.3 package")
    (inst / "e300.msi").write_bytes(b"the VC++ runtime's package")
    roaming = pfx / "drive_c" / "users" / getpass.getuser() / "AppData" / "Roaming" / "Affinity"
    (roaming / "Affinity" / "3.0" / "Settings").mkdir(parents=True)
    (roaming / "Affinity" / "3.0" / "Settings" / "Prefs.xml").write_text("3.3.3 prefs")
    (roaming / "Common" / "3.0" / "user").mkdir(parents=True)
    (roaming / "Common" / "3.0" / "user" / "presets.dat").write_text("3.3.3 presets")
    world.app, world.inst, world.roaming = app, inst, roaming
    return world


def program_backup(w):
    return backups.create(backups.plan_backup("Work", w.prefix, w.location,
                                              label="before update to 3.3.4.5118",
                                              level=backups.LEVEL_PROGRAM))


WINE_CHANGE = r'''[Software\\Wine\\Drivers] 2
"Graphics"="x11"

'''


def update(w):
    """What Serif's 3.3.4 setup did, plus a Wine change made afterwards."""
    (w.app / "Affinity.exe").write_bytes(exe("3.3.4.5118"))
    (w.prefix / "system.reg").write_text(
        registry(NEW, "3.3.4.5118", "1e26.msi", NEW_ONLY, "03030004", WINE_CHANGE),
        encoding="latin-1")
    (w.inst / "7d61.msi").unlink()
    (w.inst / OLD / "MyARPIcon").unlink()
    (w.inst / OLD).rmdir()
    (w.inst / NEW).mkdir()
    (w.inst / NEW / "MyARPIcon").write_bytes(b"new icon")
    (w.inst / "1e26.msi").write_bytes(b"the 3.3.4 package")
    (w.roaming / "Affinity" / "3.0" / "Settings" / "Prefs.xml").write_text("3.3.4 prefs")
    (w.roaming / "Common" / "3.0" / "user" / "presets.dat").write_text("3.3.4 presets")


def test_packed_codes_are_windows_installers():
    assert installrecord.packed(OLD) == "2A63E0BFC55C19A488A67B86D8357518"
    assert installrecord.unpacked("2A63E0BFC55C19A488A67B86D8357518") == OLD
    with pytest.raises(ValueError):
        installrecord.packed("not a guid")


def test_a_registry_file_round_trips_through_its_sections(tmp_path):
    reg = tmp_path / "system.reg"
    text = registry(OLD, "3.3.3.5004", "7d61.msi", OLD_ONLY, "03030003").rstrip("\n") + "\n"
    reg.write_text(text, encoding="latin-1")
    regfile.read_text(reg).write(reg)
    assert reg.read_text(encoding="latin-1") == text


def test_undo_puts_windows_installers_record_back(affinity):
    """R89: after Undo the record matched the newer release, and Serif's
    setup offered Repair or Uninstall instead of Update."""
    w = affinity
    before = regfile.read_text(w.prefix / "system.reg")
    made = program_backup(w)
    assert backups.verify(made) == []
    update(w)
    assert installrecord.registered_versions(w.prefix) == ["3.3.4.5118"]

    notes = backups.restore(backups.plan_restore(made, target=w.prefix), discard_replaced=True)
    assert probe.affinity_version(w.prefix) == "3.3.3.5004"
    assert installrecord.registered_versions(w.prefix) == ["3.3.3.5004"]
    after = regfile.read_text(w.prefix / "system.reg")
    old, new = installrecord.packed(OLD), installrecord.packed(NEW)
    # Every key of the old product is back exactly; none of the new one's.
    for s in before.sections:
        if old in s.key or OLD in s.key:
            assert entries(after, s.key) == s.entries(), s.key
    assert not [s.key for s in after.sections if new in s.key or NEW in s.key]
    for key in (rf"Software\\Classes\\Installer\\UpgradeCodes\\{UPGRADE}",
                rf"{MSI}\\UpgradeCodes\\{UPGRADE}"):
        assert list(entries(after, key)) == [f'"{old}"']
    # A shared component keeps another product's value; one only the new
    # release used goes, one only the old used comes back.
    assert set(entries(after, rf"{DATA}\\Components\\{SHARED}")) == {f'"{VC}"', f'"{old}"'}
    assert after.find(rf"{DATA}\\Components\\{NEW_ONLY}") is None
    assert after.find(rf"{DATA}\\Components\\{OLD_ONLY}") is not None
    # Targeted: a change made since the update stays.
    assert entries(after, r"Software\\Wine\\Drivers") == {'"Graphics"': '"Graphics"="x11"\n'}
    # The cached package and icon of the old release are back; the new
    # release's are gone, and another product's package is left alone.
    assert (w.inst / "7d61.msi").read_bytes() == b"the 3.3.3 package"
    assert (w.inst / OLD / "MyARPIcon").read_bytes() == b"old icon"
    assert not (w.inst / "1e26.msi").exists() and not (w.inst / NEW).exists()
    assert (w.inst / "e300.msi").is_file()
    assert any("lists Affinity 3.3.3.5004 again" in n for n in notes)


def test_an_older_backup_says_what_to_do_when_the_setup_offers_repair(affinity):
    """A backup from before the record was kept still restores, and says to
    choose Repair (and not Uninstall) if Serif's setup offers it."""
    w = affinity
    made = program_backup(w)
    import shutil
    shutil.rmtree(made.path / installrecord.FOLDER)          # as an older manager made it
    update(w)
    notes = backups.restore(backups.plan_restore(made, target=w.prefix), discard_replaced=True)
    assert probe.affinity_version(w.prefix) == "3.3.3.5004"
    assert installrecord.registered_versions(w.prefix) == ["3.3.4.5118"]     # untouched
    advice = [n for n in notes if "Repair" in n]
    assert advice == [backups.REPAIR_NOTE.format(listed="3.3.4.5118")]
    assert "choose Repair" in advice[0] and "Do not choose Uninstall" in advice[0]


def test_a_prefix_whose_affinity_windows_installer_does_not_list(affinity):
    """An Affinity installed from its MSI package by hand, or copied: no
    record to keep, and a restore says nothing about one."""
    w = affinity
    (w.prefix / "system.reg").write_text("WINE REGISTRY Version 2\n\n[Software\\\\Wine] 1\n")
    made = program_backup(w)
    assert not (made.path / installrecord.FOLDER).exists()
    notes = backups.restore(backups.plan_restore(made, target=w.prefix))
    assert not [n for n in notes if "Windows Installer" in n]


def _asides(w):
    return sorted(p.name for p in [*w.app.parent.iterdir(), *(w.roaming / "Affinity").iterdir(),
                                   *(w.roaming / "Common").iterdir()]
                  if ".before-restore-" in p.name or ".replaced-" in p.name)


def test_a_restore_from_backups_keeps_what_it_replaced(affinity):
    w = affinity
    made = program_backup(w)
    update(w)
    notes = backups.restore(backups.plan_restore(made, target=w.prefix))
    kinds = sorted(n.split("-")[0].rsplit(".", 1)[-1] for n in _asides(w))
    assert kinds == ["before", "replaced", "replaced"]
    assert any("kept as" in n for n in notes)


def test_undo_deletes_what_it_replaced(affinity):
    """R91: the replaced Affinity is the update being undone, and the
    settings it replaced are in the snapshot the restore took first."""
    w = affinity
    made = program_backup(w)
    update(w)
    notes = backups.restore(backups.plan_restore(made, target=w.prefix), discard_replaced=True)
    assert _asides(w) == []
    assert "The Affinity it replaced (3.3.4.5118) was deleted" in notes
    assert not any("kept as" in n or "kept in" in n for n in notes)
    kept = [s for s in snapshots.listing("Work", w.prefix) if s.label == "before-restore"]
    assert len(kept) == 1 and (kept[0].path / "Settings" / "Prefs.xml").read_text() == "3.3.4 prefs"
    assert (kept[0].path / snapshots.PART_COMMON / "user" / "presets.dat").read_text() == \
        "3.3.4 presets"
    assert (w.roaming / "Affinity" / "3.0" / "Settings" / "Prefs.xml").read_text() == "3.3.3 prefs"
    assert (w.roaming / "Common" / "3.0" / "user" / "presets.dat").read_text() == "3.3.3 presets"

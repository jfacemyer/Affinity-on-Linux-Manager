"""The state panel's Canva sign-in row: a warning until the prefix is signed
in, with the ways to sign in as its choices."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager import registry, signincopy
from affinity_manager.setup import checks, engine

KEY = r"Software\\Wine\\Credential Manager"
TOKEN = KEY + r"\\Generic: com.canva.affinity.SessionToken/urn:x/0"


def make_prefix(root: Path, name: str, signed_in=False, affinity=True) -> Path:
    prefix = root / name
    app = prefix / "drive_c" / "Program Files" / "Affinity" / "Affinity"
    app.mkdir(parents=True)
    if affinity:
        (app / "Affinity.exe").write_text("")
    key = bytes(range(signincopy.KEY_SIZE))
    lines = ["WINE REGISTRY Version 2\n", "\n", f"[{KEY}] 1796657552\n",
             signincopy._hex_entry('"EncryptionKey"', key), "\n"]
    if signed_in:
        lines += [f"[{TOKEN}] 1796657552\n",
                  signincopy._hex_entry('"Password"', signincopy.rc4(key, b"secret")),
                  '"Type"=dword:00000001\n', "\n"]
    (prefix / "user.reg").write_text("".join(lines), encoding="latin-1")
    reg = registry.Registry()
    reg.entries.append({"name": name, "path": str(prefix)})
    reg.save()
    return prefix


def row():
    return next(c for c in checks.components() if c.key == "signin")


def status(prefix):
    return row().status(engine.Context(prefix=prefix, options={}))


def test_a_prefix_that_is_not_signed_in_warns_without_counting_as_a_problem(tmp_path):
    st = status(make_prefix(tmp_path, "New"))
    assert st.state is engine.State.OK and st.advice == "Not signed in"
    keys = [c.key for c in row().choices(st)]
    assert keys[0] == "signin" and row().choices(st)[0].primary and "help" in keys


def test_a_signed_in_prefix_is_offered_as_where_to_copy_the_sign_in_from(tmp_path):
    old = make_prefix(tmp_path, "Old", signed_in=True)
    st = status(make_prefix(tmp_path, "New"))
    copies = [c for c in row().choices(st) if c.key == "copy"]
    assert [(c.label, c.payload) for c in copies] == [("Copy the sign-in from Old", str(old))]


def test_a_signed_in_prefix_has_no_warning_and_no_choices(tmp_path):
    st = status(make_prefix(tmp_path, "Done", signed_in=True))
    assert st.state is engine.State.OK and not st.advice and st.detail == "signed in"
    assert row().choices(st) == []


def test_before_affinity_is_installed_the_row_waits(tmp_path):
    st = status(make_prefix(tmp_path, "Empty", affinity=False))
    assert st.state is engine.State.OFF and not st.action


def test_copying_the_sign_in_from_another_prefix_signs_this_one_in(tmp_path):
    old = make_prefix(tmp_path, "Old", signed_in=True)
    new = make_prefix(tmp_path, "New")
    notes = row().choose(engine.Context(prefix=new, options={}), "copy", str(old))
    assert signincopy.signed_in(new) and "Old" in notes[0]
    assert not status(new).advice


def test_the_row_is_never_part_of_update_all():
    assert not checks.fixable(row())


def test_the_row_says_where_a_sign_in_would_go_when_not_here(monkeypatch, tmp_path):
    from affinity_manager import defaultentry
    from affinity_manager.setup import checks

    monkeypatch.setattr(defaultentry, "sign_in_supported", lambda p: True)
    monkeypatch.setattr(defaultentry, "sign_in_elsewhere", lambda: "the Affinity in /old")
    assert "/old" in checks.sign_in_destination(tmp_path) and "Make Default" in \
        checks.sign_in_destination(tmp_path)
    monkeypatch.setattr(defaultentry, "sign_in_elsewhere", lambda: None)
    assert checks.sign_in_destination(tmp_path) == ""
    monkeypatch.setattr(defaultentry, "sign_in_supported", lambda p: False)
    assert "cannot take" in checks.sign_in_destination(tmp_path)

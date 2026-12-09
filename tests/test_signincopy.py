"""The Canva sign-in carried between prefixes: decrypted with the source's
credential key and encrypted again with the destination's. Checked for real
against Wine's CredEnumerateW on 2026-12-07; these pin the file handling."""

from affinity_manager import regfile, signincopy

KEY = r"Software\\Wine\\Credential Manager"
TOKEN = KEY + r"\\Generic: com.canva.affinity.SessionToken/urn:x/0"
OTHER = KEY + r"\\Generic: other.test/1"


def _reg(path, enc_key, creds):
    lines = ["WINE REGISTRY Version 2\n", ";; All keys relative to \\\\User\\\\S-1-5-21\n", "\n",
             f"[{KEY}] 1796657552\n", "#time=1dd86602d3a9fc4\n",
             signincopy._hex_entry('"EncryptionKey"', enc_key), "\n"]
    for key, secret in creds:
        lines += [f"[{key}] 1796657552\n", "#time=1dd86602d3a9fc4\n", '"Flags"=dword:00000000\n',
                  signincopy._hex_entry('"Password"', signincopy.rc4(enc_key, secret)),
                  '"Persist"=dword:00000002\n', '"Type"=dword:00000001\n', "\n"]
    (path / "user.reg").write_text("".join(lines), encoding="latin-1")


def _secret(prefix, key, enc_key):
    entry = regfile.read_values(prefix / "user.reg", key)['"Password"']
    return signincopy.rc4(enc_key, signincopy._hex_data(entry))


def test_rc4_is_its_own_inverse():
    assert signincopy.rc4(b"12345678", signincopy.rc4(b"12345678", b"secret")) == b"secret"


def test_the_sign_in_is_re_encrypted_for_the_destination(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"the token")])
    _reg(dst, b"BBBBBBBB", [(OTHER, b"someone else's")])
    assert signincopy.signed_in(src) == 1 and signincopy.signed_in(dst) == 0
    assert signincopy.copy(src, dst) == 1
    assert _secret(dst, TOKEN, b"BBBBBBBB") == b"the token"
    assert _secret(dst, OTHER, b"BBBBBBBB") == b"someone else's"     # left alone
    assert signincopy._encryption_key(dst / "user.reg") == b"BBBBBBBB"


def test_an_old_sign_in_in_the_destination_is_replaced(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"new")])
    stale = KEY + r"\\Generic: com.canva.affinity.SessionToken/urn:old/0"
    _reg(dst, b"BBBBBBBB", [(stale, b"old")])
    signincopy.copy(src, dst)
    assert signincopy._subkeys(dst / "user.reg") == [TOKEN]


def test_a_destination_without_a_key_gets_one(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"tok")])
    (dst / "user.reg").write_text("WINE REGISTRY Version 2\n\n", encoding="latin-1")
    signincopy.copy(src, dst)
    key = signincopy._encryption_key(dst / "user.reg")
    assert key is not None and _secret(dst, TOKEN, key) == b"tok"


def test_nothing_to_copy_from_a_prefix_that_is_not_signed_in(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [])
    _reg(dst, b"BBBBBBBB", [])
    before = (dst / "user.reg").read_text()
    assert signincopy.copy(src, dst) == 0
    assert (dst / "user.reg").read_text() == before


def _common(prefix, user="me"):
    d = prefix / "drive_c" / "users" / user / "AppData" / "Roaming" / "Affinity" / "Common" / "3.0"
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_the_account_record_travels_with_the_sign_in(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"tok")])
    _reg(dst, b"BBBBBBBB", [])
    (_common(src) / "cs.dat").write_bytes(b"account")
    (_common(src) / "cs.json").write_text("{}")
    (_common(dst) / "cs.dat").write_bytes(b"signed out")
    signincopy.copy(src, dst)
    common = _common(dst)
    assert (common / "cs.dat").read_bytes() == b"account" and (common / "cs.json").read_text() == "{}"
    aside = [f for f in common.iterdir() if f.name.startswith("cs.dat.before-copy-")]
    assert len(aside) == 1 and aside[0].read_bytes() == b"signed out"      # kept, not deleted
    signincopy.copy(src, dst)                                              # again: nothing more set aside
    assert len([f for f in common.iterdir() if ".before-copy-" in f.name]) == 1


def test_no_account_record_moves_without_a_sign_in(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [])
    _reg(dst, b"BBBBBBBB", [])
    (_common(src) / "cs.dat").write_bytes(b"account")
    assert signincopy.copy(src, dst) == 0
    assert not (_common(dst) / "cs.dat").exists()


def _sysreg(prefix, machine_id=None):
    lines = ["WINE REGISTRY Version 2\n", ";; All keys relative to \\\\Machine\n", "\n"]
    if machine_id:
        lines += [f"[{signincopy.MACHINE_KEY}] 1796215959\n", "#time=1dd825c0305065c\n",
                  f'"Machine ID"="{machine_id}"\n', "\n"]
    (prefix / "system.reg").write_text("".join(lines), encoding="latin-1")


def test_affinitys_machine_id_travels_with_the_account_record(tmp_path):
    # cs.dat is tied to it: without it Affinity logs "Hardware ID mismatch"
    # and asks for the sign-in again (2026-12-07).
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"tok")])
    _reg(dst, b"BBBBBBBB", [])
    _sysreg(src, "source-id")
    _sysreg(dst, "own-id")
    _common(dst)                                     # a prefix Affinity has started
    (_common(src) / "cs.dat").write_bytes(b"account")
    signincopy.copy(src, dst)
    assert signincopy.machine_id(dst) == '"Machine ID"="source-id"'
    aside = list(_common(dst).glob("machine-id.before-copy-*"))
    assert len(aside) == 1 and "own-id" in aside[0].read_text()       # kept, not lost


def test_a_destination_without_a_machine_id_gets_the_sources(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"tok")])
    _reg(dst, b"BBBBBBBB", [])
    _sysreg(src, "source-id")
    _sysreg(dst)                                     # Affinity never started there
    (_common(src) / "cs.dat").write_bytes(b"account")
    signincopy.copy(src, dst)
    assert signincopy.machine_id(dst) == '"Machine ID"="source-id"'
    assert not list(_common(dst).glob("machine-id.before-copy-*"))


def test_an_exported_sign_in_goes_into_another_prefix_as_from_the_prefix(tmp_path):
    # Snapshots and settings backups keep the sign-in this way (2026-12-09).
    src, kept, dst = tmp_path / "src", tmp_path / "kept", tmp_path / "dst"
    src.mkdir(), dst.mkdir()
    _reg(src, b"AAAAAAAA", [(TOKEN, b"tok"), (OTHER, b"not Canva's")])
    _reg(dst, b"BBBBBBBB", [])
    _sysreg(src, "source-id")
    _sysreg(dst, "own-id")
    _common(dst)                                     # a prefix Affinity has started
    (_common(src) / "cs.dat").write_bytes(b"account")
    (_common(src) / "cs.json").write_text("{}")
    assert signincopy.export(src, kept) == 1
    assert signincopy._subkeys(kept / "user.reg") == [TOKEN]           # only Canva's
    assert not regfile.read_values(kept / "user.reg", OTHER)
    for f in (kept / "user.reg", kept / "system.reg", _common(kept) / "cs.dat"):
        assert f.stat().st_mode & 0o777 == 0o600
    assert signincopy.copy(kept, dst) == 1
    assert _secret(dst, TOKEN, b"BBBBBBBB") == b"tok"
    assert (_common(dst) / "cs.dat").read_bytes() == b"account"
    assert signincopy.machine_id(dst) == '"Machine ID"="source-id"'


def test_nothing_is_exported_from_a_prefix_that_is_not_signed_in(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _reg(src, b"AAAAAAAA", [])
    assert signincopy.export(src, tmp_path / "kept") == 0
    assert not (tmp_path / "kept").exists()

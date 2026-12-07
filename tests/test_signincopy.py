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

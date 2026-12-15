"""R25: Affinity's menu icon, read from the user's own Affinity.exe."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from affinity_manager import exeicon, probe  # noqa: E402

PNG = exeicon.PNG_MAGIC + b"\0\0\0\rIHDR" + b"fake"


def _dir(entries, base):
    """A resource directory: (id, offset, is_dir) entries."""
    out = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, len(entries))
    for rid, off, is_dir in entries:
        out += struct.pack("<II", rid, off | (0x80000000 if is_dir else 0))
    return out


def fake_exe(icons: dict[int, bytes]) -> bytes:
    """A minimal PE32+ with one section holding RT_ICON and RT_GROUP_ICON."""
    sec_va, sec_raw = 0x1000, 0x200
    # Layout of .rsrc, all offsets from its start.
    group = struct.pack("<HHH", 0, 1, len(icons))
    for i, (iid, data) in enumerate(icons.items()):
        size = 0 if i == 0 else 32
        group += struct.pack("<BBBBHHIH", size, size, 0, 0, 1, 32, len(data), iid)
    blobs = list(icons.items()) + [("group", group)]
    # Directories: root(2) -> type dirs -> name dirs -> lang (leaf).
    n_icons = len(icons)
    root_len = 16 + 2 * 8
    type_icon_len = 16 + n_icons * 8
    type_group_len = 16 + 8
    name_len = 16 + 8
    pos = root_len
    t_icon = pos
    pos += type_icon_len
    t_group = pos
    pos += type_group_len
    name_dirs = []
    for _ in range(n_icons + 1):
        name_dirs.append(pos)
        pos += name_len
    leaves = []
    for _ in blobs:
        leaves.append(pos)
        pos += 16
    data_offsets = []
    for _k, b in blobs:
        data_offsets.append(pos)
        pos += len(b) + (-len(b)) % 4
    rsrc = bytearray(pos)
    rsrc[0:root_len] = _dir([(3, t_icon, True), (14, t_group, True)], 0)
    rsrc[t_icon:t_icon + type_icon_len] = _dir(
        [(iid, name_dirs[i], True) for i, iid in enumerate(icons)], 0)
    rsrc[t_group:t_group + type_group_len] = _dir([(1, name_dirs[-1], True)], 0)
    for i, nd in enumerate(name_dirs):
        rsrc[nd:nd + name_len] = _dir([(1033, leaves[i], False)], 0)
    for i, (_k, b) in enumerate(blobs):
        rsrc[leaves[i]:leaves[i] + 16] = struct.pack("<IIII", sec_va + data_offsets[i], len(b), 0, 0)
        rsrc[data_offsets[i]:data_offsets[i] + len(b)] = b
    head = bytearray(sec_raw)
    head[0:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x40)
    head[0x40:0x44] = b"PE\0\0"
    opt_size = 112 + 16 * 8
    struct.pack_into("<HH12xH", head, 0x44, 0x8664, 1, opt_size)
    opt = 0x40 + 24
    struct.pack_into("<H", head, opt, 0x20B)
    struct.pack_into("<II", head, opt + 112 + 2 * 8, sec_va, len(rsrc))
    sec = opt + opt_size
    head[sec:sec + 8] = b".rsrc\0\0\0"
    struct.pack_into("<IIII", head, sec + 8, len(rsrc), sec_va, len(rsrc), sec_raw)
    return bytes(head) + bytes(rsrc)


def test_the_largest_png_of_the_icon_group_is_taken(tmp_path):
    exe = tmp_path / "Affinity.exe"
    exe.write_bytes(fake_exe({1: PNG + b"-256", 2: b"\x28\0\0\0 a BMP image"}))
    assert exeicon.largest_png(exe) == (256, PNG + b"-256")


def test_the_icon_is_laid_once_under_its_name(tmp_path):
    prefix = tmp_path / "p"
    app = probe.affinity_dir(prefix)
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_bytes(fake_exe({1: PNG}))
    root = tmp_path / "hicolor"
    assert exeicon.install_from(prefix, root=root) == "Affinity"
    assert (root / "256x256" / "apps" / "Affinity.png").read_bytes() == PNG
    (app / "Affinity.exe").unlink()
    assert exeicon.install_from(prefix, root=root) == "Affinity"      # already there


def test_no_program_or_not_a_program_gives_no_icon(tmp_path):
    prefix = tmp_path / "p"
    assert exeicon.install_from(prefix, root=tmp_path / "h") is None
    app = probe.affinity_dir(prefix)
    app.mkdir(parents=True)
    (app / "Affinity.exe").write_text("")
    assert exeicon.install_from(prefix, root=tmp_path / "h") is None
    assert not (tmp_path / "h").exists()

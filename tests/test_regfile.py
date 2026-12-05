

def test_remove_values_takes_continuations_and_leaves_the_rest(tmp_path):
    from affinity_manager import regfile
    reg = tmp_path / "system.reg"
    reg.write_text('WINE REGISTRY Version 2\n\n[A\\\\B] 1\n"Keep"="1"\n'
                   '"Microsoft Yahei (TrueType)"="Z:\\\\usr\\\\share\\\\wine\\\\fonts\\\\msyh.ttf"\n'
                   '"Long"=hex:01,02,\\\n  03,04\n"Also"="2"\n\n[C] 2\n"X"="y"\n', encoding="utf-8")
    gone = regfile.remove_values(reg, r"A\\B", ["microsoft yahei (TrueType)", '"long"'])
    assert gone == ['"Microsoft Yahei (TrueType)"', '"Long"']
    assert set(regfile.read_values(reg, r"A\\B")) == {'"Keep"', '"Also"'}
    assert regfile.read_values(reg, "C") == {'"X"': '"X"="y"\n'}
    assert regfile.remove_values(reg, r"A\\B", ["missing"]) == []

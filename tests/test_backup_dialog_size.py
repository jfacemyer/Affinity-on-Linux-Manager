"""R22: BackupDialog kept the backup's size in self.size, hiding
QWidget.size(), so its window size was never remembered."""
import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "AffinityLinuxManager.py"


def test_no_dialog_assigns_over_qwidget_size():
    tree = ast.parse(SOURCE.read_text())
    offenders = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        for node in ast.walk(cls):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if (isinstance(t, ast.Attribute) and t.attr == "size"
                            and isinstance(t.value, ast.Name) and t.value.id == "self"):
                        offenders.append(f"{cls.name}:{node.lineno}")
    assert offenders == []

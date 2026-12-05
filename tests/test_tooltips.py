"""Every button says what it does (step 6): a QPushButton or QToolButton
made in the manager gets setToolTip in the function that makes it, or is
one whose label says it all."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAYS_IT_ALL = {"Close", "Cancel", "Select all", "Select none"}


def untipped():
    out = []
    for f in [ROOT / "AffinityLinuxManager.py", *(ROOT / "affinity_manager").rglob("*.py")]:
        for fn in ast.walk(ast.parse(f.read_text())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            made, tipped = {}, set()
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                    c = node.value.func
                    name = c.id if isinstance(c, ast.Name) else getattr(c, "attr", "")
                    if name in ("QPushButton", "QToolButton"):
                        args = node.value.args
                        label = args[0].value if args and isinstance(args[0], ast.Constant) else None
                        made[ast.unparse(node.targets[0])] = (node.lineno, label)
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "setToolTip"):
                    tipped.add(ast.unparse(node.func.value))
            for var, (line, label) in made.items():
                if var not in tipped and label not in SAYS_IT_ALL:
                    out.append(f"{f.relative_to(ROOT)}:{line} {var} ({label!r})")
    return out


def test_every_button_has_a_tooltip():
    assert untipped() == []

"""How a Wine build is named to the user.

Our builds live in the store under their catalog id ("12.0-rc2-r2", or a
test build's "12.0-rc2-r2-test"), and that id stays the folder's name. The
user sees them under the name their downloads carry: AoL-Manager-Wine-<id>.
Any other build (the old installer's ElementalWarrior-wine-11.19, an
AppImage's, the system's) keeps its own name.
"""

import re
from pathlib import Path

BRAND = "AoL-Manager-Wine"

# A catalog id: version, an optional release candidate, the revision, and
# the suffix a test catalog may add.
_OURS = re.compile(r"\d+\.\d+(?:-rc\d+)?-r\d+(?:-[A-Za-z0-9][\w.-]*)?")


def shown(name) -> str:
    """"12.0-rc2-r2" -> "AoL-Manager-Wine-12.0-rc2-r2"; other names as they are.
    A note after the name stays: "12.0-rc2-r2 (link)", as probe says it."""
    text = Path(str(name)).name if name else ""
    build, sep, note = text.partition(" (")
    return f"{BRAND}-{build}{sep}{note}" if _OURS.fullmatch(build) else text


def titled(name) -> str:
    """The name in a sentence: "Wine " in front only when it does not say Wine."""
    text = shown(name)
    return text if "wine" in text.lower() else f"Wine {text}"

"""Session directory layout."""
import re
from pathlib import Path

_SESSION_ID = re.compile(r"[a-z0-9_-]{1,64}")


def session_dir(root: Path, session_id: str) -> Path:
    """Directory of one session; the id is checked so it cannot leave `root`."""
    if not _SESSION_ID.fullmatch(session_id):
        raise ValueError(f"invalid session id {session_id!r}: use a-z, 0-9, '_' or '-'")
    return Path(root) / "sessions" / f"s-{session_id}"

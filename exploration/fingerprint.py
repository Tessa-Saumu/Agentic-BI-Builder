"""Content fingerprint of a source file."""
import hashlib
from pathlib import Path


def file_fingerprint(path: str | Path) -> str:
    """SHA-256 of a file's bytes, or of the names and digests of a folder's files."""
    if Path(path).is_dir():
        parts = (f"{f.name}:{file_fingerprint(f)}" for f in sorted(Path(path).iterdir()))
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()

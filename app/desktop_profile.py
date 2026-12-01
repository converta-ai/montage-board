"""First-run profile and provider catalog for the Windows installation."""

from functools import lru_cache
from pathlib import Path

from . import desktop_secrets

PROVIDER_ID = "desktop"


@lru_cache(maxsize=4)
def _load(path: Path, stamp: tuple[int, int, int]) -> dict:
    return desktop_secrets.read(path)


def load(home: Path) -> dict:
    path = home / "setup.dpapi"
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {}
    return _load(path, (stat.st_ino, stat.st_mtime_ns, stat.st_size))


def save(home: Path, profile: dict) -> None:
    desktop_secrets.write(home / "setup.dpapi", profile)
    _load.cache_clear()

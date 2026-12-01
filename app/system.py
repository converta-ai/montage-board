"""Сведения о системе: свободное место на диске и папки проектов."""

from __future__ import annotations

import shutil
from pathlib import Path

# Как в Проводнике Windows: «ГБ» = 1024³ байт, чтобы цифры совпадали.
GB = 1024**3


def disk_status(path: Path, warn_gb: float) -> dict:
    """Место на диске, где лежит папка path. low=True, если свободно меньше порога."""
    usage = shutil.disk_usage(path)
    threshold = int(warn_gb * GB)
    return {
        "drive": Path(path).anchor.rstrip("\\/") or str(path),
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "warn_threshold_bytes": threshold,
        "low": usage.free < threshold,
    }


def project_folders(root: Path) -> list[str]:
    """Папки проектов: всё в корне, кроме служебных (_app, _data, _backup) и скрытых."""
    if not root.is_dir():
        return []
    return sorted(
        p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))
    )

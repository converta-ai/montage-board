"""Миниатюры кадров, постеры видео и сведения о файлах — через ffmpeg / ffprobe.

Миниатюры лежат в MONTAGE_ROOT/_data/thumbs/<id файла>_<размер>.jpg. Файл версии
никогда не перезаписывается, поэтому миниатюра по его id не устаревает.
Без ffmpeg сервис работает: интерфейс показывает оригиналы кадров, у видео нет постера.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import threading
import uuid
from pathlib import Path

from .config import settings

SIZES = {"s": 240, "m": 960}  # таблица / панель шота (ширина в пикселях, не больше оригинала)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # без мелькающих консолей в Windows
_slots = threading.BoundedSemaphore(2)  # не больше двух ffmpeg одновременно


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _float(value) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def _fps(rate: str | None) -> float | None:
    m = re.fullmatch(r"(\d+)/(\d+)", rate or "")
    if not m or not int(m[2]):
        return None
    return round(int(m[1]) / int(m[2]), 3) or None


# ── Сведения о файле ─────────────────────────────────────────

def probe(path: Path, kind: str) -> dict | None:
    """{width, height, codec[, duration, fps, audio]} или None, если ffprobe нет или файл не читается."""
    if not settings.ffprobe:
        return None
    r = _run([settings.ffprobe, "-v", "error", "-show_entries",
              "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,duration",
              "-of", "json", str(path)], timeout=30)
    if not r or r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError:
        return None
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video or not video.get("width"):
        return None
    out = {"width": int(video["width"]), "height": int(video["height"]), "codec": video.get("codec_name")}
    if kind == "clip":
        out["duration"] = _float((data.get("format") or {}).get("duration")) or _float(video.get("duration"))
        out["fps"] = _fps(video.get("avg_frame_rate")) or _fps(video.get("r_frame_rate"))
        out["audio"] = any(s.get("codec_type") == "audio" for s in streams)
    return out


def backfill(conn: sqlite3.Connection, rows: list[sqlite3.Row], proj_dir: Path) -> None:
    """Дописывает сведения файлам, загруженным без ffprobe. Неудача запоминается как {}."""
    if not settings.ffprobe:
        return
    for row in rows:
        if row["media"] is None and (proj_dir / row["path"]).is_file():
            info = probe(proj_dir / row["path"], row["kind"])
            conn.execute("UPDATE files SET media = ? WHERE id = ?", (json.dumps(info or {}), row["id"]))


# ── Миниатюры ────────────────────────────────────────────────

def thumb_path(file_id: int, size: str) -> Path:
    return settings.thumbs_dir / f"{file_id}_{size}.jpg"


def make_thumb(file_id: int, src: Path, kind: str, size: str = "s", duration: float | None = None) -> Path | None:
    """JPEG-миниатюра кадра или постер видео (кадр около 1 с). None — не получилось."""
    dst = thumb_path(file_id, size)
    if dst.is_file():
        return dst
    if not settings.ffmpeg or not src.is_file():
        return None
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}_{uuid.uuid4().hex[:8]}.jpg")
    vf = f"scale='min({SIZES[size]},iw)':-2:flags=lanczos"
    seeks: list[float | None] = [None]
    if kind == "clip":
        at = min(1.0, duration * 0.1) if duration else 0.5
        seeks = [at, 0.0]  # короткий клип — берём самый первый кадр
    with _slots:
        if dst.is_file():  # пока ждали очереди, сделал другой запрос
            return dst
        try:
            for at in seeks:
                args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
                if at is not None:
                    args += ["-ss", f"{at:.2f}"]
                args += ["-i", str(src), "-frames:v", "1", "-vf", vf, "-q:v", "4", str(tmp)]
                r = _run(args, timeout=60)
                if r and r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                    os.replace(tmp, dst)
                    return dst
        finally:
            tmp.unlink(missing_ok=True)
    return None


# ── Последний кадр видео (цепочка) ───────────────────────────

def _video_packets(src: Path) -> int | None:
    r = _run([settings.ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
              "stream=nb_read_packets", "-of", "csv=p=0", str(src)], timeout=60) if settings.ffprobe else None
    try:
        return int(r.stdout.split(b"\n")[0].strip().rstrip(b",")) if r and r.returncode == 0 else None
    except ValueError:
        return None


def last_frame(src: Path, dst: Path) -> bool:
    """Последний кадр видео в PNG (без потерь: кадр дальше пойдёт в генерацию). True — получилось."""
    if not settings.ffmpeg or not src.is_file():
        return False
    base = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    tail = ["-map", "0:v:0", "-an", "-sn", "-c:v", "png", "-f", "image2", "-update", "1", str(dst)]
    attempts = [[*base, "-sseof", "-1", "-i", str(src), *tail]]
    packets = _video_packets(src)
    if packets:  # хвост без видео (звук длиннее картинки) — берём кадр по номеру
        attempts.append([*base, "-i", str(src), "-map", "0:v:0", "-vf", f"select=eq(n\\,{packets - 1})", "-frames:v", "1",
                         "-fps_mode", "passthrough", "-c:v", "png", "-f", "image2", "-update", "1", str(dst)])
    with _slots:
        for args in attempts:
            r = _run(args, timeout=180)
            if r and r.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
                return True
    return False


# ── Проверка по формату проекта ──────────────────────────────

def _resolution(text: str | None) -> tuple[int, int] | None:
    m = re.search(r"(\d{2,5})\s*[x×хX*]\s*(\d{2,5})", text or "")
    return (int(m[1]), int(m[2])) if m else None


def _aspect(text: str | None) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*[:/×xх]\s*(\d+(?:[.,]\d+)?)", text or "")
    if not m:
        return None
    a, b = float(m[1].replace(",", ".")), float(m[2].replace(",", "."))
    return a / b if a and b else None


def _num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def warnings(media: dict | None, kind: str, shot, project) -> list[str]:
    """Что в файле не совпадает с форматом проекта и длиной шота. Пусто — всё в порядке."""
    if not media or not media.get("width"):
        return []
    out = []
    w, h = media["width"], media["height"]
    want = _resolution(project["format_resolution"])
    aspect = _aspect(project["format_aspect"]) or (want[0] / want[1] if want else None)
    if kind == "clip":
        if want and (w, h) != want:
            out.append(f"Видео {w}×{h}, а формат проекта {want[0]}×{want[1]}.")
        elif aspect and abs(w / h - aspect) / aspect > 0.02:
            out.append(f"Видео {w}×{h} — соотношение сторон не как в проекте ({project['format_aspect']}).")
        fps, want_fps = media.get("fps"), project["format_fps"]
        if fps and want_fps and abs(fps - want_fps) > 0.05:
            out.append(f"Видео {_num(fps)} fps, а в проекте {_num(want_fps)} fps.")
        dur = media.get("duration")
        need = (shot["tc_end"] - shot["tc_start"]) if shot["tc_start"] is not None and shot["tc_end"] is not None else None
        if dur and need and dur + 0.1 < need:
            out.append(f"Видео {_num(dur)} с — короче шота ({_num(need)} с).")
    elif aspect and abs(w / h - aspect) / aspect > 0.02:
        fmt = project["format_aspect"] or f"{want[0]}×{want[1]}"
        out.append(f"Кадр {w}×{h} — соотношение сторон не как в проекте ({fmt}).")
    return out

"""Экспорт: список принятых фрагментов для монтажа и таблица шотов в CSV."""

from __future__ import annotations

import csv
import io
import json
import os
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from . import db, journal
from .auth import Actor, get_actor, require_board_admin
from .errors import ApiError
from .fields import SHOT_TYPES, format_tc
from .repo import SHOT_SELECT, get_project, load_files, project_dir
from .statuses import label

router = APIRouter(tags=["Экспорт"])


def _active_shots(conn, project_id: int):
    return conn.execute(SHOT_SELECT + " WHERE s.project_id = ? AND s.deleted_at IS NULL ORDER BY s.position",
                        (project_id,)).fetchall()


def _clip_duration(clip) -> float | None:
    """Длина видео по ffprobe (если сервис её знает)."""
    info = json.loads(clip["media"]) if clip is not None and clip["media"] else {}
    return info.get("duration")


def _duration(r) -> float | None:
    start, end = r["tc_start"], r["tc_end"]
    return round(end - start, 2) if start is not None and end is not None else None


@router.get("/api/projects/{project_id}/export", summary="Принятые фрагменты по порядку — для монтажа")
def export_montage(project_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    project = get_project(conn, project_id)
    proj = project_dir(project)
    rows = _active_shots(conn, project_id)
    files = load_files(conn, rows)
    items, missing = [], []
    for r in rows:
        clip = files.get(r["clip_id"])
        if r["status"] == "accepted" and r["approved_path"] and clip:
            items.append({
                "order": len(items) + 1,
                "number": Path(r["approved_path"]).name.split("_", 1)[0],
                "code": r["code"],
                "position": r["position"],
                "tc_start": format_tc(r["tc_start"]),
                "tc_end": format_tc(r["tc_end"]),
                "duration_sec": _duration(r),
                "clip_duration_sec": _clip_duration(clip),
                "voiceover_text": r["voiceover_text"],
                "file": str(proj / r["approved_path"]),
                "clip_file": str(proj / clip["path"]),
                "clip_version": clip["version"],
                "url": f"/api/files/{clip['id']}",
            })
        else:
            missing.append({"code": r["code"], "position": r["position"], "status": r["status"],
                            "status_label": label(r["status"]), "has_clip": bool(clip)})
    return {
        "project_id": project_id,
        "project_name": project["name"],
        "approved_dir": str(proj / "approved"),
        "count": len(items),
        "total": len(rows),
        "complete": bool(rows) and not missing,
        "items": items,
        "missing": missing,
    }


CSV_COLUMNS = [
    ("№", lambda r, f, p: r["position"]),
    ("Код", lambda r, f, p: r["code"]),
    ("Начало", lambda r, f, p: format_tc(r["tc_start"])),
    ("Конец", lambda r, f, p: format_tc(r["tc_end"])),
    ("Длительность, с", lambda r, f, p: _num(round(r["tc_end"] - r["tc_start"], 2))
        if r["tc_start"] is not None and r["tc_end"] is not None else ""),
    ("Тип", lambda r, f, p: SHOT_TYPES.get(r["shot_type"], "")),
    ("Текст озвучки", lambda r, f, p: r["voiceover_text"]),
    ("Шаг рецепта / сцена", lambda r, f, p: r["scene"]),
    ("Описание кадра", lambda r, f, p: r["description"]),
    ("Промт первого кадра", lambda r, f, p: r["prompt_first"]),
    ("Промт последнего кадра", lambda r, f, p: r["prompt_last"]),
    ("Промт видео", lambda r, f, p: r["prompt_video"]),
    ("Инструмент", lambda r, f, p: r["tool"]),
    ("Статус", lambda r, f, p: label(r["status"])),
    ("Версия", lambda r, f, p: r["version"] or ""),
    ("Первый кадр", lambda r, f, p: _path(f, r["first_frame_id"], p)),
    ("Последний кадр", lambda r, f, p: _path(f, r["last_frame_id"], p)),
    ("Фрагмент", lambda r, f, p: _path(f, r["clip_id"], p)),
    ("В approved", lambda r, f, p: str(p / r["approved_path"]) if r["approved_path"] else ""),
    ("Комментарий к переделке", lambda r, f, p: r["rework_comment"]),
    ("Исполнитель", lambda r, f, p: r["assignee"]),
    ("Стоимость, кредиты", lambda r, f, p: _num(r["cost_credits"])),
]


def _num(value) -> str:
    """Число с запятой — как ждёт Excel с русскими настройками."""
    return "" if value is None else f"{value:g}".replace(".", ",")


def _path(files, file_id, proj: Path) -> str:
    return str(proj / files[file_id]["path"]) if file_id in files else ""


def _csv_bytes(header: list[str], rows: list[list]) -> bytes:
    buf = io.StringIO()
    # «;» и BOM — чтобы Excel в русской Windows сам разложил колонки и показал кириллицу.
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def table_csv(conn, project_id: int) -> tuple[str, bytes]:
    project = get_project(conn, project_id)
    proj = project_dir(project)
    rows = _active_shots(conn, project_id)
    files = load_files(conn, rows)
    data = _csv_bytes([name for name, _ in CSV_COLUMNS], [[fn(r, files, proj) for _, fn in CSV_COLUMNS] for r in rows])
    return f"{project['folder']}_shots.csv", data


def montage_csv(conn, project_id: int) -> tuple[str, bytes]:
    """Все шоты по порядку монтажа: принятый файл из approved\\ или пометка, чего не хватает."""
    project = get_project(conn, project_id)
    proj = project_dir(project)
    rows = _active_shots(conn, project_id)
    files = load_files(conn, rows)
    out = []
    for r in rows:
        clip = files.get(r["clip_id"])
        ready = r["status"] == "accepted" and r["approved_path"] and clip
        out.append([
            r["position"],
            Path(r["approved_path"]).name.split("_", 1)[0] if ready else "",
            r["code"],
            format_tc(r["tc_start"]),
            format_tc(r["tc_end"]),
            _num(_duration(r)),
            _num(_clip_duration(clip)) if ready else "",
            str(proj / r["approved_path"]) if ready else f"нет — {label(r['status'])}",
            r["voiceover_text"],
        ])
    header = ["№", "Номер в approved", "Код", "Начало", "Конец", "Длительность шота, с",
              "Длительность видео, с", "Файл", "Текст озвучки"]
    return f"{project['folder']}_montage.csv", _csv_bytes(header, out)


@router.get("/api/projects/{project_id}/export/table.csv", summary="Таблица шотов в CSV (открывается в Excel)")
def export_table_csv(project_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> Response:
    name, data = table_csv(conn, project_id)
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@router.post("/api/projects/{project_id}/export/save",
             summary="Сохранить таблицу и список для монтажа в папку export\\ проекта (только владелец)")
def export_save(project_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Сохранять экспорт в папку проекта")
    out_dir = project_dir(get_project(conn, project_id)) / "export"
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, data in (table_csv(conn, project_id), montage_csv(conn, project_id)):
        target = out_dir / name
        tmp = out_dir / f".{name}.{uuid.uuid4().hex[:8]}.part"
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)  # прежний экспорт заменяется целиком
        except PermissionError:
            raise ApiError(409, "export_file_locked", f"Файл {name} открыт в другой программе — не могу его заменить.",
                           "Закройте его (например, в Excel) и сохраните экспорт ещё раз.") from None
        except OSError as e:
            raise ApiError(507, "disk_write_failed", f"Не удалось записать {name}: {e}.",
                           "Проверьте свободное место на диске.") from e
        finally:
            tmp.unlink(missing_ok=True)
        written.append(str(target))
    with db.tx(conn):
        journal.log(conn, actor, "export", project_id=project_id, new=[Path(p).name for p in written])
    return {"dir": str(out_dir), "files": written}

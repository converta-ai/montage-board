"""Шаг 5: миниатюры и постеры (ffmpeg), сведения о файлах (ffprobe), предупреждения, файл из папки проекта, экспорт."""

import dataclasses
import sqlite3
import subprocess
from pathlib import Path

import pytest
from conftest import err, make_shots, set_status, upload

from app import db, files, media
from app.config import settings

needs_ffmpeg = pytest.mark.skipif(not (settings.ffmpeg and settings.ffprobe), reason="нет ffmpeg/ffprobe")


def _ffmpeg(tmp_path: Path, name: str, *args: str) -> tuple[str, bytes]:
    out = tmp_path / name
    subprocess.run([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args, str(out)], check=True)
    return name, out.read_bytes()


@pytest.fixture
def real_clip(tmp_path):
    return _ffmpeg(tmp_path, "render.mp4", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25",
                   "-t", "2", "-pix_fmt", "yuv420p")


@pytest.fixture
def real_frame(tmp_path):
    return _ffmpeg(tmp_path, "frame.jpg", "-f", "lavfi", "-i", "color=c=orange:s=640x480", "-frames:v", "1")


def _shot(client, project, **kw):
    body = {"code": "S1", "tc_start": "0:00", "tc_end": "0:05", **kw}
    return make_shots(client, project["id"], [body]).json()["created"][0]["id"]


@needs_ffmpeg
def test_clip_info_poster_and_cache(human, project, real_clip):
    f = upload(human, _shot(human, project), "clip", real_clip).json()
    assert f["media"]["width"] == 320 and f["media"]["height"] == 180
    assert f["media"]["fps"] == 25 and abs(f["media"]["duration"] - 2) < 0.1
    assert media.thumb_path(f["id"], "s").is_file()  # миниатюра для таблицы сделана сразу при загрузке
    r = human.get(f["thumb_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert "immutable" in r.headers["cache-control"]
    assert human.get(f["thumb_url"] + "?size=m").status_code == 200
    assert human.get(f["thumb_url"] + "?size=xl").status_code == 422


@needs_ffmpeg
def test_warnings_against_project_format(human, project, real_clip, real_frame):
    human.patch(f"/api/projects/{project['id']}",
                json={"format_resolution": "1920×1080", "format_fps": 30, "format_aspect": "16:9"})
    sid = _shot(human, project)
    w = upload(human, sid, "clip", real_clip).json()["warnings"]
    assert "Видео 320×180, а формат проекта 1920×1080." in w
    assert "Видео 25 fps, а в проекте 30 fps." in w
    assert "Видео 2 с — короче шота (5 с)." in w
    w = upload(human, sid, "first_frame", real_frame).json()["warnings"]
    assert w == ["Кадр 640×480 — соотношение сторон не как в проекте (16:9)."]


def test_without_ffmpeg_frame_falls_back_to_original(human, project, monkeypatch, tmp_path):
    no_ff = dataclasses.replace(settings, ffmpeg=None, ffprobe=None)
    monkeypatch.setattr(media, "settings", no_ff)
    monkeypatch.setattr(files, "settings", no_ff)
    sid = _shot(human, project)
    frame = upload(human, sid, "first_frame", ("f.jpg", b"\xff\xd8\xff" + b"7" * 300)).json()
    assert frame["media"] is None and frame["warnings"] == []
    assert human.get(frame["thumb_url"]).content == b"\xff\xd8\xff" + b"7" * 300
    clip = upload(human, sid, "clip", ("c.mp4", b"\x00\x00\x00\x18ftypmp42" + b"7" * 300)).json()
    r = human.get(clip["thumb_url"])
    assert r.status_code == 404 and err(r)["code"] == "thumb_unavailable" and "FFMPEG" in err(r)["how_to_fix"]


def test_upload_from_project_folder(human, agent, project):
    folder = Path(project["folder_path"])
    (folder / "_inputs" / "Refs").mkdir(parents=True, exist_ok=True)
    (folder / "_inputs" / "Refs" / "P2_pat_dry.jpg").write_bytes(b"\xff\xd8\xff" + b"2" * 400)
    sid = _shot(agent, project, status="need_frames")
    r = agent.post(f"/api/shots/{sid}/files", json={"kind": "first_frame", "path": "_inputs\\Refs\\P2_pat_dry.jpg"})
    assert r.status_code == 201, r.text
    f = r.json()
    assert f["path"] == "frames/S1_first_v1.jpg" and f["original_name"] == "P2_pat_dry.jpg"
    assert (folder / "frames" / "S1_first_v1.jpg").read_bytes() == b"\xff\xd8\xff" + b"2" * 400
    assert (folder / "_inputs" / "Refs" / "P2_pat_dry.jpg").exists()  # исходник на месте
    history = human.get(f"/api/shots/{sid}/files").json()["items"]
    assert history[0]["original_name"] == "P2_pat_dry.jpg"

    bad = agent.post(f"/api/shots/{sid}/files", json={"kind": "first_frame", "path": "../../outside.jpg"})
    assert bad.status_code == 400 and err(bad)["code"] == "invalid_path"
    both = agent.post(f"/api/shots/{sid}/files", json={"kind": "clip", "path": "a.mp4", "url": "https://x/a.mp4"})
    assert both.status_code == 400 and err(both)["code"] == "source_required"
    pdf = agent.post(f"/api/shots/{sid}/files", json={"kind": "first_frame", "path": "_inputs/brief.pdf"})
    assert pdf.status_code == 415


def test_export_save_writes_table_and_montage_list(human, agent, project):
    sid = _shot(human, project)
    make_shots(human, project["id"], [{"code": "S2", "tc_start": "0:05", "tc_end": "0:09"}])
    upload(human, sid, "clip", ("c.mp4", b"\x00\x00\x00\x18ftypmp42" + b"9" * 300))
    assert set_status(human, sid, "accepted").status_code == 200

    assert agent.post(f"/api/projects/{project['id']}/export/save").status_code == 403
    r = human.post(f"/api/projects/{project['id']}/export/save")
    assert r.status_code == 200, r.text
    names = sorted(Path(p).name for p in r.json()["files"])
    folder = project["folder"]
    assert names == [f"{folder}_montage.csv", f"{folder}_shots.csv"]
    montage = (Path(project["folder_path"]) / "export" / f"{folder}_montage.csv").read_text("utf-8-sig")
    lines = montage.splitlines()
    assert lines[0].startswith("№;Номер в approved;Код")
    assert lines[1].startswith("1;010;S1;") and "approved" in lines[1]
    assert lines[2].startswith("2;;S2;") and "нет — Черновик" in lines[2]
    journal = human.get(f"/api/projects/{project['id']}/journal").json()["items"]
    assert any(e["action"] == "export" for e in journal)


def test_migration_adds_media_column(tmp_path):
    conn = sqlite3.connect(tmp_path / "v2.db", isolation_level=None)
    conn.executescript(db.SCHEMA.replace("    media         TEXT,\n", ""))  # схема версии 2
    conn.execute("PRAGMA user_version = 2")
    db.apply_schema(conn)
    assert "media" in {r[1] for r in conn.execute("PRAGMA table_info(files)")}
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    db.apply_schema(conn)  # повторный запуск ничего не ломает

"""Шаг 4: устаревание файлов, цепочка (последний кадр видео → первый кадр другого шота), сводка по проекту."""

import dataclasses
import subprocess
from pathlib import Path

import pytest
from conftest import JPG, MP4, err, make_shots, set_status, upload
from test_builder import PLAN, generate, model, put_plan, stage_project  # noqa: F401  (фикстуры)

from app import db, files
from app.config import settings

needs_ffmpeg = pytest.mark.skipif(not (settings.ffmpeg and settings.ffprobe), reason="нет ffmpeg/ffprobe")


def _shot(client, project, code="S1", **kw):
    return make_shots(client, project["id"], [{"code": code, "status": "need_frames", **kw}]).json()["created"][0]["id"]


def _state(client, sid):
    s = client.get(f"/api/shots/{sid}").json()
    return tuple((s[k] or {}).get("stale") for k in ("last_frame", "clip"))


def _sql(sql, *args):
    conn = db.connect()
    conn.execute(sql, args)
    conn.close()


# ── Файлы ─────────────────────────────────────────────────────

def test_replacing_first_frame_marks_last_and_clip(human, agent, project):
    sid = _shot(human, project)
    first = upload(human, sid, "first_frame", JPG).json()
    last = upload(human, sid, "last_frame", JPG).json()
    upload(human, sid, "clip", MP4)
    assert last["stale"] is False and _state(human, sid) == (False, False)

    upload(human, sid, "first_frame", JPG)
    s = human.get(f"/api/shots/{sid}").json()
    assert (s["last_frame"]["stale"], s["last_frame"]["stale_reason"]) == (True, "первый кадр заменён")
    assert s["clip"]["stale"] is True and s["status"] == "need_frames"  # статусы сборщик не трогает
    assert {f["kind"] for f in s["files"]} == {"first_frame", "last_frame", "clip"}  # ничего не удалено
    listed = agent.get(f"/api/projects/{project['id']}/shots").json()["items"][0]
    assert listed["clip"]["stale"] is True and listed["first_frame"]["stale"] is None

    human.post(f"/api/files/{first['id']}/make-current")  # вернули прежний первый кадр
    assert _state(human, sid) == (False, False)


def test_first_frame_removed(human, project):
    sid = _shot(human, project)
    first = upload(human, sid, "first_frame", JPG).json()
    upload(human, sid, "clip", MP4)
    human.delete(f"/api/files/{first['id']}")
    s = human.get(f"/api/shots/{sid}").json()
    assert s["clip"]["stale"] is True and s["clip"]["stale_reason"] == "первый кадр убран"


@pytest.mark.parametrize("change", ["upload", "make_current", "delete"])
def test_legacy_files_become_stale_when_first_frame_is_replaced_now(human, project, change):
    sid = _shot(human, project)
    old = upload(human, sid, "first_frame", JPG).json()
    upload(human, sid, "first_frame", JPG)
    upload(human, sid, "last_frame", JPG)
    upload(human, sid, "clip", MP4)
    _sql("UPDATE files SET based_on_first_id = NULL WHERE shot_id = ?", sid)  # как у файлов до сборщика
    assert _state(human, sid) == (None, None)  # неизвестно — не помечаем
    if change == "upload":
        upload(human, sid, "first_frame", JPG)
    elif change == "make_current":
        human.post(f"/api/files/{old['id']}/make-current")
    else:
        current = human.get(f"/api/shots/{sid}").json()["first_frame"]["id"]
        human.delete(f"/api/files/{current}")
    assert _state(human, sid) == (True, True)


def test_last_frame_before_any_first_is_unknown(human, project):
    sid = _shot(human, project)
    upload(human, sid, "last_frame", JPG)
    upload(human, sid, "first_frame", JPG)
    assert _state(human, sid)[0] is None


def _plan(client, sid, mode, base=0, **kw):
    r = client.put(f"/api/shots/{sid}/plan", json={"frame_mode": mode, "base_version": base, **kw})
    assert r.status_code == 200, r.text


def test_last_frame_matters_only_for_first_last_video(human, project):
    sid = _shot(human, project)
    upload(human, sid, "first_frame", JPG)
    last = upload(human, sid, "last_frame", JPG).json()
    _plan(human, sid, "first_last")
    clip = upload(human, sid, "clip", MP4).json()
    assert clip["based_on_last_id"] == last["id"] and clip["stale"] is False
    upload(human, sid, "last_frame", JPG)
    s = human.get(f"/api/shots/{sid}").json()
    assert (s["clip"]["stale"], s["clip"]["stale_reason"]) == (True, "последний кадр заменён")
    human.post(f"/api/files/{last['id']}/make-current")
    assert _state(human, sid)[1] is False
    upload(human, sid, "first_frame", JPG)
    upload(human, sid, "last_frame", JPG)
    assert human.get(f"/api/shots/{sid}").json()["clip"]["stale_reason"] == "первый кадр заменён, последний кадр заменён"


def test_last_frame_removed(human, project):
    sid = _shot(human, project)
    upload(human, sid, "first_frame", JPG)
    last = upload(human, sid, "last_frame", JPG).json()
    _plan(human, sid, "first_last")
    upload(human, sid, "clip", MP4)
    human.delete(f"/api/files/{last['id']}")
    assert human.get(f"/api/shots/{sid}").json()["clip"]["stale_reason"] == "последний кадр убран"


@pytest.mark.parametrize("mode", ["first", "loop", None])
def test_other_modes_ignore_the_last_frame(human, project, mode):
    sid = _shot(human, project)
    upload(human, sid, "first_frame", JPG)
    upload(human, sid, "last_frame", JPG)
    if mode:
        _plan(human, sid, mode)
    clip = upload(human, sid, "clip", MP4).json()
    assert clip["based_on_last_id"] is None
    upload(human, sid, "last_frame", JPG)
    assert _state(human, sid)[1] is False  # видео не по последнему кадру — не устаревает


def test_mode_is_taken_when_the_video_is_made(human, project):
    """Видео сделано по первому кадру, потом план сменили: замена последнего кадра его не трогает. И наоборот."""
    sid = _shot(human, project)
    upload(human, sid, "first_frame", JPG)
    upload(human, sid, "last_frame", JPG)
    _plan(human, sid, "first")
    upload(human, sid, "clip", MP4)
    _plan(human, sid, "first_last", base=1)
    upload(human, sid, "last_frame", JPG)
    assert _state(human, sid)[1] is False
    upload(human, sid, "clip", MP4)  # теперь видео — по последнему кадру
    _plan(human, sid, "first", base=2)
    upload(human, sid, "last_frame", JPG)
    assert _state(human, sid)[1] is True


def test_chain_with_last_frame_counts_as_first_last(human, project):
    x, y = _shot(human, project, "X1"), _shot(human, project, "Y1")
    upload(human, y, "first_frame", JPG)
    last = upload(human, y, "last_frame", JPG).json()
    _plan(human, y, "chain", chain_from=x, chain_with_last=True)
    assert upload(human, y, "clip", MP4).json()["based_on_last_id"] == last["id"]
    _plan(human, y, "chain", base=1, chain_from=x, chain_with_last=False)
    assert upload(human, y, "clip", MP4).json()["based_on_last_id"] is None


def test_accepted_clip_is_marked_but_stays_accepted(human, project):
    sid = _shot(human, project)
    upload(human, sid, "first_frame", JPG)
    upload(human, sid, "clip", MP4)
    set_status(human, sid, "accepted")
    upload(human, sid, "first_frame", JPG)
    s = human.get(f"/api/shots/{sid}").json()
    assert s["clip"]["stale"] is True and s["status"] == "accepted" and Path(s["approved_path"]).is_file()


# ── Цепочка ───────────────────────────────────────────────────

def _video(tmp_path, name, *parts: tuple[str, float], audio: float = 0):
    """Видео из цветных кусков: [("red", 1), ("blue", 1)]; звук длиннее картинки — audio секунд."""
    out = tmp_path / name
    args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for color, sec in parts:
        args += ["-f", "lavfi", "-i", f"color=c={color}:s=64x112:r=25:d={sec}"]
    filters = "".join(f"[{i}:v]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1[v]"
    extra = []
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=duration={audio}"]
        extra = ["-map", f"{len(parts)}:a", "-c:a", "aac"]
    subprocess.run([*args, "-filter_complex", filters, "-map", "[v]", *extra, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True)
    return name, out.read_bytes()


def _color(path: str) -> tuple:
    raw = subprocess.run([settings.ffmpeg, "-v", "error", "-i", path, "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return tuple(raw)


def _is_blue(rgb):
    return rgb[2] > 200 and rgb[0] < 60


@needs_ffmpeg
def test_chain_takes_the_very_last_frame(human, agent, project, tmp_path):
    x, y = _shot(human, project, "X1"), _shot(human, project, "Y1")
    clip = upload(human, x, "clip", _video(tmp_path, "x.mp4", ("red", 2), ("blue", 0.2))).json()
    r = agent.put(f"/api/shots/{y}/plan", json={"frame_mode": "chain", "chain_from": x, "base_version": 0})
    assert r.status_code == 200, r.text
    r = agent.post(f"/api/shots/{y}/chain-frame")
    assert r.status_code == 201, r.text
    f = r.json()
    assert (f["path"], f["original_name"], f["source_code"], f["reused"]) == ("frames/Y1_first_v1.png", "X1_v1_last.png", "X1", False)
    assert _is_blue(_color(f["abs_path"])) and (f["media"]["width"], f["media"]["height"]) == (64, 112)
    assert f["stale"] is False and clip["id"] == human.get(f"/api/shots/{x}").json()["clip"]["id"]  # видео X не тронуто
    s = human.get(f"/api/shots/{y}").json()
    assert s["first_frame"]["id"] == f["id"] and s["status"] == "need_frames"


@needs_ffmpeg
def test_chain_when_audio_is_longer_than_video(human, project, tmp_path):
    x, y = _shot(human, project, "X1"), _shot(human, project, "Y1")
    upload(human, x, "clip", _video(tmp_path, "x.mp4", ("red", 0.6), ("blue", 0.4), audio=4))
    r = human.post(f"/api/shots/{y}/chain-frame", json={"source_shot_id": x})
    assert r.status_code == 201, r.text
    assert _is_blue(_color(r.json()["abs_path"]))


@needs_ffmpeg
def test_chain_goes_stale_with_its_video_and_can_be_redone(human, project, tmp_path):
    x, y = _shot(human, project, "X1"), _shot(human, project, "Y1")
    upload(human, x, "clip", _video(tmp_path, "x.mp4", ("red", 1), ("blue", 0.4)))
    first = human.post(f"/api/shots/{y}/chain-frame", json={"source_shot_id": x}).json()
    again = human.post(f"/api/shots/{y}/chain-frame", json={"source_shot_id": x}).json()
    assert again["reused"] is True and again["id"] == first["id"]  # то же видео — новой версии нет
    upload(human, y, "clip", MP4)
    upload(human, x, "clip", _video(tmp_path, "x2.mp4", ("blue", 1), ("red", 0.4)))
    s = human.get(f"/api/shots/{y}").json()
    assert (s["first_frame"]["stale"], s["first_frame"]["stale_reason"]) == (True, "видео шота X1 заменено")
    redo = human.post(f"/api/shots/{y}/chain-frame", json={"source_shot_id": x}).json()
    s = human.get(f"/api/shots/{y}").json()
    assert redo["version"] == 2 and s["first_frame"]["stale"] is False and _color(redo["abs_path"])[0] > 200
    assert s["clip"]["stale"] is True  # первый кадр Y1 заменён — его видео устарело


def test_chain_errors(human, agent, project):
    x, y = _shot(human, project, "X1"), _shot(human, project, "Y1")
    url = f"/api/shots/{y}/chain-frame"
    r = human.post(url)
    assert r.status_code == 409 and err(r)["code"] == "chain_source_required"
    r = human.post(url, json={"source_shot_id": y})
    assert r.status_code == 400 and err(r)["code"] == "invalid_chain_source"
    r = human.post(url, json={"source_shot_id": x})
    assert r.status_code == 409 and err(r)["code"] == "missing_clip"
    other = human.post("/api/projects", json={"name": "Другой", "folder": "Chain-Other-" + project["folder"]}).json()
    z = _shot(human, other, "Z1")
    r = human.post(url, json={"source_shot_id": z})
    assert r.status_code == 400 and err(r)["code"] == "invalid_chain_source"
    upload(human, x, "clip", MP4)
    set_status(human, y, "need_video")
    r = agent.post(url, json={"source_shot_id": x})
    assert r.status_code == 403 and err(r)["code"] == "upload_not_allowed"
    set_status(human, y, "draft")
    r = human.post(url, json={"source_shot_id": x})  # файл не видео — кадра в нём нет
    assert r.status_code in (409, 424) and err(r)["code"] in ("frame_extract_failed", "ffmpeg_missing")
    assert not list(Path(project["folder_path"]).glob("frames/.chain_*"))  # временного файла не осталось


@needs_ffmpeg
def test_chain_without_ffmpeg(human, project, monkeypatch, tmp_path):
    x, y = _shot(human, project, "X1"), _shot(human, project, "Y1")
    upload(human, x, "clip", _video(tmp_path, "x.mp4", ("blue", 1)))
    monkeypatch.setattr(files, "settings", dataclasses.replace(settings, ffmpeg=None))
    r = human.post(f"/api/shots/{y}/chain-frame", json={"source_shot_id": x})
    assert r.status_code == 409 and err(r)["code"] == "ffmpeg_missing"


# ── Сводка по проекту ─────────────────────────────────────────

def test_project_summary_lists_prompts_and_files(human, agent, model, stage_project):  # noqa: F811
    sid, pid = stage_project["sid"], stage_project["id"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    upload(human, sid, "clip", MP4)
    generate(human, sid, "first")
    generate(human, sid, "video_fl")
    assert agent.get(f"/api/projects/{pid}/stale").json()["count"] == 0
    upload(human, sid, "first_frame", JPG)
    item = agent.get(f"/api/projects/{pid}/stale").json()["items"][0]
    assert item["shot_id"] == sid and item["files"] == [{"kind": "clip", "reason": "первый кадр заменён", "file_id": item["files"][0]["file_id"]}]
    assert [(p["stage"], p["changed"]) for p in item["prompts"]] == [("video_fl", ["первый кадр"])]
    human.patch(f"/api/projects/{pid}", json={"rules": [{"text": "новое"}]})
    item = agent.get(f"/api/projects/{pid}/stale").json()["items"][0]
    assert {p["stage"] for p in item["prompts"]} == {"first", "video_fl"}


def test_migrations_9_and_10_add_columns(tmp_path):
    import sqlite3
    conn = sqlite3.connect(tmp_path / "v8.db", isolation_level=None)
    conn.executescript(db.SCHEMA.replace("    chain_clip_id INTEGER,\n", "").replace("    based_on_last_id INTEGER,\n", ""))
    conn.execute("PRAGMA user_version = 8")
    db.apply_schema(conn)
    assert {"chain_clip_id", "based_on_last_id"} <= {r[1] for r in conn.execute("PRAGMA table_info(files)")}
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION

import ipaddress
from pathlib import Path

import httpx
from conftest import JPG, err, make_shots, upload

from app import files


def _shot(client, project, **kw):
    return make_shots(client, project["id"], [{"code": "S1", "status": "need_frames", **kw}]).json()["created"][0]["id"]


def test_manual_file_with_same_name_is_not_overwritten(agent, project):
    folder = Path(project["folder_path"])
    manual = folder / "frames" / "S1_first_v1.jpg"
    manual.write_bytes(b"manual")
    r = upload(agent, _shot(agent, project), "first_frame")
    assert r.json()["path"] == "frames/S1_first_v2.jpg"
    assert manual.read_bytes() == b"manual"


def test_unsupported_type(agent, project):
    r = upload(agent, _shot(agent, project), "first_frame", ("brief.pdf", b"%PDF"))
    assert r.status_code == 415 and err(r)["code"] == "unsupported_file_type"


def test_unknown_kind(agent, project):
    r = upload(agent, _shot(agent, project), "thumbnail")
    assert r.status_code == 400 and err(r)["details"]["allowed"] == ["first_frame", "last_frame", "clip"]


def test_too_large(agent, project):
    r = upload(agent, _shot(agent, project), "first_frame", ("big.jpg", b"0" * (6 * 1024 * 1024)))
    assert r.status_code == 413 and err(r)["code"] == "file_too_large"


def test_serve_file_with_range(agent, project):
    f = upload(agent, _shot(agent, project), "first_frame").json()
    assert agent.get(f["url"]).content == JPG[1]
    r = agent.get(f["url"], headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == JPG[1][:10]


def test_history_and_make_current(human, agent, project):
    sid = _shot(human, project)
    v1 = upload(human, sid, "first_frame").json()
    upload(human, sid, "first_frame")
    history = human.get(f"/api/shots/{sid}/files").json()["items"]
    assert [(h["version"], h["current"]) for h in history] == [(2, True), (1, False)]
    assert agent.post(f"/api/files/{v1['id']}/make-current").status_code == 403
    assert human.post(f"/api/files/{v1['id']}/make-current").status_code == 200
    assert human.get(f"/api/shots/{sid}").json()["first_frame"]["version"] == 1


def test_delete_file_falls_back_to_previous(human, agent, project):
    sid = _shot(human, project)
    upload(human, sid, "first_frame")
    v2 = upload(human, sid, "first_frame").json()
    assert agent.delete(f"/api/files/{v2['id']}").status_code == 403
    assert human.delete(f"/api/files/{v2['id']}").status_code == 200
    assert human.get(f"/api/shots/{sid}").json()["first_frame"]["version"] == 1
    assert Path(v2["abs_path"]).is_file()  # на диске файл остался


def test_url_to_local_network_blocked(agent, project):
    r = agent.post(f"/api/shots/{_shot(agent, project)}/files",
                   json={"kind": "first_frame", "url": "http://127.0.0.1:8765/api/health"})
    assert r.status_code == 400 and err(r)["code"] == "url_not_allowed"


def _public_dns(monkeypatch):
    monkeypatch.setattr(files, "_resolve", lambda host: [
        ipaddress.ip_address("93.184.216.34") if host == "cdn.example" else ipaddress.ip_address(host)])


def test_url_download(agent, project, monkeypatch):
    _public_dns(monkeypatch)
    monkeypatch.setattr(files, "_transport", httpx.MockTransport(
        lambda req: httpx.Response(200, content=JPG[1], headers={"content-type": "image/jpeg"})))
    r = agent.post(f"/api/shots/{_shot(agent, project)}/files",
                   json={"kind": "first_frame", "url": "https://cdn.example/render/abc123"})
    assert r.status_code == 201, r.text
    assert r.json()["path"] == "frames/S1_first_v1.jpg"


def test_redirect_to_local_network_blocked(agent, project, monkeypatch):
    _public_dns(monkeypatch)
    monkeypatch.setattr(files, "_transport", httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"location": "http://127.0.0.1/secret.jpg"})))
    r = agent.post(f"/api/shots/{_shot(agent, project)}/files",
                   json={"kind": "first_frame", "url": "https://cdn.example/x.jpg"})
    assert r.status_code == 400 and err(r)["code"] == "url_not_allowed"


def test_csv_opens_in_russian_excel(human, project):
    make_shots(human, project["id"], [{"code": "A1", "tc_start": "0:00", "tc_end": "0:21.5",
                                       "description": "Бабушка у стола", "cost_credits": 12.5}])
    r = human.get(f"/api/projects/{project['id']}/export/table.csv")
    assert r.content.startswith(b"\xef\xbb\xbf")  # BOM
    lines = r.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("№;Код;Начало;Конец;Длительность, с")
    assert "Бабушка у стола" in lines[1] and "21,5" in lines[1] and "12,5" in lines[1]


def test_download_gives_original_bytes_and_service_name(human, agent, project):
    sid = _shot(agent, project)
    f = upload(agent, sid, "first_frame", ("Мой кадр (финал).JPEG", JPG[1])).json()
    r = agent.get(f"/api/files/{f['id']}/download")
    assert r.status_code == 200 and r.content == JPG[1] and r.headers["content-type"] == "image/jpeg"
    assert r.headers["content-disposition"] == 'attachment; filename="S1_first_v1.jpg"'
    assert agent.get(f"/api/shots/{sid}").json()["first_frame"]["original_name"] == "Мой кадр (финал).JPEG"  # исходное имя хранится
    assert agent.get(f["url"]).headers["content-disposition"].startswith("inline")
    human.delete(f"/api/files/{f['id']}")
    assert agent.get(f"/api/files/{f['id']}/download").status_code == 404


def test_download_names_for_every_kind():
    name = files.download_name
    assert name("F6", "first_frame", 1, Path("/x/frames/OLD_first_v1.JPG")) == "F6_first_v1.jpg"
    assert name("F6", "last_frame", 3, Path("/x/a.png")) == "F6_last_v3.png"
    assert name("F6", "clip", 2, Path("/x/b.mp4")) == "F6_video_v2.mp4"


def test_reference_download(human, project):
    folder = Path(project["folder_path"]) / "_inputs"
    (folder / "Лицо Билла.png").write_bytes(b"PNG-ORIGINAL")
    r = human.get(f"/api/projects/{project['id']}/raw/_inputs/%D0%9B%D0%B8%D1%86%D0%BE%20%D0%91%D0%B8%D0%BB%D0%BB%D0%B0.png", params={"download": 1})
    assert r.content == b"PNG-ORIGINAL" and r.headers["content-disposition"].startswith("attachment")
    r = human.get(f"/api/projects/{project['id']}/raw/_inputs/%D0%9B%D0%B8%D1%86%D0%BE%20%D0%91%D0%B8%D0%BB%D0%BB%D0%B0.png")
    assert r.headers["content-disposition"].startswith("inline")

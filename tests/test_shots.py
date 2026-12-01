from conftest import err, make_shots


def test_code_case_kept_but_unique_ignoring_case(agent, project):
    r = make_shots(agent, project["id"], [{"code": "D3a"}, {"code": "D15b"}])
    assert [s["code"] for s in r.json()["created"]] == ["D3a", "D15b"]
    r = make_shots(agent, project["id"], [{"code": "d3A"}])
    assert r.status_code == 409 and err(r)["details"]["codes"] == ["d3A"]
    r = make_shots(agent, project["id"], [{"code": "X1"}, {"code": "x1"}])
    assert r.status_code == 400 and err(r)["code"] == "duplicate_code_in_request"


def test_batch_create_normalizes_fields(agent, project):
    r = make_shots(agent, project["id"], [
        {"code": "A1", "tc_start": "0:00", "tc_end": "0:21", "shot_type": "A-roll", "voiceover_text": "Hello"},
        {"code": "Р2", "tc_start": "21", "tc_end": "00:27,50", "shot_type": "перебивка"},  # «Р» — кириллица
    ])
    assert r.status_code == 201, r.text
    a1, p2 = r.json()["created"]
    assert [a1["code"], p2["code"]] == ["A1", "P2"]
    assert [a1["position"], p2["position"]] == [1, 2]
    assert (a1["tc_end"], a1["duration_sec"]) == ("00:21.00", 21.0)
    assert (p2["shot_type"], p2["tc_end"], p2["duration_sec"]) == ("b_roll", "00:27.50", 6.5)
    assert a1["status"] == "draft" and a1["status_label"] == "Черновик"
    assert a1["created_by"] == "test-agent"


def test_bare_list_and_single_object(agent, project):
    url = f"/api/projects/{project['id']}/shots"
    assert agent.post(url, json=[{"code": "L1"}]).json()["count"] == 1
    assert agent.post(url, json={"code": "S1"}).json()["count"] == 1


def test_duplicate_codes_and_on_conflict(agent, project):
    pid = project["id"]
    make_shots(agent, pid, [{"code": "A1"}])
    r = make_shots(agent, pid, [{"code": "A1"}])
    assert r.status_code == 409
    assert err(r)["code"] == "duplicate_code" and err(r)["details"]["codes"] == ["A1"]
    assert make_shots(agent, pid, [{"code": "A1"}], on_conflict="skip").json()["skipped"] == ["A1"]
    r = make_shots(agent, pid, [{"code": "A1", "description": "крупно"}], on_conflict="update")
    assert r.json()["updated"][0]["description"] == "крупно"


def test_bad_timecode_names_the_shot(agent, project):
    r = make_shots(agent, project["id"], [{"code": "X1"}, {"code": "X2", "tc_start": "abc"}])
    assert r.status_code == 400
    assert err(r)["code"] == "invalid_timecode"
    assert err(r)["message"].startswith("Шот №2")


def test_end_before_start(agent, project):
    r = make_shots(agent, project["id"], [{"code": "X1", "tc_start": "0:30", "tc_end": "0:20"}])
    assert r.status_code == 400


def test_typo_gets_suggestion(agent, project):
    r = make_shots(agent, project["id"], [{"code": "X1", "promt_first": "кухня"}])
    assert r.status_code == 422
    assert err(r)["details"]["problems"][0]["did_you_mean"] == "prompt_first"


def test_agent_create_status_limited(agent, project):
    r = make_shots(agent, project["id"], [{"code": "X1", "status": "accepted"}])
    assert r.status_code == 403
    assert err(r)["code"] == "forbidden_status_on_create"
    r = make_shots(agent, project["id"], [{"code": "X2", "status": "Нужны кадры"}])
    assert r.json()["created"][0]["status"] == "need_frames"


def test_patch_writes_journal(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    r = agent.patch(f"/api/shots/{sid}", json={"description": "Бабушка у стола", "prompt_first": "warm kitchen"})
    assert r.status_code == 200
    j = agent.get(f"/api/shots/{sid}/journal").json()["items"]
    changes = {e["field"]: (e["actor"], e["old"], e["new"]) for e in j if e["action"] == "update"}
    assert changes["description"] == ("test-agent", None, "Бабушка у стола")
    assert changes["prompt_first"] == ("test-agent", None, "warm kitchen")


def test_patch_cannot_change_status_or_position(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    r = agent.patch(f"/api/shots/{sid}", json={"status": "accepted"})
    assert r.status_code == 400 and err(r)["code"] == "use_status_endpoint"
    r = agent.patch(f"/api/shots/{sid}", json={"position": 5})
    assert r.status_code == 400 and err(r)["code"] == "use_order_endpoint"


def test_agent_cannot_change_code(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    assert agent.patch(f"/api/shots/{sid}", json={"code": "A9"}).status_code == 403


def test_filters_and_search(agent, project):
    pid = project["id"]
    make_shots(agent, pid, [
        {"code": "A1", "shot_type": "a_roll", "description": "Бабушка с ИНДЕЙКОЙ"},
        {"code": "P2", "shot_type": "b_roll", "status": "need_frames"},
        {"code": "P3", "shot_type": "b_roll", "assignee": "grokbot"},
    ])
    codes = lambda qs: [s["code"] for s in agent.get(f"/api/projects/{pid}/shots?{qs}").json()["items"]]  # noqa: E731
    assert codes("status=need_frames") == ["P2"]
    assert codes("status=Черновик") == ["A1", "P3"]
    assert codes("type=b_roll") == ["P2", "P3"]
    assert codes("assignee=GrokBot") == ["P3"]
    assert codes("q=индейк") == ["A1"]


def test_insert_at_position(agent, project):
    pid = project["id"]
    make_shots(agent, pid, [{"code": "A"}, {"code": "B"}])
    make_shots(agent, pid, [{"code": "C", "position": 1}])
    items = agent.get(f"/api/projects/{pid}/shots").json()["items"]
    assert [(s["code"], s["position"]) for s in items] == [("C", 1), ("A", 2), ("B", 3)]


def test_claim_blocks_other_agent(agent, other_agent, project):
    pid = project["id"]
    sid = make_shots(agent, pid, [{"code": "A1", "status": "need_frames"}]).json()["created"][0]["id"]
    r = agent.post(f"/api/shots/{sid}/claim")
    assert r.status_code == 200 and r.json()["claimed_by"] == "test-agent" and r.json()["minutes"] == 30

    r = other_agent.patch(f"/api/shots/{sid}", json={"description": "x"})
    assert r.status_code == 409 and err(r)["code"] == "shot_claimed" and "test-agent" in err(r)["message"]
    assert other_agent.post(f"/api/shots/{sid}/claim").status_code == 409
    assert other_agent.get(f"/api/projects/{pid}/shots?available=true").json()["count"] == 0
    assert agent.get(f"/api/projects/{pid}/shots?available=true").json()["count"] == 1

    assert agent.post(f"/api/shots/{sid}/release").json()["released"] is True
    assert other_agent.post(f"/api/shots/{sid}/claim").status_code == 200


def test_agent_cannot_delete_shot(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    r = agent.delete(f"/api/shots/{sid}")
    assert r.status_code == 403
    assert "удаление только через интерфейс" in err(r)["how_to_fix"]


def test_human_delete_renumbers(human, project):
    pid = project["id"]
    ids = [s["id"] for s in make_shots(human, pid, [{"code": "A"}, {"code": "B"}, {"code": "C"}]).json()["created"]]
    assert human.delete(f"/api/shots/{ids[1]}").status_code == 200
    items = human.get(f"/api/projects/{pid}/shots").json()["items"]
    assert [(s["code"], s["position"]) for s in items] == [("A", 1), ("C", 2)]


def test_reorder_is_human_only(human, agent, project):
    pid = project["id"]
    ids = [s["id"] for s in make_shots(human, pid, [{"code": "A"}, {"code": "B"}, {"code": "C"}]).json()["created"]]
    assert agent.put(f"/api/projects/{pid}/order", json={"shot_ids": ids[::-1]}).status_code == 403
    r = human.put(f"/api/projects/{pid}/order", json={"shot_ids": ids[::-1]})
    assert [s["code"] for s in r.json()["items"]] == ["C", "B", "A"]
    r = human.put(f"/api/projects/{pid}/order", json={"shot_ids": ids[:2]})
    assert r.status_code == 400 and err(r)["code"] == "order_mismatch"


def test_comments_and_qa(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    assert agent.post(f"/api/shots/{sid}/comments", json={"text": "фон темноват"}).status_code == 201
    r = agent.post(f"/api/shots/{sid}/comments", json={"text": "QA", "qa": {"fingers": False, "Руки": True}})
    assert r.json()["kind"] == "qa"
    assert agent.get(f"/api/shots/{sid}").json()["qa"] == {"fingers": False, "hands": True}
    assert agent.post(f"/api/shots/{sid}/comments", json={}).status_code == 400
    assert agent.get(f"/api/shots/{sid}/comments").json()["count"] == 2


def test_full_shot_shows_next_steps(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    assert agent.get(f"/api/shots/{sid}").json()["allowed_statuses"] == ["need_frames"]

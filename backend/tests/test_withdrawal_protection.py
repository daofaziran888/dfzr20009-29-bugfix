"""工坊撤回与谱系保护回归：名录与谱系必须收到一致的保护结果。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SEED_ROWS
from app.store import store

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_db(monkeypatch):
    tmpdir = tempfile.mkdtemp()
    db_path = f"{tmpdir}/test_workbench.sqlite3"
    monkeypatch.setenv("WORKBENCH_DB", db_path)
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(p))
    db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
    db.executemany(
        "INSERT OR IGNORE INTO modules VALUES (?,?)",
        [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
    )
    db.commit()
    db.close()
    store.path = p
    store.active.set(None)
    store.__init__()
    yield


def act(module: str, entry_id: int, action: str, **params):
    return client.post(f"/api/{module}/{entry_id}/actions", json={"action": action, **params})


def test_workshop_withdraw_with_protected_apprentice_stays_pending():
    """名录撤回后，旗下仍有在册学徒的谱系不能被标成已撤回。"""
    resp = act("workshop", 1, "撤回记录")
    assert resp.json()["ok"] is True

    workshop = store.find("workshop", 1)
    root = store.find("lineage", 1)
    branch = store.find("lineage", 4)
    assert workshop["status"] == "撤回中"
    assert root["status"] == "撤回中"
    assert branch["status"] == "撤回中"
    # 不能出现“谱系已撤回、学徒还在册”的错位
    assert branch["status"] != "已撤回"
    assert "withdrawal_receipt" not in workshop


def test_workshop_withdraw_blocked_by_single_protected_lineage():
    """批量撤回不能使仍有在册学徒的单个谱系失去有效师承。"""
    resp = act("workshop", 1, "撤回记录")
    assert resp.json()["ok"] is True
    # 王小明仍在谱系 4 在册，师承关系保留
    apprentice = store.find("apprentice", 1)
    assert apprentice["status"] == "已确认"
    assert apprentice["lineage_id"] == 4
    assert store.find("lineage", 4)["status"] == "撤回中"


def test_transfer_then_original_withdraw_completes_both_nodes():
    """在工坊工作台撤回 W1，同时在谱系列表为最后一个学徒改隶。"""
    before = act("workshop", 1, "撤回记录")
    assert before.json()["ok"] is True
    workshop = store.find("workshop", 1)
    assert workshop["status"] == "撤回中"

    transferred = act(
        "apprentice", 1, "改隶", target_lineage_id=3,
    )
    assert transferred.status_code == 200
    assert transferred.json()["ok"] is True, transferred.json()

    # 学徒落到新谱系，原谱系不再有在册学徒
    apprentice = store.find("apprentice", 1)
    assert apprentice["lineage_id"] == 3
    assert apprentice["status"] == "已确认"
    assert apprentice["transfer_state"] == "已转出"
    assert apprentice["transferred_from_lineage_id"] == 4

    # 原撤回推进结案：两条分支（有学徒的分脉与无学徒的根节点）一起撤回
    workshop_after = store.find("workshop", 1)
    assert workshop_after["status"] == "已撤回"
    assert workshop_after["withdrawal_receipt"].startswith("工坊 景德镇青花工坊 已完成撤回")
    for node in store.cross_ref("lineage", "workshop_id", 1):
        assert node["status"] == "已撤回"

    # 成功后不删除工坊、谱系和已经完成的授徒记录
    assert store.find("workshop", 1) is not None
    assert store.find("lineage", 4) is not None
    assert store.find("apprentice", 1)["登记编号"] == "APPR-0001"
    assert store.find("apprentice", 1)["status"] == "已确认"
    assert store.find("apprentice", 1)["transfer_state"] == "已转出"


def test_second_branch_without_transfer_also_closes():
    """另一条不需迁出学徒的分支随整批撤回一起结案。"""
    act("workshop", 1, "撤回记录")
    act("apprentice", 1, "改隶", target_lineage_id=3)
    for node in store.cross_ref("lineage", "workshop_id", 1):
        assert node["status"] == "已撤回"
        assert node.get("withdrawal_state") == "已撤回"


def test_register_branch_after_completed_withdrawal_and_requery_lineage():
    """撤回结案后再登记分支：回查旧入门关系仍能找到已转出的学徒。"""
    act("workshop", 1, "撤回记录")
    act("apprentice", 1, "改隶", target_lineage_id=3)

    created = client.post("/api/lineage", json={
        "values": {
            "师承关系": "景德镇青花第三→第四代", "代际层数": "1", "入门年份": "2026",
            "掌门人": "李宗仁", "workshop_id": 2, "parent_lineage_id": 4,
        }
    })
    # 父谱系 4 已撤回，不能在其下继续登记；旧关系仍可在授徒记录中回查
    assert created.status_code == 200
    assert created.json()["ok"] is False

    old = store.find("apprentice", 1)
    assert old["transferred_from_lineage_id"] == 4
    assert old["lineage_id"] == 3


def test_abandon_pending_withdrawal_then_reenter_from_original_lineage():
    """另开一次撤回，完成一名学徒改隶后放弃本次撤回，再到原谱系办理新入门。"""
    # 这次用谱系 2 / 工坊 2：谱系 2 上除陈小红外还有刚入门学徒，改隶其一后仍留待处理
    assert store.find("apprentice", 2)["lineage_id"] == 2
    fresh = client.post("/api/apprentice", json={
        "values": {"学员姓名": "小苏", "入门时间": "2026-02-01", "所学技艺": "苏绣劈丝",
                    "lineage_id": 2, "technique_id": 3}
    })
    assert fresh.json()["ok"] is True, fresh.json()
    new_id = fresh.json()["entry"]["id"]
    assert act("apprentice", new_id, "登记学徒").json()["ok"] is True

    act("workshop", 2, "撤回记录")
    assert store.find("workshop", 2)["status"] == "撤回中"

    moved = act("apprentice", 2, "改隶", target_lineage_id=3)
    assert moved.json()["ok"] is True, moved.json()
    assert store.find("apprentice", 2)["lineage_id"] == 3
    # 小苏仍在原谱系，撤回尚未结案
    assert store.find("workshop", 2)["status"] == "撤回中"

    abandoned = act("workshop", 2, "放弃撤回")
    assert abandoned.json()["ok"] is True, abandoned.json()
    # 放弃撤回恢复到原状态，已经转出的学徒不会被自动接回
    assert store.find("workshop", 2)["status"] == "已确认"
    assert store.find("lineage", 2)["status"] == "已确认"
    assert store.find("apprentice", 2)["lineage_id"] == 3
    assert store.find("apprentice", 2)["status"] == "已确认"

    # 原谱系重新办理新入门：再登记并确认一名学徒
    another = client.post("/api/apprentice", json={
        "values": {"学员姓名": "小绣", "入门时间": "2026-03-01", "所学技艺": "苏绣劈丝",
                    "lineage_id": 2, "technique_id": 3}
    })
    assert another.json()["ok"] is True, another.json()
    another_id = another.json()["entry"]["id"]
    assert act("apprentice", another_id, "登记学徒").json()["ok"] is True

    # 已经转出的学徒仍留在新谱系，不被接回
    assert store.find("apprentice", 2)["lineage_id"] == 3
    assert store.find("apprentice", 2)["status"] == "已确认"


def test_concurrent_withdraw_and_transfer_do_not_desync():
    """工坊工作台撤回 W1 的同时，谱系列表为最后一个学徒改隶：结果必须一致。"""
    from concurrent.futures import ThreadPoolExecutor
    from app.services import service_for
    from app.services.action_context import reset_action_payload, set_action_payload

    def withdraw():
        return service_for("workshop").run_action(1, "撤回记录")

    def transfer():
        token = set_action_payload({"target_lineage_id": 3})
        try:
            return service_for("apprentice").run_action(1, "改隶")
        finally:
            reset_action_payload(token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda fn: fn(), [withdraw, transfer]))
    assert all(result[0] is not None for result in results), results

    apprentice = store.find("apprentice", 1)
    workshop = store.find("workshop", 1)
    nodes = store.cross_ref("lineage", "workshop_id", 1)
    # 学徒已转出，因此撤回必然可以结案；名录与谱系状态保持一致
    assert apprentice["lineage_id"] == 3
    assert workshop["status"] == "已撤回"
    assert all(node["status"] == "已撤回" for node in nodes)
    assert all(node.get("withdrawal_state") == "已撤回" for node in nodes)
    # 不会出现“谱系已撤回但学徒还挂在原谱系”的错位
    assert not any(node["id"] == apprentice["lineage_id"] for node in nodes)


def test_lineage_cannot_be_withdrawn_while_protected_apprentice_exists():
    resp = act("lineage", 4, "撤回记录")
    assert resp.json()["ok"] is False
    assert store.find("lineage", 4)["status"] == "已确认"


def test_apprentice_withdraw_also_advances_original_withdrawal():
    """最后一名在册学徒按撤回处理，也能推进原工坊撤回。"""
    act("workshop", 1, "撤回记录")
    assert store.find("workshop", 1)["status"] == "撤回中"
    resp = act("apprentice", 1, "撤回记录")
    assert resp.json()["ok"] is True
    assert store.find("apprentice", 1)["status"] == "已撤回"
    assert store.find("workshop", 1)["status"] == "已撤回"
    for node in store.cross_ref("lineage", "workshop_id", 1):
        assert node["status"] == "已撤回"


def test_lineage_cannot_close_ahead_of_pending_workshop():
    """工坊撤回未结案时，旗下无学徒的谱系也不能先被判成已撤回。"""
    act("workshop", 1, "撤回记录")
    resp = act("lineage", 1, "撤回记录")
    assert resp.json()["ok"] is False
    assert store.find("lineage", 1)["status"] == "撤回中"
    assert store.find("workshop", 1)["status"] == "撤回中"


def test_transfer_rejects_unconfirmed_target_lineage():
    act("workshop", 1, "撤回记录")
    resp = act("apprentice", 1, "改隶", target_lineage_id=5)
    assert resp.json()["ok"] is False
    assert "尚未确认" in resp.json()["message"]
    assert store.find("apprentice", 1)["lineage_id"] == 4
    assert store.find("workshop", 1)["status"] == "撤回中"


def test_abandon_only_when_withdrawal_pending():
    resp = act("workshop", 1, "放弃撤回")
    assert resp.json()["ok"] is False
    assert "没有未结案的撤回请求" in resp.json()["message"]


def test_abandon_does_not_reattach_transferred_apprentice():
    act("workshop", 1, "撤回记录")
    act("apprentice", 1, "改隶", target_lineage_id=3)
    # 此时撤回已结案（最后一个学徒已转出），放弃应被拒绝
    resp = act("workshop", 1, "放弃撤回")
    assert resp.json()["ok"] is False
    assert store.find("apprentice", 1)["lineage_id"] == 3

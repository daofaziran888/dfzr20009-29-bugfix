"""工坊撤回与谱系保护共用的判定逻辑。

约定：
- 工坊撤回是整批（原子）的：只要旗下还有任意一个“需保留的在册学徒”未处理，
  工坊和全部谱系节点都停在 ``撤回中``，不会出现“谱系先被判撤回、学徒却还在册”的错位。
- 需保留的在册学徒 = 已确认、仍挂在该谱系下、尚未完成改隶（转出）的学徒。
- 撤回完成后工坊与谱系进入 ``已撤回``；放弃撤回则恢复请求前的状态，
  已经转出的学徒留在新谱系，不会被自动接回。
"""
from __future__ import annotations

from typing import Any

WITHDRAWING = "撤回中"
WITHDRAWN = "已撤回"
ABANDONED = "已放弃"
CONFIRMED = "已确认"
TRANSFERRED = "已转出"


def protected_apprentices(
    apprentice_rows: list[dict[str, Any]], lineage_ids: set[int]
) -> list[dict[str, Any]]:
    """返回某个谱系范围内仍需保留的有效在册学徒。"""
    return [
        row for row in apprentice_rows
        if row.get("status") == CONFIRMED
        and row.get("lineage_id") in lineage_ids
    ]


def workshop_lineage_nodes(
    lineage_rows: list[dict[str, Any]], workshop_id: int
) -> list[dict[str, Any]]:
    return [row for row in lineage_rows if row.get("workshop_id") == workshop_id]


def evaluate_withdrawal(
    lineage_rows: list[dict[str, Any]],
    apprentice_rows: list[dict[str, Any]],
    workshop_id: int,
) -> list[dict[str, Any]]:
    """按在册学徒的保护结果，逐个谱系节点给出工坊撤回裁决。"""
    verdicts = []
    for node in workshop_lineage_nodes(lineage_rows, workshop_id):
        protected = protected_apprentices(apprentice_rows, {node["id"]})
        verdicts.append({
            "node": node,
            "protected": protected,
            "blocked": bool(protected),
        })
    return verdicts


def mark_pending(entry: dict[str, Any], verdicts: list[dict[str, Any]]) -> None:
    """撤回未结案：工坊与全部相关谱系统一停在撤回中，不动任何有效师承。"""
    entry.setdefault("withdrawal_previous_status", entry.get("status"))
    entry["status"] = WITHDRAWING
    entry["withdrawal_state"] = WITHDRAWING
    entry["pending"] = True
    entry["abnormal"] = False
    for verdict in verdicts:
        node = verdict["node"]
        node.setdefault("withdrawal_previous_status", node.get("status"))
        node["status"] = WITHDRAWING
        node["withdrawal_state"] = WITHDRAWING
        node["pending"] = True
        node["abnormal"] = False
        node["protected_apprentice_count"] = len(verdict["protected"])
        node["protected_apprentices"] = [a.get("学员姓名", "") for a in verdict["protected"]]


def complete_withdrawal(
    entry: dict[str, Any], verdicts: list[dict[str, Any]], receipt: str
) -> str:
    """全部在册关系处理后，整批撤回落定，并保留历史授徒记录。"""
    entry["withdrawal_state"] = WITHDRAWN
    entry["status"] = WITHDRAWN
    entry["pending"] = False
    entry["abnormal"] = True
    entry["withdrawal_receipt"] = receipt
    for verdict in verdicts:
        node = verdict["node"]
        node["withdrawal_state"] = WITHDRAWN
        node["status"] = WITHDRAWN
        node["pending"] = False
        node["abnormal"] = True
        node["protected_apprentice_count"] = 0
        node["protected_apprentices"] = []
    return receipt


def abandon_withdrawal(entry: dict[str, Any], lineage_rows: list[dict[str, Any]]) -> None:
    """放弃尚未结案的撤回请求：只恢复工坊与谱系状态，不碰已转出的学徒。"""
    for node in workshop_lineage_nodes(lineage_rows, entry["id"]):
        if node.get("withdrawal_state") in (WITHDRAWING, ABANDONED):
            node["status"] = node.get("withdrawal_previous_status", CONFIRMED)
            node["withdrawal_state"] = ABANDONED
            node["pending"] = False
            node["abnormal"] = False
            node["protected_apprentice_count"] = 0
            node["protected_apprentices"] = []
    entry["status"] = entry.get("withdrawal_previous_status", CONFIRMED)
    entry["withdrawal_state"] = ABANDONED
    entry["pending"] = False
    entry["abnormal"] = False
    entry.pop("withdrawal_receipt", None)


def abandon_workshop(workshop: dict[str, Any], lineage_rows: list[dict[str, Any]]) -> None:
    """工坊撤回请求在未结案时被放弃，谱系恢复可认证状态。"""
    abandon_withdrawal(workshop, lineage_rows)


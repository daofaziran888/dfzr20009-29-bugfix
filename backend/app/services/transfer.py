"""学徒改隶（转出）的共享流程：学徒、谱系、工坊三个模块在同一事务内推进。"""
from __future__ import annotations

from typing import Any

from app.services import protection
from app.store import store

TRANSFER_ACTIONS = {"改隶", "改隶学徒", "转出", "转出学徒", "办理改隶"}


def _target_lineage_id(payload_value) -> int | None:
    raw = payload_value(
        "target_lineage_id", "目标谱系ID", "目标谱系", "改隶目标谱系", "lineage_id", "谱系ID",
    )
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def perform_transfer(
    apprentice: dict[str, Any], payload_value
) -> tuple[dict[str, Any] | None, str]:
    """把学徒改隶到目标谱系；成功后如原工坊撤回在途，则推进原撤回。"""
    target_id = _target_lineage_id(payload_value)
    if target_id is None:
        return None, "缺少改隶目标谱系，请选择目标谱系后再改隶"
    current_id = apprentice.get("lineage_id")
    if not current_id:
        return None, "学徒未关联谱系，无法改隶"
    if target_id == current_id:
        return None, "目标谱系与当前谱系相同，无需改隶"
    if apprentice.get("status") != protection.CONFIRMED:
        return None, (
            f"学徒 {apprentice.get('学员姓名', '')} 状态为 {apprentice.get('status', '')}，"
            "只有在册学徒可以改隶"
        )
    target = store.find("lineage", target_id)
    if target is None:
        return None, f"目标谱系ID {target_id} 不存在"
    if target.get("status") != protection.CONFIRMED:
        return None, f"目标谱系 {target.get('师承关系', '')} 尚未确认，无法接收学徒"

    original_node = store.find("lineage", current_id)
    apprentice["transferred_from_lineage_id"] = current_id
    apprentice["transferred_to_lineage_id"] = target_id
    apprentice["lineage_id"] = target_id
    # 学徒仍是在册状态，只是归属从原谱系转到新谱系；转出记录保留以便回查旧入门关系。
    apprentice["transfer_state"] = protection.TRANSFERRED
    apprentice["转出状态"] = protection.TRANSFERRED
    apprentice["status"] = protection.CONFIRMED
    apprentice["pending"] = False
    apprentice["abnormal"] = False

    message = f"学徒 {apprentice.get('学员姓名', '')} 已改隶至谱系 {target.get('师承关系', '')}"
    if original_node is not None and original_node.get("workshop_id"):
        advance = advance_workshop_withdrawal(original_node["workshop_id"])
        if advance:
            message = f"{message}；{advance}"
    return apprentice, message


def advance_workshop_withdrawal(workshop_id: int) -> str:
    """学徒转出后回查原工坊：所有在册关系都已处理才给出撤回回执。"""
    workshop = store.find("workshop", workshop_id)
    if workshop is None:
        return ""
    lineage_rows = store.rows("lineage")
    apprentices = store.rows("apprentice")
    nodes = protection.workshop_lineage_nodes(lineage_rows, workshop_id)
    if workshop.get("withdrawal_state") != protection.WITHDRAWING:
        return ""
    remaining = protection.protected_apprentices(apprentices, {n["id"] for n in nodes})
    for node in nodes:
        node["protected_apprentice_count"] = len(
            protection.protected_apprentices(apprentices, {node["id"]}))
    if remaining:
        workshop["protected_apprentice_count"] = len(remaining)
        workshop["protected_apprentices"] = [a.get("学员姓名", "") for a in remaining]
        return (
            f"工坊撤回尚未结案，仍有在册学徒 {remaining[0].get('学员姓名', '')} "
            f"等{len(remaining)}人未转出"
        )
    verdicts = protection.evaluate_withdrawal(lineage_rows, apprentices, workshop_id)
    return protection.complete_withdrawal(
        workshop, verdicts,
        f"工坊 {workshop.get('工坊名称', '')} 已完成撤回，所属 {len(verdicts)} 个谱系节点同步结案",
    )

"""谱系脉络领域服务：认证谱系时校验关联工坊存在，子节点需关联父节点。

谱系撤回按“在册学徒的保护结果”裁决：只要还存在需保留的在册学徒，谱系就不能被
单独判成已撤回；工坊撤回也据此同步停在撤回中，避免名录与谱系出现不一致。
"""
from __future__ import annotations

from typing import Any

from app.services import protection
from app.services.base import BaseModuleService
from app.store import store


class LineageService(BaseModuleService):
    MODULE = "lineage"
    ENTITY = "谱系节点"
    OPERATION_TERM = "认证谱系"
    ACTION_HOLD = None
    LIST_FIELDS = ["师承关系", "代际层数", "入门年份", "掌门人", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["师承关系", "代际层数", "入门年份"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"认证谱系": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 校验关联工坊是否存在
        workshop_id = values.get("workshop_id")
        if workshop_id is not None:
            w_id = int(workshop_id) if not isinstance(workshop_id, int) else workshop_id
            w = store.find("workshop", w_id)
            if w is None:
                return None, [f"关联工坊ID {workshop_id} 不存在"]
            if w.get("status") == "已撤回":
                return None, [f"关联工坊 {w.get('工坊名称', '')} 已被撤回，无法创建谱系"]
        # 校验父节点
        parent_id = values.get("parent_lineage_id")
        if parent_id is not None:
            p_id = int(parent_id) if not isinstance(parent_id, int) else parent_id
            parent = store.find("lineage", p_id)
            if parent is None:
                return None, [f"父谱系节点ID {parent_id} 不存在"]
            if parent.get("status") != "已确认":
                return None, [f"父谱系节点 {parent.get('师承关系', '')} 尚未确认"]
        return super()._create_entry(values)

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.transaction(["lineage", "apprentice", "workshop"]):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        # 工坊撤回尚未结案时，旗下的谱系（无论本节点还有没有学徒）都不能先行结案
        workshop = store.find("workshop", entry.get("workshop_id")) if entry.get("workshop_id") else None
        workshop_pending = bool(
            workshop and workshop.get("withdrawal_state") == protection.WITHDRAWING
        )
        if (action in ("撤回记录", "放弃撤回")
                and entry.get("withdrawal_state") == protection.WITHDRAWING):
            return self._withdrawal_related(entry, action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        # 撤回谱系时按在册学徒的保护结果裁决：尚有在册学徒则不得单独撤回
        if action == "撤回记录":
            apprentices = store.rows("apprentice")
            protected = protection.protected_apprentices(apprentices, {entry_id})
            if protected:
                return None, (
                    f"谱系节点 {entry_id} 下有在册学徒 {protected[0].get('学员姓名', '')} "
                    f"等{len(protected)}人，存在已确认学徒，仍需保留有效师承，无法撤回"
                )
            # 工坊撤回尚未结案时，谱系不能先于工坊单独结案，避免名录与谱系状态错位
            if workshop_pending:
                return None, (
                    f"关联工坊 {workshop.get('工坊名称', '')} 撤回尚未结案，"
                    "谱系节点须随工坊整批结案，暂不能单独撤回"
                )
            entry["status"] = target
            entry["pending"] = False
            entry["abnormal"] = action in self.NEGATIVE_ACTIONS
            entry["withdrawal_state"] = protection.WITHDRAWN
            return entry, f"{self.ENTITY}已{action}"

        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "认证谱系" and entry.get("withdrawal_state") == protection.ABANDONED:
            entry.pop("withdrawal_state", None)
            entry.pop("withdrawal_previous_status", None)
        return entry, f"{self.ENTITY}已{action}"

    def _withdrawal_related(self, entry: dict[str, Any], action: str) -> tuple[dict[str, Any] | None, str]:
        """撤回未结案时：谱系上的学徒改隶/转出可推进原撤回，也可放弃撤回请求。"""
        workshop_id = entry.get("workshop_id")
        workshop = store.find("workshop", workshop_id) if workshop_id else None
        if workshop is None:
            return None, "谱系节点未关联工坊，无法处理工坊撤回"
        lineage_rows = store.rows(self.MODULE)
        apprentices = store.rows("apprentice")
        if action == "放弃撤回":
            protection.abandon_workshop(workshop, lineage_rows)
            return entry, f"已放弃工坊 {workshop.get('工坊名称', '')} 的撤回请求，谱系恢复原状态"

        # 撤回尚未结案：查看工坊全部谱系上还有多少需保留的在册学徒
        nodes = protection.workshop_lineage_nodes(lineage_rows, workshop_id)
        remaining = protection.protected_apprentices(apprentices, {n["id"] for n in nodes})
        for node in nodes:
            node["withdrawal_state"] = protection.WITHDRAWING
            node["status"] = protection.WITHDRAWING
            node["pending"] = True
            node["protected_apprentice_count"] = len(
                protection.protected_apprentices(apprentices, {node["id"]}))
        if remaining:
            # 仍未满足结案条件：不返回谱系回执，工坊与谱系继续保持撤回中
            return None, (
                f"工坊撤回尚未结案，仍有在册学徒 {remaining[0].get('学员姓名', '')} "
                f"等{len(remaining)}人未转出，处理后才可给出撤回回执"
            )
        verdicts = protection.evaluate_withdrawal(lineage_rows, apprentices, workshop_id)
        receipt = protection.complete_withdrawal(
            workshop, verdicts,
            f"工坊 {workshop.get('工坊名称', '')} 已完成撤回，所属 {len(verdicts)} 个谱系节点同步结案",
        )
        return entry, receipt

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["workshop_linked"] = sum(1 for r in rows if r.get("workshop_id"))
        base["root_nodes"] = sum(1 for r in rows if r.get("root_node"))
        return base

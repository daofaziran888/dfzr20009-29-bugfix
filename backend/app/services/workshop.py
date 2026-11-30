"""工坊名录领域服务：登记工坊后自动初始化谱系根节点。

撤回工坊时按谱系侧在册学徒的保护结果做整批裁决：
- 仍有需保留的在册学徒时，工坊与其旗下谱系统一停在“撤回中”，不产生撤回回执；
- 全部在册关系处理完后才给出“已完成撤回”回执，期间不删除历史授徒记录；
- 撤回尚未结案时允许放弃请求，由原谱系恢复后重新办理学徒入门。
"""
from __future__ import annotations

from typing import Any

from app.services import protection
from app.services.base import BaseModuleService
from app.store import store


class WorkshopService(BaseModuleService):
    MODULE = "workshop"
    ENTITY = "工坊"
    OPERATION_TERM = "登记工坊"
    ACTION_HOLD = None
    LIST_FIELDS = ["工坊名称", "所属流派", "创办年份", "传承人", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["工坊名称", "所属流派", "创办年份"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "登记工坊": "已确认", "提交确认": "待确认", "撤回记录": "已撤回",
        "放弃撤回": "已确认",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            entry, missing = self._create_entry(values)
            if entry is None:
                return None, missing
        # 跨模块：创建工坊后生成谱系根节点，使用独立事务
        with store.edit("lineage"):
            lineage_rows = store.rows("lineage")
            lineage_id = max((int(row.get("id", 0)) for row in lineage_rows), default=0) + 1
            lineage_root = {
                "id": lineage_id,
                "师承关系": f"{values.get('传承人', values.get('工坊名称', ''))}→第一代",
                "代际层数": "1",
                "入门年份": values.get("创办年份", ""),
                "掌门人": values.get("传承人", ""),
                "登记编号": f"LINE-{lineage_id:04d}",
                "负责人": values.get("负责人", ""),
                "生效版本": "v1.0",
                "备注说明": f"由工坊{values.get('工坊名称', '')}自动生成谱系根节点",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "workshop_id": entry["id"],
                "root_node": True,
            }
            lineage_rows.append(lineage_root)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        with store.transaction(["workshop", "lineage", "apprentice"]):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "放弃撤回":
            return self._abandon(entry)
        if action == "撤回记录":
            return self._withdraw(entry)
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        target = self.ACTION_RULES[action]
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "登记工坊":
            entry.pop("withdrawal_state", None)
            entry.pop("withdrawal_previous_status", None)
            entry.pop("withdrawal_receipt", None)
        return entry, f"{self.ENTITY}已{action}"

    def _withdraw(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        lineage_rows = store.rows("lineage")
        apprentices = store.rows("apprentice")
        verdicts = protection.evaluate_withdrawal(lineage_rows, apprentices, entry["id"])
        remaining = [a for verdict in verdicts for a in verdict["protected"]]
        if remaining:
            protection.mark_pending(entry, verdicts)
            names = [a.get("学员姓名", "") for a in remaining]
            return entry, (
                f"工坊撤回未完成：在册学徒 {'、'.join(names)} 尚未转出，"
                f"工坊与所属 {len(verdicts)} 个谱系节点保持“撤回中”"
            )
        receipt = protection.complete_withdrawal(
            entry, verdicts,
            f"工坊 {entry.get('工坊名称', '')} 已完成撤回，所属 {len(verdicts)} 个谱系节点同步撤回；"
            "历史授徒记录与已授徒事实保留",
        )
        return entry, receipt

    def _abandon(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if entry.get("withdrawal_state") not in (protection.WITHDRAWING, protection.ABANDONED):
            return None, "该工坊没有未结案的撤回请求，无法放弃"
        protection.abandon_workshop(entry, store.rows("lineage"))
        return entry, (
            f"已放弃工坊 {entry.get('工坊名称', '')} 的撤回请求，谱系恢复原状态；"
            "已经转出的学徒保留在新谱系，需由原谱系重新办理新入门"
        )

    def domain_snapshot(self) -> dict[str, Any]:
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        base["withdrawing"] = sum(1 for r in rows if r.get("withdrawal_state") == protection.WITHDRAWING)
        return base

"""动作请求附带的参数（如改隶目标谱系），供领域服务在 run_action 中读取。

统一资源接口只负责把请求体放进上下文，具体业务判断仍留在 app/services。
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

_payload: ContextVar[dict[str, Any]] = ContextVar("workbench_action_payload", default={})


def set_action_payload(payload: dict[str, Any] | None):
    return _payload.set(dict(payload or {}))


def reset_action_payload(token) -> None:
    _payload.reset(token)


def action_payload() -> dict[str, Any]:
    return _payload.get()


def payload_value(*keys: str) -> Any:
    """按优先级读取请求参数，兼容直接字段和 values 嵌套字段。"""
    payload = action_payload()
    containers = [payload, payload.get("values"), payload.get("data")]
    for key in keys:
        for container in containers:
            if not isinstance(container, dict):
                continue
            value = container.get(key)
            if value not in (None, ""):
                return value
    return None

"""显式异常定义。

所有关键业务规则、权限校验和完整性核对均通过本模块抛出显式异常，
严禁依赖可被 `python -O` 关闭的 `assert` 语句。
"""

from __future__ import annotations

from typing import Any


class SimLabError(Exception):
    """推演底座统一显式异常基类。"""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.code,
            "message": self.message,
            "details": self.details,
        }


class ScenarioError(SimLabError):
    """剧本结构、语义或静态预检错误。"""


class StateError(SimLabError):
    """状态机非法转移、跳步、重复请求或并发冲突。"""


class IntegrityError(SimLabError):
    """基线指纹、封存链、回执绑定或篡改检查失败。"""


class AuthorizationError(SimLabError):
    """角色越权、未授权签发、自批或过期会话拦截。"""


class AdapterError(SimLabError):
    """适配器缺失能力、环境不满足或观测失败。"""


def ensure(condition: bool, code: str, message: str, *, exc_cls: type[SimLabError] = SimLabError, details: dict[str, Any] | None = None) -> None:
    """显式前置条件检查（不受 -O 影响）。"""
    if not condition:
        raise exc_cls(code, message, details=details)

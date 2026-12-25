"""Safety guardrails for destructive desktop or shell actions."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass
class SafetyCheckResult:
    safe: bool
    reason: str = ""
    severity: str = "low"  # "low", "medium", "high"


_DANGEROUS_SHELL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(rm|del|erase|rmdir|rd|remove-item)\b", re.I), "删除文件或目录"),
    (re.compile(r"\b(format|diskpart|cipher\s+/w|bcdedit)\b", re.I), "修改磁盘或引导分区"),
    (re.compile(r"\b(shutdown|restart-computer|stop-computer|logoff)\b", re.I), "关机、重启或注销系统"),
    (re.compile(r"\b(reg\s+delete|remove-itemproperty|set-executionpolicy)\b", re.I), "修改注册表或系统安全策略"),
    (re.compile(r"\b(taskkill|stop-process)\b.*(explorer|csrss|lsass|wininit|svchost)", re.I), "结束关键系统进程"),
    (re.compile(r"\b(net\s+user|netsh\s+advfirewall|disable-)\b", re.I), "修改系统账户或防火墙设置"),
    (re.compile(r"(>\s*\\|clear-content|set-content|out-file)", re.I), "覆盖或清空文件内容"),
    (re.compile(r"\b(invoke-webrequest|iwr|curl|wget)\b.*\|\s*(iex|invoke-expression)", re.I), "下载并直接执行远程脚本"),
]

_DANGEROUS_SYSTEM_ACTIONS = {
    "shutdown": "关闭计算机",
    "restart": "重启计算机",
    "sleep": "使计算机进入睡眠",
    "sign_out": "注销当前 Windows 账户",
}


def check_shell_command(command: str) -> SafetyCheckResult:
    cmd = (command or "").strip()
    if not cmd:
        return SafetyCheckResult(safe=False, reason="空命令", severity="low")
    for pattern, desc in _DANGEROUS_SHELL_PATTERNS:
        if pattern.search(cmd):
            return SafetyCheckResult(safe=False, reason=f"检测到高风险操作：{desc}", severity="high")
    return SafetyCheckResult(safe=True)


def check_system_action(action: str) -> SafetyCheckResult:
    act = (action or "").strip().lower()
    if act in _DANGEROUS_SYSTEM_ACTIONS:
        return SafetyCheckResult(
            safe=False,
            reason=f"高风险系统操作：{_DANGEROUS_SYSTEM_ACTIONS[act]}",
            severity="high",
        )
    return SafetyCheckResult(safe=True)


class ConfirmationGate:
    """Thread-safe interactive confirmation hook connected to the HUD."""

    def __init__(self) -> None:
        self._callback: Optional[Callable[[str, str, Callable[[bool], None]], None]] = None

    def set_ui_handler(
        self, handler: Callable[[str, str, Callable[[bool], None]], None]
    ) -> None:
        """Register handler(title, detail, resolve_bool_fn)."""
        self._callback = handler

    def request_confirmation(self, title: str, detail: str, timeout: float = 20.0) -> bool:
        """Block worker thread waiting for user click/hotkey confirmation."""
        if self._callback is None:
            return False
        event = threading.Event()
        result = {"approved": False}

        def resolve(approved: bool) -> None:
            result["approved"] = bool(approved)
            event.set()

        self._callback(title, detail, resolve)
        event.wait(timeout=timeout)
        return result["approved"]

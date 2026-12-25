"""Tier-1 Windows UI Automation engine on a dedicated STA COM worker thread."""

from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Callable, Optional

import uiautomation as auto

from .input_ctrl import mouse_action, type_text_fast
from .win_dpi import enable_dpi_awareness, get_primary_screen_bounds, screen_to_norm

INTERACTIVE_CONTROL_TYPES = {
    "ButtonControl",
    "EditControl",
    "MenuItemControl",
    "TabItemControl",
    "ListItemControl",
    "HyperlinkControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ComboBoxControl",
    "TreeItemControl",
    "SplitButtonControl",
    "SliderControl",
}

SHORT_TYPE_NAME = {
    "ButtonControl": "Btn",
    "EditControl": "Input",
    "MenuItemControl": "Menu",
    "TabItemControl": "Tab",
    "ListItemControl": "Item",
    "HyperlinkControl": "Link",
    "CheckBoxControl": "Check",
    "RadioButtonControl": "Radio",
    "ComboBoxControl": "Combo",
    "TreeItemControl": "Tree",
    "SplitButtonControl": "SplitBtn",
    "SliderControl": "Slider",
}


@dataclass
class UIElementSnapshot:
    id: int
    kind: str
    name: str
    center_px: tuple[int, int]
    center_norm: tuple[int, int]
    rect: tuple[int, int, int, int]


class UIAEngine:
    """Dedicated STA thread for fast, safe Windows UI Automation inspection & clicking."""

    def __init__(self) -> None:
        self._tasks: queue.Queue[tuple[Callable[[], Any], Future[Any]]] = queue.Queue()
        self._last_elements: dict[int, UIElementSnapshot] = {}
        self._thread = threading.Thread(target=self._worker_loop, daemon=True, name="UIA-STA")
        self._thread.start()

    def _worker_loop(self) -> None:
        enable_dpi_awareness()
        with auto.UIAutomationInitializerInThread():
            while True:
                fn, fut = self._tasks.get()
                try:
                    res = fn()
                    if not fut.done():
                        fut.set_result(res)
                except Exception as exc:
                    if not fut.done():
                        fut.set_exception(exc)

    def _run(self, fn: Callable[[], Any], timeout: float = 3.5) -> Any:
        fut: Future[Any] = Future()
        self._tasks.put((fn, fut))
        return fut.result(timeout=timeout)

    def inspect_active_window(self, max_elements: int = 55, time_budget_s: float = 0.65) -> dict:
        """Scan interactive elements in the foreground window fast (~80-250ms)."""
        def _do() -> dict:
            t0 = time.perf_counter()
            root = auto.GetForegroundControl()
            if not root:
                return {"ok": False, "error": "无法获取当前前台窗口"}

            win_name = (root.Name or "").strip()
            bounds = get_primary_screen_bounds()
            elements: list[UIElementSnapshot] = []
            seen_keys: set[tuple[str, int, int]] = set()

            # Breadth-first traversal with depth and time budget for snappy latency
            bfs: list[tuple[Any, int]] = [(root, 0)]
            max_depth = 8
            idx = 0
            while idx < len(bfs) and len(elements) < max_elements:
                if (time.perf_counter() - t0) > time_budget_s:
                    break
                ctrl, depth = bfs[idx]
                idx += 1
                if depth > max_depth:
                    continue

                try:
                    ctype = ctrl.ControlTypeName
                    if ctype in INTERACTIVE_CONTROL_TYPES:
                        rect = ctrl.BoundingRectangle
                        if rect and rect.width() >= 6 and rect.height() >= 6:
                            cx = (rect.left + rect.right) // 2
                            cy = (rect.top + rect.bottom) // 2
                            if 0 <= cx <= bounds.width and 0 <= cy <= bounds.height:
                                name = (ctrl.Name or "").strip().replace("\n", " ")[:48]
                                if name or ctype == "EditControl":
                                    label = name or "(输入框)"
                                    dedup = (label, cx // 8, cy // 8)
                                    if dedup not in seen_keys:
                                        seen_keys.add(dedup)
                                        nx, ny = screen_to_norm(cx, cy, bounds)
                                        elements.append(
                                            UIElementSnapshot(
                                                id=len(elements) + 1,
                                                kind=SHORT_TYPE_NAME.get(ctype, ctype),
                                                name=label,
                                                center_px=(cx, cy),
                                                center_norm=(nx, ny),
                                                rect=(rect.left, rect.top, rect.right, rect.bottom),
                                            )
                                        )
                    if depth < max_depth:
                        children = ctrl.GetChildren()
                        for ch in children[:40]:
                            bfs.append((ch, depth + 1))
                except Exception:
                    continue

            self._last_elements = {el.id: el for el in elements}
            compact_lines = [
                f"[{el.id}] {el.kind} \"{el.name}\" ({el.center_norm[0]},{el.center_norm[1]})"
                for el in elements
            ]
            return {
                "ok": True,
                "window": win_name,
                "count": len(elements),
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                "elements": "\n".join(compact_lines),
            }

        try:
            return self._run(_do, timeout=3.0)
        except Exception as e:
            return {"ok": False, "error": f"UI检查超时或失败: {e}"}

    def click_element(
        self,
        query: str = "",
        element_id: Optional[int] = None,
        double_click: bool = False,
        right_click: bool = False,
        type_after: str = "",
        press_enter: bool = False,
        on_visual_cue: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict:
        """Click an element by cached element_id or fuzzy name search in active window."""
        target: Optional[UIElementSnapshot] = None

        if element_id is not None and int(element_id) in self._last_elements:
            target = self._last_elements[int(element_id)]

        if target is None and query:
            q = query.strip().lower()
            # First search fresh UI tree so coordinates are never stale
            scan = self.inspect_active_window(max_elements=65, time_budget_s=0.6)
            if scan.get("ok"):
                best_score = 0
                for el in self._last_elements.values():
                    nl = el.name.lower()
                    score = 0
                    if q == nl:
                        score = 100
                    elif nl.startswith(q):
                        score = 88
                    elif q in nl:
                        score = 75
                    elif nl and nl in q:
                        score = 60
                    if score > best_score:
                        best_score = score
                        target = el

        if target is None:
            return {
                "ok": False,
                "error": f"在当前窗口未找到匹配控件: id={element_id}, query='{query}'，建议调用 look_at_screen 看图点击",
            }

        act = "double_click" if double_click else ("right_click" if right_click else "click")
        px, py = target.center_px
        res = mouse_action(
            act,
            x=px,
            y=py,
            normalized=False,
            on_visual_cue=on_visual_cue,
        )
        if not res.get("ok"):
            return res

        if type_after:
            time.sleep(0.05)
            type_text_fast(type_after, press_enter=press_enter)

        return {
            "ok": True,
            "clicked": f"[{target.id}] {target.kind} \"{target.name}\"",
            "px": [px, py],
            "typed": bool(type_after),
        }

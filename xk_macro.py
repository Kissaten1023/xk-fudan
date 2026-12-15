# -*- coding: utf-8 -*-
"""选课键鼠助手.

程序只负责:
1. 读取 txt 中的下一行课程代码;
2. 把该行写入剪贴板并粘贴到选课页面的“任务信息”输入框;
3. 点击“查询”, 确认结果唯一后点击该行的“选课”;
4. 立即停止输入, 遇到图形验证时调用一次性的自动拖动程序;
5. 自动确认继续提示, 检测到选课结果弹窗后自动点击“确认”/“关闭”, 再继续下一行.

图形验证的求解逻辑在 captcha_solver.py 中, 主程序在自身进程内直接调用.
主程序以浏览器中“图形验证”消失和接下来的“选课结果”出现作为继续条件,
不以求解逻辑的返回值判定验证通过.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Optional


BASE_DIR = Path(__file__).resolve().parent
LIB_DIR = BASE_DIR / "libs"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

CONFIG_FILE = BASE_DIR / "config.json"
LOG_FILE = BASE_DIR / "xk_macro.log"
DEFAULT_CODES_FILE = Path(r"C:\Users\10990\Desktop\课程代码实验版.txt")
SOLVER_FILE = BASE_DIR / "captcha_solver.py"
SOLVER_LOG_FILE = BASE_DIR / "captcha_solver.log"
SOLVER_TIMEOUT = 35.0
VERIFY_TIMEOUT = 15.0
RESULT_TIMEOUT = 90.0
SELECT_BURST_INTERVAL = 5.1
VERSION = "1.5.0"


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


enable_dpi_awareness()

import uiautomation as auto  # noqa: E402
import tkinter as tk  # noqa: E402
import tkinter.font as tkfont  # noqa: E402
from tkinter import filedialog, messagebox, ttk  # noqa: E402


UIA = auto.uiautomation
UIA_NAME_ID = UIA.PropertyId.NameProperty
UIA_CONTROL_TYPE_ID = UIA.PropertyId.ControlTypeProperty
UIA_AUTOMATION_ID_ID = UIA.PropertyId.AutomationIdProperty
UIA_CLASS_NAME_ID = UIA.PropertyId.ClassNameProperty
UIA_TREE_DESCENDANTS = 4
CTRL_BUTTON = UIA.ControlType.ButtonControl
CTRL_EDIT = UIA.ControlType.EditControl
CTRL_TEXT = UIA.ControlType.TextControl
CTRL_DATAITEM = UIA.ControlType.DataItemControl

QUERY_TEXT = "查询"
SELECT_TEXT = "选课"
DROP_TEXT = "退课"
TASK_LABEL = "任务信息"
COURSE_LABEL = "课程"
INPUT_CLASS = "el-input__inner"
CAPTCHA_TITLE = "图形验证"
RESULT_TITLE = "选课结果"
SAFE_CONFIRM_TEXT_RE = re.compile(
    r"只能选课不能退课|是否知晓|确认选课|继续选课|确定要选|是否继续选课"
)
SAFE_CONFIRM_BUTTON_RE = re.compile(
    r"^(确定|确认|已知晓[，,]?\s*确定|继续选课|OK)$", re.IGNORECASE
)


class AutomationError(RuntimeError):
    pass


class Stopped(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 系统输入和窗口
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

SW_RESTORE = 9
SW_SHOW = 5
GA_ROOT = 2


def _is_foreground(hwnd: int) -> bool:
    if not hwnd:
        return False
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    if int(fg) == int(hwnd):
        return True
    root = user32.GetAncestor(fg, GA_ROOT)
    return bool(root) and int(root) == int(hwnd)


def focus_window(hwnd: int, timeout: float = 1.5) -> bool:
    """把窗口切到前台, 不改变其普通/最大化状态."""
    hwnd = int(hwnd)
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.15)
    elif not user32.IsWindowVisible(hwnd):
        user32.ShowWindow(hwnd, SW_SHOW)
        time.sleep(0.1)
    user32.SetForegroundWindow(hwnd)
    end = time.monotonic() + 0.35
    while time.monotonic() < end:
        if _is_foreground(hwnd):
            return True
        time.sleep(0.03)

    fg = user32.GetForegroundWindow()
    if fg:
        fg_thread = user32.GetWindowThreadProcessId(fg, None)
        current_thread = kernel32.GetCurrentThreadId()
        if fg_thread and current_thread:
            if user32.AttachThreadInput(current_thread, fg_thread, True):
                try:
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    user32.AttachThreadInput(current_thread, fg_thread, False)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _is_foreground(hwnd):
            return True
        time.sleep(0.04)
    return False


def set_clipboard(text: str) -> None:
    for _ in range(6):
        if auto.SetClipboardText(text):
            time.sleep(0.02)
            if auto.GetClipboardText() == text:
                return
        time.sleep(0.03)
    raise AutomationError("写入剪贴板失败, 请关闭占用剪贴板的程序后重试")


def _com_safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _uia_rect(element):
    rect = element.CurrentBoundingRectangle
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def _center_of_rect(rect):
    return ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)


# ---------------------------------------------------------------------------
# 页面读取
# ---------------------------------------------------------------------------


class SelectionPage:
    """只读地读取 Edge 中的选课页面, 并定位需要点击的控件."""

    def __init__(self, window_control):
        self.window = window_control
        self.hwnd = int(window_control.NativeWindowHandle)
        self.root_element = window_control.Element
        self._conditions = {}

    def _condition(self, name=None, control_type=None, automation_id=None, class_name=None):
        key = (name, control_type, automation_id, class_name)
        cached = self._conditions.get(key)
        if cached is not None:
            return cached
        parts = []
        if name is not None:
            parts.append(self.uia.CreatePropertyCondition(UIA_NAME_ID, str(name)))
        if control_type is not None:
            parts.append(self.uia.CreatePropertyCondition(UIA_CONTROL_TYPE_ID, int(control_type)))
        if automation_id is not None:
            parts.append(
                self.uia.CreatePropertyCondition(UIA_AUTOMATION_ID_ID, str(automation_id))
            )
        if class_name is not None:
            parts.append(
                self.uia.CreatePropertyCondition(UIA_CLASS_NAME_ID, str(class_name))
            )
        if not parts:
            raise AutomationError("UIA 查询条件不能为空")
        cond = parts[0]
        for part in parts[1:]:
            cond = self.uia.CreateAndCondition(cond, part)
        self._conditions[key] = cond
        return cond

    @property
    def uia(self):
        return UIA._AutomationClient.instance().IUIAutomation

    def _is_visible(self, element) -> bool:
        try:
            if bool(element.CurrentIsOffscreen):
                return False
            rect = _uia_rect(element)
            return rect[2] > rect[0] and rect[3] > rect[1]
        except Exception:
            return False

    def find(
        self,
        name=None,
        control_type=None,
        visible=True,
        automation_id=None,
        class_name=None,
    ):
        try:
            array = self.root_element.FindAll(
                UIA_TREE_DESCENDANTS,
                self._condition(name, control_type, automation_id, class_name),
            )
        except Exception as exc:
            raise AutomationError(f"读取页面元素失败: {exc}") from exc
        result = []
        for index in range(array.Length):
            element = array.GetElement(index)
            if visible and not self._is_visible(element):
                continue
            result.append(element)
        return result

    def _visible_edits(self):
        return [
            element
            for element in self.find(control_type=CTRL_EDIT, visible=True)
            if _com_safe(lambda el=element: el.CurrentClassName) == INPUT_CLASS
        ]

    def find_input_by_label(self, label: str):
        labels = self.find(name=label, control_type=CTRL_TEXT, visible=True)
        edits = self._visible_edits()
        best = None
        best_score = None
        for label_element in labels:
            try:
                label_rect = _uia_rect(label_element)
            except Exception:
                continue
            label_height = label_rect[3] - label_rect[1]
            if label_height <= 0:
                continue
            for edit_element in edits:
                try:
                    edit_rect = _uia_rect(edit_element)
                except Exception:
                    continue
                # 标签在上, 输入框在下
                if edit_rect[1] < label_rect[3] - 4:
                    continue
                gap = edit_rect[1] - label_rect[3]
                if gap > max(80, label_height * 4):
                    continue
                if edit_rect[2] <= label_rect[0] or edit_rect[0] >= label_rect[2]:
                    continue
                score = gap + abs(edit_rect[0] - label_rect[0]) * 0.01
                if best_score is None or score < best_score:
                    best_score = score
                    best = edit_element
        return best

    def find_query_button(self):
        buttons = self.find(name=QUERY_TEXT, control_type=CTRL_BUTTON, visible=True)
        return buttons[0] if buttons else None

    def find_select_buttons(self):
        return self.find(name=SELECT_TEXT, control_type=CTRL_BUTTON, visible=True)

    def find_code_cells(self, code: str):
        """按代码 token 匹配任务信息单元格.

        UIA 里的单元格名称可能带备注和时间, 例如:
        PHYS10005.59 备注:http://... 上课时间15:25-17:40
        精确名称查找会漏掉这类教学班.
        """
        pattern = re.compile(
            r"(?<![A-Za-z0-9.])" + re.escape(code) + r"(?![A-Za-z0-9.])",
            re.IGNORECASE,
        )
        matches = []
        for element in self.find(control_type=CTRL_DATAITEM, visible=True):
            name = _com_safe(lambda el=element: el.CurrentName, "") or ""
            if pattern.search(name):
                matches.append(element)
        return matches

    def code_cell_visible(self, code: str) -> bool:
        return bool(self.find_code_cells(code))

    def find_drop_buttons(self):
        return self.find(name=DROP_TEXT, control_type=CTRL_BUTTON, visible=True)

    def visible_text_names(self):
        names = []
        for element in self.find(control_type=CTRL_TEXT, visible=True):
            name = _com_safe(lambda el=element: el.CurrentName, "") or ""
            name = name.strip()
            if name:
                names.append(name)
        return names

    def result_title_rect(self):
        candidates = []
        for element in self.find(name=RESULT_TITLE, visible=True):
            control_type = _com_safe(lambda el=element: el.CurrentControlType)
            candidates.append((0 if control_type == CTRL_TEXT else 1, self.rect(element)))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def find_result_confirm_button(self):
        title_rect = self.result_title_rect()
        if title_rect is None:
            return None
        candidates = []
        for element in self.find(control_type=CTRL_BUTTON, visible=True):
            name = (_com_safe(lambda el=element: el.CurrentName, "") or "").strip()
            if not name:
                continue
            label = re.sub(r"\s+", "", name)
            if label in ("确认", "确定", "确认选课", "确认选课结果"):
                priority = 0
            elif label in ("关闭", "Close", "close", "CLOSE", "OK"):
                priority = 1
            else:
                continue
            if not bool(_com_safe(lambda el=element: el.CurrentIsEnabled, False)):
                continue
            rect = self.rect(element)
            center_y = (rect[1] + rect[3]) / 2
            # 结果弹窗里的按钮位于标题下方; 排除浏览器标题栏的关闭按钮
            if center_y > title_rect[1]:
                candidates.append((priority, -center_y, element, label))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]))
        _, _, element, label = candidates[0]
        return element, label

    def find_safe_confirm(self):
        names = self.visible_text_names()
        message = None
        for name in names:
            if SAFE_CONFIRM_TEXT_RE.search(name):
                message = name
                break
        if message is None:
            return None, None
        for element in self.find(control_type=CTRL_BUTTON, visible=True):
            name = (_com_safe(lambda el=element: el.CurrentName, "") or "").strip()
            if SAFE_CONFIRM_BUTTON_RE.match(name):
                return element, message
        return None, message

    def dialog_visible(self, title: str) -> bool:
        return bool(self.find(name=title, visible=True))

    def form_controls(self):
        return (
            self.find_input_by_label(COURSE_LABEL),
            self.find_input_by_label(TASK_LABEL),
            self.find_query_button(),
        )

    def has_form_controls_any_visibility(self) -> bool:
        try:
            label = self.find(name=TASK_LABEL, control_type=CTRL_TEXT, visible=False)
            query = self.find(name=QUERY_TEXT, control_type=CTRL_BUTTON, visible=False)
            return bool(label) and bool(query)
        except Exception:
            return False

    def field_value(self, element) -> str:
        control = auto.Control.CreateControlFromElement(element)
        pattern = control.GetValuePattern()
        if pattern is None:
            raise AutomationError("无法读取输入框内容")
        return str(pattern.Value or "")

    def rect(self, element):
        return _uia_rect(element)

    def center(self, element):
        return _center_of_rect(self.rect(element))


def find_selection_window(timeout: float = 6.0):
    """在当前桌面查找包含选课表单的 Edge 窗口."""
    start = time.monotonic()
    last_error = ""
    while True:
        try:
            root = auto.GetRootControl()
            windows = []
            for child in root.GetChildren():
                try:
                    if child.ClassName != "Chrome_WidgetWin_1" or not child.Name:
                        continue
                    windows.append(child)
                except Exception:
                    continue
            groups = []
            titled = [child for child in windows if "选课" in (child.Name or "")]
            if titled:
                groups.append(titled)
            groups.append(windows)
            for group in groups:
                candidates = []
                for child in group:
                    try:
                        page = SelectionPage(child)
                        if not page.has_form_controls_any_visibility():
                            continue
                        candidates.append((child, page))
                    except Exception as exc:
                        last_error = str(exc)
                if candidates:
                    window, page = candidates[0]
                    return window, page
        except Exception as exc:
            last_error = str(exc)
        if time.monotonic() - start >= timeout:
            break
        time.sleep(0.1)
    detail = f" ({last_error})" if last_error else ""
    raise AutomationError(
        "找不到 Edge 选课窗口. 请在浏览器所在的桌面运行本程序, "
        "并让 Edge 停留在选课列表页(全部课程 / 列表选课)" + detail
    )


def visible_dialog(page: SelectionPage, title: str) -> bool:
    return page.dialog_visible(title)


def ensure_clean_page(page: SelectionPage) -> None:
    if visible_dialog(page, CAPTCHA_TITLE):
        raise AutomationError("页面当前有图形验证弹窗, 请先处理后再开始")
    if visible_dialog(page, RESULT_TITLE):
        raise AutomationError("页面当前有选课结果弹窗, 请先关闭后再开始")


def describe_page(page: SelectionPage) -> str:
    lines = []
    try:
        lines.append(f"窗口: {page.window.Name}")
        lines.append(f"HWND: {page.hwnd}")
        for label in (COURSE_LABEL, TASK_LABEL):
            field = page.find_input_by_label(label)
            if field is None:
                lines.append(f"{label}: 未找到输入框")
            else:
                lines.append(f"{label}: {page.rect(field)} 值={page.field_value(field)!r}")
        query = page.find_query_button()
        lines.append("查询按钮: " + (str(page.rect(query)) if query else "未找到"))
        buttons = page.find_select_buttons()
        lines.append(f"可见选课按钮: {len(buttons)}")
        lines.append(f"图形验证弹窗: {visible_dialog(page, CAPTCHA_TITLE)}")
        lines.append(f"选课结果弹窗: {visible_dialog(page, RESULT_TITLE)}")
    except Exception as exc:
        lines.append(f"读取失败: {exc}")
    return "\n".join(lines)


def read_codes(path_value) -> list[str]:
    path = Path(str(path_value).strip().strip('"'))
    if not path.is_file():
        raise AutomationError(f"找不到课程代码文件: {path}")
    text = path.read_text(encoding="utf-8-sig")
    codes = []
    seen = set()
    duplicates = []
    for raw in text.splitlines():
        code = raw.strip()
        if not code or code.startswith("#"):
            continue
        if code in seen:
            duplicates.append(code)
            continue
        seen.add(code)
        codes.append(code)
    if not codes:
        raise AutomationError("课程代码文件里没有可用的行")
    if duplicates:
        raise AutomationError(
            "课程代码文件里有重复行: " + ", ".join(dict.fromkeys(duplicates))[:200]
        )
    return codes


def load_config() -> dict:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"codes_file": str(DEFAULT_CODES_FILE)}


def save_config(data: dict) -> None:
    try:
        CONFIG_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


_log_lock = threading.Lock()


def append_file_log(message: str, level: str = "INFO") -> None:
    try:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        with _log_lock:
            with LOG_FILE.open("a", encoding="utf-8") as file:
                file.write(f"{stamp} [{level}] {message}\n")
    except Exception:
        pass


_solver_module = None


def load_solver_module():
    """加载验证码求解模块, 让主程序可以直接在进程内调用求解逻辑."""
    global _solver_module
    if _solver_module is not None:
        return _solver_module
    # 以脚本方式运行时模块名是 __main__; 让求解器里的 import xk_macro 复用当前模块.
    sys.modules.setdefault("xk_macro", sys.modules[__name__])
    import captcha_solver

    _solver_module = captcha_solver
    return captcha_solver


class MacroWorker(threading.Thread):
    """在独立线程中执行选课流程."""

    def __init__(self, codes, stop_event, pause_event, emit):
        super().__init__(daemon=True)
        self.codes = list(codes)
        self.stop_event = stop_event
        self.pause_event = pause_event
        self.emit = emit
        self.page: Optional[SelectionPage] = None
        self._form_controls = None
        self._result_closing = False
        self._select_burst_count = 0
        self._select_burst_first = 0.0
        self.current_index = -1
        self.processed = 0
        self.skipped = 0
        self.failed = 0

    # 事件 --------------------------------------------------------------
    def status(self, text: str, tone: str = "info") -> None:
        self.emit("status", text, tone)

    def log(self, message: str, tone: str = "info") -> None:
        self.emit("log", message, tone)

    def row(self, index: int, text: str) -> None:
        self.emit("row", index, text)

    # 流程 --------------------------------------------------------------
    def checkpoint(self) -> None:
        if self.stop_event.is_set():
            raise Stopped()
        if self.pause_event.is_set():
            self.status("已暂停, 点击继续后恢复", "warn")
            while self.pause_event.is_set():
                if self.stop_event.is_set():
                    raise Stopped()
                time.sleep(0.1)
            self.status("继续运行", "wait")

    def _wait_for_select_slot(self) -> None:
        """避免站点“操作太过频繁”: 每两次选课请求后等待约 5 秒再继续."""
        if self._select_burst_count >= 2:
            wait = self._select_burst_first + SELECT_BURST_INTERVAL - time.monotonic()
            if wait > 0:
                self.log(f"等待选课频率间隔 {wait:.1f} 秒")
                self.status(f"等待选课频率间隔 {wait:.1f} 秒", "wait")
                end = time.monotonic() + wait
                while time.monotonic() < end:
                    if self.stop_event.is_set():
                        raise Stopped()
                    time.sleep(min(0.05, max(0.0, end - time.monotonic())))
            self._select_burst_count = 0
        if self._select_burst_count == 0:
            self._select_burst_first = time.monotonic()
        self._select_burst_count += 1

    def run(self) -> None:
        started_at = time.monotonic()
        try:
            with auto.UIAutomationInitializerInThread():
                self.status("正在查找 Edge 选课窗口...", "wait")
                self.log("开始查找 Edge 选课窗口")
                window, page = find_selection_window()
                self.page = page
                self.log(f"已找到选课窗口: {window.Name}")
                if not focus_window(page.hwnd):
                    raise AutomationError(
                        "无法把 Edge 切换到前台. 请确认 Edge 未最小化, 且本程序运行在浏览器所在桌面"
                    )
                self._initial_page_check()
                self.status("页面就绪, 准备开始", "ok")
                for index, code in enumerate(self.codes):
                    self.checkpoint()
                    self.current_index = index
                    self.row(index, "查询中")
                    self.status(f"第 {index + 1}/{len(self.codes)} 行: {code}", "wait")
                    outcome = self._process_line(index, code)
                    if outcome == "already":
                        self.skipped += 1
                        self.row(index, "已选中")
                    else:
                        self.processed += 1
                        self.row(index, "已处理")
                if self._result_closing:
                    if not self._wait_result_closed(8.0):
                        raise AutomationError("最后一行的选课结果弹窗没有关闭")
                    self._result_closing = False
                elapsed = time.monotonic() - started_at
                summary = (
                    f"全部完成, 处理 {self.processed} 行, 跳过 {self.skipped} 行, "
                    f"用时 {elapsed:.1f} 秒"
                )
                self.status(summary, "ok")
                self.log(summary, "ok")
        except Stopped:
            if self.current_index >= 0:
                self.row(self.current_index, "已停止")
            self.status("已停止", "warn")
            self.log("已手动停止", "warn")
        except AutomationError as exc:
            self.failed = 1
            if self.current_index >= 0:
                self.row(self.current_index, "失败")
            self.status("运行失败", "error")
            self.log(f"{exc}", "error")
            append_file_log(traceback.format_exc(), "ERROR")
        except Exception as exc:
            self.failed = 1
            if self.current_index >= 0:
                self.row(self.current_index, "失败")
            self.status("运行异常", "error")
            self.log(f"运行异常: {exc}", "error")
            append_file_log(traceback.format_exc(), "ERROR")
        finally:
            self.emit(
                "finished",
                {
                    "processed": self.processed,
                    "skipped": self.skipped,
                    "failed": self.failed,
                },
            )

    def _initial_page_check(self) -> None:
        page = self.page
        ensure_clean_page(page)
        course, task, query = page.form_controls()
        if course is None:
            raise AutomationError("没有找到“课程”输入框, 请确认页面在“全部课程 / 列表选课”")
        if task is None:
            raise AutomationError("没有找到“任务信息”输入框, 请确认页面在“全部课程 / 列表选课”")
        if query is None:
            raise AutomationError("没有找到“查询”按钮")
        value = page.field_value(course).strip()
        if value:
            raise AutomationError(f"“课程”框不为空({value[:30]}), 请先清空后再开始")
        self._form_controls = (course, task, query)

    def _form(self):
        if self._form_controls is None:
            self._form_controls = self.page.form_controls()
        course, task, query = self._form_controls
        if course is None:
            raise AutomationError("没有找到“课程”输入框")
        if task is None:
            raise AutomationError("没有找到“任务信息”输入框")
        if query is None:
            raise AutomationError("没有找到“查询”按钮")
        return course, task, query

    def _fill_task_code(self, task, code: str, allow_click: bool = True):
        page = self.page
        if not focus_window(page.hwnd):
            raise AutomationError("无法把 Edge 切换到前台")
        control = auto.Control.CreateControlFromElement(task)
        pasted = ""
        attempts = 2 if allow_click else 1
        for attempt in range(attempts):
            if attempt == 0:
                try:
                    control.SetFocus()
                except Exception as exc:
                    if not allow_click:
                        raise AutomationError(f"无法聚焦“任务信息”输入框: {exc}") from exc
                    point = page.center(task)
                    auto.Click(point[0], point[1], waitTime=0.01)
            else:
                # SetFocus 后内容仍未写对时, 退回一次真实点击再粘贴.
                point = page.center(task)
                auto.Click(point[0], point[1], waitTime=0.01)
            time.sleep(0.005)
            if not _is_foreground(page.hwnd):
                raise AutomationError("输入“任务信息”前 Edge 不在前台")
            auto.SendKeys("{Ctrl}a", interval=0.005, waitTime=0.005)
            set_clipboard(code)
            if not _is_foreground(page.hwnd):
                raise AutomationError("写入剪贴板后 Edge 没有保持在前台")
            auto.SendKeys("{Ctrl}v", interval=0.005, waitTime=0.01)
            time.sleep(0.01)
            for _ in range(10):
                try:
                    pasted = page.field_value(task).strip()
                except Exception:
                    task = page.find_input_by_label(TASK_LABEL)
                    if task is None:
                        raise AutomationError("粘贴后找不到“任务信息”输入框")
                    control = auto.Control.CreateControlFromElement(task)
                    course, _old_task, query = self._form_controls
                    self._form_controls = (course, task, query)
                    pasted = page.field_value(task).strip()
                if pasted == code:
                    return task
                time.sleep(0.01)
        raise AutomationError(
            f"“任务信息”框内容不是当前行: 期望 {code!r}, 实际 {pasted!r}"
        )

    def _process_line(self, index: int, code: str) -> str:
        page = self.page
        if page is None:
            raise AutomationError("选课页面未初始化")
        if not focus_window(page.hwnd):
            raise AutomationError("无法把 Edge 切换到前台")
        course, task, query = self._form()
        course_value = page.field_value(course).strip()
        if course_value:
            raise AutomationError(f"“课程”框不为空({course_value[:30]}), 请先清空后再继续")

        prefetched = False
        if self._result_closing:
            if page.dialog_visible(CAPTCHA_TITLE):
                raise AutomationError("结果弹窗关闭期间出现图形验证弹窗")
            try:
                task = self._fill_task_code(task, code, allow_click=False)
                task_control = auto.Control.CreateControlFromElement(task)
                if not bool(getattr(task_control, "HasKeyboardFocus", False)):
                    raise AutomationError("任务信息框未获得键盘焦点")
                if not _is_foreground(page.hwnd):
                    raise AutomationError("预取查询前 Edge 不在前台")
                auto.SendKeys("{Enter}", interval=0.005, waitTime=0.01)
                prefetched = True
                self.log(f"已在结果弹窗淡出期间填入并预取查询 {code}")
            except AutomationError as exc:
                self.log(f"结果弹窗关闭期间无法预取 {code}: {exc}", "warn")
        if prefetched:
            self.status("查询中, 等待唯一结果", "wait")
            self.log(f"已查询 {code}, 等待唯一结果")
        else:
            if self._result_closing:
                if not self._wait_result_closed(8.0):
                    raise AutomationError("上一行的选课结果弹窗没有关闭")
                self._result_closing = False
            task = self._fill_task_code(task, code)
            if not focus_window(page.hwnd):
                raise AutomationError("无法把 Edge 切换到前台")
            query_point = page.center(query)
            auto.Click(query_point[0], query_point[1], waitTime=0.01)
            self.status("查询中, 等待唯一结果", "wait")
            self.log(f"已查询 {code}, 等待唯一结果")

        outcome, select_button = self._wait_for_unique_result(
            code, fallback_query=query if prefetched else None
        )
        if outcome == "already":
            self.status(f"{code} 已在已选课程中, 跳过", "info")
            self.log(f"{code} 已是“已选中”, 跳过", "ok")
            return "already"
        if self._result_closing:
            if not self._wait_result_closed(8.0):
                raise AutomationError("上一行的选课结果弹窗没有关闭")
            self._result_closing = False
            time.sleep(0.04)
        self._wait_for_select_slot()
        if not focus_window(page.hwnd):
            raise AutomationError("无法把 Edge 切换到前台")
        select_point = page.center(select_button)
        auto.Click(select_point[0], select_point[1], waitTime=0.01)
        self.status("已点击选课, 等待自动图形验证", "warn")
        self.log("已点击选课, 停止输入, 等待自动图形验证", "warn")
        self.row(index, "等待验证")
        gate_result = self._wait_for_verification_gate()
        if gate_result == "auto_confirm":
            self.status("选课结果已自动确认, 继续下一行", "ok")
            self.log("已自动点击结果弹窗的确认按钮, 继续下一行", "ok")
        else:
            self.status("结果弹窗已关闭, 继续下一行", "wait")
            self.log("结果弹窗已关闭, 继续下一行; 本次结果确认不是程序自动完成", "warn")
        return "selected"

    def _wait_for_unique_result(
        self, code: str, fallback_query=None, fallback_after: float = 0.6
    ):
        page = self.page
        started = time.monotonic()
        deadline = started + 15.0
        stable_select = 0
        stable_already = 0
        last_buttons = []
        last_cells = []
        saw_target = False
        fallback_done = False
        while time.monotonic() < deadline:
            if self.stop_event.is_set():
                raise Stopped()
            target_cells = page.find_code_cells(code)
            last_cells = target_cells
            if target_cells:
                saw_target = True
            if (
                fallback_query is not None
                and not fallback_done
                and not saw_target
                and time.monotonic() - started >= fallback_after
                and not page.dialog_visible(RESULT_TITLE)
            ):
                self.log(f"预取查询 {code} 未出现结果, 回退触发查询")
                self._invoke_control(fallback_query, f"为 {code} 触发查询")
                fallback_done = True
            if len(target_cells) != 1:
                stable_select = 0
                stable_already = 0
                time.sleep(0.01)
                continue
            row_rect = page.rect(target_cells[0])
            select_buttons = page.find_select_buttons()
            last_buttons = select_buttons
            select_button = None
            if len(select_buttons) == 1:
                button = select_buttons[0]
                button_rect = page.rect(button)
                button_center_y = (button_rect[1] + button_rect[3]) / 2
                if (
                    row_rect[1] - 8 <= button_center_y <= row_rect[3] + 8
                    and bool(_com_safe(lambda: button.CurrentIsEnabled, False))
                ):
                    select_button = button
            if select_button is not None:
                stable_select += 1
                stable_already = 0
                if stable_select >= 1:
                    return "selectable", select_button
            else:
                # 只有目标行没有可用“选课”按钮时才扫描“退课”, 减少每轮 UIA 查询.
                drop_buttons = page.find_drop_buttons()
                drop_in_row = False
                for button in drop_buttons:
                    button_rect = page.rect(button)
                    button_center_y = (button_rect[1] + button_rect[3]) / 2
                    if row_rect[1] - 8 <= button_center_y <= row_rect[3] + 8:
                        drop_in_row = True
                        break
                if drop_in_row:
                    stable_already += 1
                    stable_select = 0
                    if stable_already >= 1:
                        return "already", None
                else:
                    stable_select = 0
                    stable_already = 0
            time.sleep(0.01)
        if len(last_cells) == 1:
            cell_name = _com_safe(lambda: last_cells[0].CurrentName, "") or ""
            state = (
                f"可见“选课”按钮 {len(last_buttons)} 个, "
                f"目标行出现但无法匹配选课按钮; 目标行文本={cell_name[:120]!r}"
            )
        else:
            state = (
                f"可见“选课”按钮 {len(last_buttons)} 个, "
                f"按代码匹配到的任务信息单元格 {len(last_cells)} 个"
            )
        raise AutomationError(f"没有找到唯一可选结果: {state}")

    def _invoke_control(self, element, action: str) -> None:
        try:
            control = auto.Control.CreateControlFromElement(element)
            pattern = control.GetInvokePattern()
            if pattern is None:
                raise AutomationError(f"控件不支持 Invoke: {action}")
            pattern.Invoke()
        except AutomationError:
            raise
        except Exception as exc:
            raise AutomationError(f"无法{action}: {exc}") from exc

    def _click_control(self, element, action: str) -> None:
        page = self.page
        if not focus_window(page.hwnd):
            raise AutomationError(f"无法把 Edge 切换到前台以{action}")
        point = page.center(element)
        auto.Click(point[0], point[1], waitTime=0.01)

    def _wait_result_closed(self, timeout: float = 3.0) -> bool:
        end = time.monotonic() + timeout
        next_click = time.monotonic() + 0.5
        retried = False
        while time.monotonic() < end:
            if self.stop_event.is_set():
                raise Stopped()
            if not self.page.dialog_visible(RESULT_TITLE):
                return True
            now = time.monotonic()
            if now >= next_click:
                next_click = now + 0.5
                found = self.page.find_result_confirm_button()
                if found is not None:
                    if not retried:
                        self.log("选课结果弹窗首次关闭未生效, 重试关闭", "warn")
                        retried = True
                    try:
                        self._click_control(found[0], "重试关闭选课结果弹窗")
                    except AutomationError:
                        pass
            time.sleep(0.01)
        return False

    @staticmethod
    def _solver_python() -> Path:
        executable = Path(sys.executable)
        console = executable.with_name("python.exe")
        return console if console.exists() else executable

    @staticmethod
    def _release_left_mouse() -> None:
        try:
            auto.mouse_event(
                auto.MouseEventFlag.LeftUp | auto.MouseEventFlag.Absolute, 0, 0, 0, 0
            )
        except Exception:
            pass

    @staticmethod
    def _solver_log_tail() -> str:
        try:
            lines = SOLVER_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[-1] if lines else ""
        except OSError:
            return ""

    def _run_captcha_solver(self) -> None:
        page = self.page
        if page is None:
            raise AutomationError("选课页面未初始化")
        if not SOLVER_FILE.exists():
            raise AutomationError(f"找不到图形验证自动求解程序: {SOLVER_FILE}")
        try:
            solver = load_solver_module()
        except Exception as exc:
            raise AutomationError(f"无法加载图形验证自动求解模块: {exc}") from exc
        for attempt in range(1, 3):
            if self.stop_event.is_set():
                raise Stopped()
            slow_drag = attempt > 1
            mode = "慢速拖动重试" if slow_drag else "快速拖动"
            self.log(f"开始内置图形验证自动求解 ({mode})")
            started = time.monotonic()
            # 求解器内置等待均有超时; watchdog 只用于在异常卡住时释放鼠标.
            watchdog = threading.Timer(SOLVER_TIMEOUT, self._release_left_mouse)
            watchdog.daemon = True
            watchdog.start()
            try:
                result = solver.solve_page(page, int(page.hwnd), slow_drag=slow_drag)
            except Exception as exc:
                raise AutomationError(f"图形验证自动求解异常: {exc}") from exc
            finally:
                watchdog.cancel()
            elapsed = time.monotonic() - started
            # 以浏览器状态作为唯一判据; 求解器返回值只用于诊断.
            if not page.dialog_visible(CAPTCHA_TITLE):
                if self.stop_event.is_set():
                    raise Stopped()
                self.log(f"图形验证自动求解完成 (结果 {result}, 用时 {elapsed:.2f} 秒)")
                return
            if attempt < 2:
                self.log("第一次图形验证未通过, 等待新图后用慢速拖动重试", "warn")
                self.status("图形验证未通过, 自动重试", "warn")
                time.sleep(0.35)
                continue
            tail = self._solver_log_tail()
            detail = f"; 最后输出: {tail}" if tail else ""
            raise AutomationError(
                f"图形验证自动求解未通过: 验证框仍在 (结果 {result}){detail}"
            )

    def _wait_for_verification_gate(self) -> str:
        page = self.page
        captcha_attempted = False
        solver_finished_at = 0.0
        result_seen = False
        result_seen_at = 0.0
        last_prompt = ""
        last_prompt_at = 0.0
        last_warning = 0.0
        start = time.monotonic()
        while True:
            if self.stop_event.is_set():
                raise Stopped()
            now = time.monotonic()
            captcha = page.dialog_visible(CAPTCHA_TITLE)
            if captcha:
                if not captcha_attempted:
                    captcha_attempted = True
                    self.log("检测到“图形验证”弹窗, 开始内置自动拖动求解")
                    self.status("正在自动完成图形验证", "warn")
                    self.row(self.current_index, "自动验证")
                    self._run_captcha_solver()
                    solver_finished_at = time.monotonic()
                    self.log("“图形验证”弹窗已消失, 等待选课结果", "ok")
                    self.status("验证通过, 等待选课结果", "wait")
                    continue
                if solver_finished_at and now - solver_finished_at > 1.5:
                    raise AutomationError("“图形验证”弹窗在自动尝试后重新出现")

            result = page.dialog_visible(RESULT_TITLE)
            if result:
                if not result_seen:
                    result_seen = True
                    result_seen_at = now
                    self.log("检测到“选课结果”弹窗, 等待确认按钮")
                    self.status("等待选课结果确认按钮", "wait")
                if not captcha:
                    confirm = page.find_result_confirm_button()
                    if confirm is not None:
                        confirm_button, confirm_label = confirm
                        self.log(f"检测到结果弹窗的“{confirm_label}”按钮, 自动点击", "ok")
                        self.status("自动点击选课结果确认按钮", "wait")
                        self._click_control(confirm_button, "点击选课结果确认按钮")
                        self._result_closing = True
                        self.log("已点击结果弹窗确认按钮, 继续下一行", "ok")
                        return "auto_confirm"
                    if result_seen_at and now - result_seen_at > 60.0:
                        raise AutomationError(
                            "“选课结果”弹窗已出现, 但 60 秒内没有找到可点击的“确认”或“关闭”按钮"
                        )
            elif result_seen:
                self.log("“选课结果”弹窗已关闭, 继续下一行", "ok")
                return "closed"

            # 只在没有验证和结果弹窗时检查少见的继续提示.
            if not captcha and not result:
                prompt_button, prompt_text = page.find_safe_confirm()
                if prompt_button is not None and not (
                    prompt_text == last_prompt and now - last_prompt_at < 1.5
                ):
                    self.log(f"检测到继续确认提示: {prompt_text[:80]}, 自动点击确认", "warn")
                    self.status("自动确认提示", "wait")
                    self._click_control(prompt_button, "点击确认提示")
                    last_prompt = prompt_text
                    last_prompt_at = time.monotonic()
                    time.sleep(0.1)
                    continue

            if (
                solver_finished_at
                and not result_seen
                and now - solver_finished_at > RESULT_TIMEOUT
            ):
                raise AutomationError(
                    f"图形验证已消失, 但 {RESULT_TIMEOUT:.0f} 秒内没有出现选课结果弹窗"
                )

            if (
                not captcha_attempted
                and not result_seen
                and now - start > 10
                and now - last_warning > 10
            ):
                last_warning = now
                self.log("已点击选课, 暂未检测到验证或结果弹窗, 继续等待页面响应", "warn")
            if (
                not captcha_attempted
                and not result_seen
                and now - start > VERIFY_TIMEOUT
            ):
                raise AutomationError(
                    f"点击选课后 {VERIFY_TIMEOUT:.0f} 秒内没有出现图形验证或选课结果弹窗"
                )
            time.sleep(0.02)


# ---------------------------------------------------------------------------
# 桌面界面
# ---------------------------------------------------------------------------


class MacroApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.config = load_config()
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.worker: Optional[MacroWorker] = None
        self.codes: list[str] = []
        self.running = False
        self.scale = self._get_scale()
        self._build_fonts()
        self._build_style()
        self._build_ui()
        self._set_geometry()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._update_buttons()
        self._refresh_preview(initial=True)
        try:
            load_solver_module()
        except Exception:
            pass
        self.root.after(80, self._drain_events)

    # 基础界面 ----------------------------------------------------------
    @staticmethod
    def _get_scale() -> float:
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
            return max(1.0, dpi / 96.0)
        except Exception:
            return 1.0

    def _build_fonts(self) -> None:
        s = self.scale
        family = "Microsoft YaHei UI"
        self.font_base = tkfont.Font(family=family, size=-int(round(13 * s)))
        self.font_bold = tkfont.Font(family=family, size=-int(round(13 * s)), weight="bold")
        self.font_status = tkfont.Font(family=family, size=-int(round(15 * s)), weight="bold")
        self.font_title = tkfont.Font(family=family, size=-int(round(17 * s)), weight="bold")
        self.font_log = tkfont.Font(family=family, size=-int(round(11 * s)))

    def _build_style(self) -> None:
        s = self.scale
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except Exception:
            try:
                style.theme_use("clam")
            except Exception:
                pass
        style.configure(".", font=self.font_base)
        style.configure("TButton", padding=(int(10 * s), int(4 * s)), font=self.font_base)
        style.configure("Treeview", font=self.font_base, rowheight=int(25 * s))
        style.configure("Treeview.Heading", font=self.font_bold)
        style.configure("TEntry", padding=(int(3 * s), int(2 * s)))

    def _build_ui(self) -> None:
        s = self.scale
        self.root.title(f"选课键鼠助手 v{VERSION}")
        self.root.configure(bg="#f4f6fa")

        main = ttk.Frame(self.root, padding=(int(12 * s), int(10 * s)))
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)

        header = tk.Frame(main, bg="#f4f6fa")
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(1, weight=1)
        tk.Label(header, text="课程代码文件", font=self.font_base, bg="#f4f6fa", fg="#334155").grid(
            row=0, column=0, sticky="w", padx=(0, int(8 * s))
        )
        self.path_var = tk.StringVar(value=self.config.get("codes_file") or str(DEFAULT_CODES_FILE))
        self.path_entry = ttk.Entry(header, textvariable=self.path_var, font=self.font_base)
        self.path_entry.grid(row=0, column=1, sticky="ew")
        self.browse_button = ttk.Button(header, text="选择 txt", command=self._browse_file)
        self.browse_button.grid(row=0, column=2, padx=(int(8 * s), 0))

        info = tk.Frame(main, bg="#f4f6fa")
        info.grid(row=1, column=0, sticky="ew", pady=(int(10 * s), int(6 * s)))
        info.columnconfigure(0, weight=1)
        self.info_var = tk.StringVar(value="")
        tk.Label(
            info, textvariable=self.info_var, font=self.font_base, bg="#f4f6fa", fg="#64748b"
        ).grid(row=0, column=0, sticky="w")
        tk.Label(
            info,
            text="图形验证自动拖动; 选课结果弹窗自动确认",
            font=self.font_base,
            bg="#f4f6fa",
            fg="#64748b",
        ).grid(row=0, column=1, sticky="e")

        tree_frame = ttk.Frame(main)
        tree_frame.grid(row=2, column=0, sticky="nsew")
        tree_frame.columnconfigure(0, weight=1)
        tree_frame.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            tree_frame,
            columns=("no", "code", "state"),
            show="headings",
            height=6,
        )
        self.tree.heading("no", text="行")
        self.tree.heading("code", text="课程代码")
        self.tree.heading("state", text="状态")
        self.tree.column("no", width=int(48 * s), anchor="center", stretch=False)
        self.tree.column("code", width=int(180 * s), anchor="w")
        self.tree.column("state", width=int(280 * s), anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        tree_scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.tag_configure("done", foreground="#15803d")
        self.tree.tag_configure("fail", foreground="#b91c1c")
        self.tree.tag_configure("wait", foreground="#a16207")
        self.tree.tag_configure("run", foreground="#1d4ed8")
        self.tree.tag_configure("idle", foreground="#334155")

        log_frame = ttk.Frame(main)
        log_frame.grid(row=3, column=0, sticky="nsew", pady=(int(8 * s), 0))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log_text = tk.Text(
            log_frame,
            height=10,
            wrap="word",
            font=self.font_log,
            bg="#fbfcfe",
            fg="#334155",
            relief="solid",
            borderwidth=1,
            padx=int(6 * s),
            pady=int(4 * s),
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set, state="disabled")
        self.log_text.tag_configure("ok", foreground="#15803d")
        self.log_text.tag_configure("warn", foreground="#a16207")
        self.log_text.tag_configure("error", foreground="#b91c1c")
        self.log_text.tag_configure("info", foreground="#334155")

        self.status_var = tk.StringVar(value="等待开始")
        self.status_label = tk.Label(
            main,
            textvariable=self.status_var,
            font=self.font_status,
            bg="#eaf2fb",
            fg="#1d4ed8",
            anchor="w",
            padx=int(10 * s),
            pady=int(8 * s),
        )
        self.status_label.grid(row=4, column=0, sticky="ew", pady=(int(8 * s), int(8 * s)))

        controls = tk.Frame(main, bg="#f4f6fa")
        controls.grid(row=5, column=0, sticky="ew")
        self.start_button = ttk.Button(controls, text="开始", command=self.on_start)
        self.start_button.pack(side="left")
        self.pause_button = ttk.Button(controls, text="暂停", command=self.on_pause)
        self.pause_button.pack(side="left", padx=(int(8 * s), 0))
        self.stop_button = ttk.Button(controls, text="停止", command=self.on_stop)
        self.stop_button.pack(side="left", padx=(int(8 * s), 0))
        tk.Label(
            controls,
            text="运行中请勿手动搜索或切换标签; 图形验证自动完成",
            font=self.font_log,
            bg="#f4f6fa",
            fg="#94a3b8",
        ).pack(side="right")

        self.foot_var = tk.StringVar(value="")
        tk.Label(
            main,
            textvariable=self.foot_var,
            font=self.font_log,
            bg="#f4f6fa",
            fg="#94a3b8",
            anchor="w",
        ).grid(row=6, column=0, sticky="ew", pady=(int(6 * s), 0))
        self.foot_var.set(f"日志文件: {LOG_FILE.name}")

        self.root.bind("<F8>", lambda event: self.on_pause())
        self.root.bind("<F9>", lambda event: self.on_stop())

    def _set_geometry(self) -> None:
        s = self.scale
        width = int(790 * s)
        height = int(660 * s)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 3)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(int(680 * s), int(560 * s))

    # 文件与预览 --------------------------------------------------------
    def _browse_file(self) -> None:
        if self.running:
            return
        path = filedialog.askopenfilename(
            parent=self.root,
            title="选择课程代码 txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if path:
            self.path_var.set(path)
            self._refresh_preview(initial=True)

    def _refresh_preview(self, initial: bool = False, quiet: bool = False) -> None:
        path = self.path_var.get().strip()
        self.tree.delete(*self.tree.get_children())
        self.codes = []
        if not path:
            self.info_var.set("未指定课程代码文件")
            return
        try:
            codes = read_codes(path)
        except Exception as exc:
            self.info_var.set(str(exc) if not quiet else "文件读取失败")
            return
        self.codes = codes
        for index, code in enumerate(codes, start=1):
            self.tree.insert(
                "", "end", iid=f"row_{index - 1}", values=(index, code, "等待"), tags=("idle",)
            )
        self.info_var.set(f"共 {len(codes)} 行")

    # 按钮 --------------------------------------------------------------
    def _update_buttons(self) -> None:
        running = self.running
        self.start_button.configure(state="disabled" if running else "normal")
        self.browse_button.configure(state="disabled" if running else "normal")
        self.path_entry.configure(state="disabled" if running else "normal")
        self.pause_button.configure(state="normal" if running else "disabled")
        self.stop_button.configure(state="normal" if running else "disabled")
        if not running:
            self.pause_event.clear()
            self.pause_button.configure(text="暂停")

    def _drain_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        self.root.after(80, self._drain_events)

    def _queue_event(self, *parts) -> None:
        """worker 线程通过该函数向界面线程发送完整事件元组."""
        self.events.put(tuple(parts))

    def _handle_event(self, event) -> None:
        kind = event[0]
        if kind == "status":
            text, tone = event[1], event[2] if len(event) > 2 else "info"
            colors = {
                "info": ("#1d4ed8", "#eaf2fb"),
                "ok": ("#15803d", "#effaf1"),
                "warn": ("#a16207", "#fff8e8"),
                "error": ("#b91c1c", "#fff0f0"),
                "wait": ("#1d4ed8", "#eaf2fb"),
            }
            fg, bg = colors.get(tone, colors["info"])
            self.status_var.set(text)
            self.status_label.configure(fg=fg, bg=bg)
        elif kind == "log":
            message, tone = event[1], event[2] if len(event) > 2 else "info"
            self._append_log(message, tone)
        elif kind == "row":
            index, text = event[1], event[2]
            iid = f"row_{index}"
            if self.tree.exists(iid):
                if "失败" in text:
                    tag = "fail"
                elif "停止" in text:
                    tag = "wait"
                elif "等待" in text:
                    tag = "wait"
                elif "已选中" in text:
                    tag = "done"
                elif "查询" in text or "已点击" in text:
                    tag = "run"
                elif "已处理" in text:
                    tag = "done"
                else:
                    tag = "idle"
                values = list(self.tree.item(iid, "values"))
                values[2] = text
                self.tree.item(iid, values=values, tags=(tag,))
        elif kind == "finished":
            self.running = False
            self.pause_event.clear()
            self.stop_event.clear()
            self._update_buttons()
            append_file_log("run finished")

    def _append_log(self, message: str, tone: str = "info") -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{stamp}  {message}\n", tone)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        append_file_log(message, tone.upper())

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # 操作 --------------------------------------------------------------
    def on_start(self) -> None:
        if self.running:
            return
        try:
            codes = read_codes(self.path_var.get())
            self.codes = codes
            save_config({"codes_file": self.path_var.get().strip()})
        except Exception as exc:
            messagebox.showerror("无法开始", str(exc), parent=self.root)
            return
        self._refresh_preview()
        self.clear_log()
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.worker = MacroWorker(
            self.codes, self.stop_event, self.pause_event, self._queue_event
        )
        self.running = True
        self._append_log(f"开始: 共 {len(codes)} 行")
        self.status_var.set("正在准备...")
        self.status_label.configure(fg="#1d4ed8", bg="#eaf2fb")
        self._update_buttons()
        self.worker.start()

    def on_pause(self) -> None:
        if not self.running:
            return
        if self.pause_event.is_set():
            self.pause_event.clear()
            self.pause_button.configure(text="暂停")
            self.status_var.set("继续运行")
        else:
            self.pause_event.set()
            self.pause_button.configure(text="继续")
            self.status_var.set("已请求暂停, 当前行完成后生效")
        self.status_label.configure(fg="#a16207", bg="#fff8e8")

    def on_stop(self) -> None:
        if not self.running:
            return
        self.stop_event.set()
        self.stop_button.configure(state="disabled")
        self.status_var.set("正在停止...")
        self.status_label.configure(fg="#a16207", bg="#fff8e8")

    def on_close(self) -> None:
        if self.running:
            if not messagebox.askyesno(
                "退出", "程序仍在运行, 确定停止并退出吗?", parent=self.root
            ):
                return
            self.stop_event.set()
            self.pause_event.clear()
            self.worker.join(timeout=2.0)
        self.root.destroy()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--probe-hwnd", default=None)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--autostart", action="store_true")
    args, unknown = parser.parse_known_args(argv)

    if args.probe or args.probe_hwnd:
        with auto.UIAutomationInitializerInThread():
            try:
                if args.probe_hwnd:
                    window = auto.ControlFromHandle(int(args.probe_hwnd, 0))
                    if window is None:
                        print("无法从 HWND 获取窗口")
                        return 1
                    page = SelectionPage(window)
                else:
                    window, page = find_selection_window()
                print(describe_page(page))
                return 0
            except Exception as exc:
                print(f"PROBE ERROR: {exc}")
                return 1

    root = tk.Tk()
    app = MacroApp(root)
    if args.autostart:
        root.after(600, app.on_start)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

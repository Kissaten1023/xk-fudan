# -*- coding: utf-8 -*-
"""一次性滑块验证码求解程序.

由键鼠助手在出现“图形验证”时调用. 每次调用只处理当前这一道拼图:
1. 用 Windows UI Automation (UIA) 定位拼图和滑块;
2. 等待新图加载并确认拼图稳定, 截取拼图区域, 找到目标缺口的水平位置;
3. 按住滑块拖到目标位置并松开;
4. 以浏览器中的“图形验证”是否消失作为成功判据.

弹窗可能短暂显示上一张验证码; 程序会记录最近拼图指纹并等待新图.
程序不猜测验证是否通过, 也不直接调用网站接口.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import numpy as np  # noqa: E402
from PIL import ImageGrab  # noqa: E402

import xk_macro  # noqa: E402


UIA = xk_macro.UIA
LOG_FILE = BASE_DIR / "captcha_solver.log"
STATE_FILE = BASE_DIR / "captcha_solver_state.json"

# 拼图静止时, 左侧待拖动拼图的中心相对拼图区域的横向位置.
# 该值来自真实页面上已验证通过的拖动样本: 706 像素宽的拼图, 拼图中心在 49.5 像素.
BASE_IMAGE_WIDTH = 706.0
PIECE_CENTER_RATIO = 49.5 / 706.0

# 页面会复用验证码弹窗; 新图加载完成前可能短暂显示上一次的拼图.
# 因此先等一小段时间, 并排除最近使用过的拼图指纹.
# 正常已记录过指纹时等 0.15 秒, 首次运行没有指纹记录时多等一会儿.
FIRST_RUN_SETTLE = 0.8
NORMAL_SETTLE = 0.15
READY_TIMEOUT = 12.0
STALE_WAIT = 4.0
STABILITY_DELAY = 0.12
STATE_HASH_LIMIT = 5


def log(message: str, level: str = "INFO") -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    line = f"{stamp} [{level}] {message}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
    except OSError:
        pass


def _image_hash(image: np.ndarray) -> str:
    return hashlib.sha256(image.tobytes()).hexdigest()


def _load_recent_hashes() -> list[str]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        values = data.get("recent_puzzle_hashes", [])
        if not isinstance(values, list):
            return []
        return [str(value) for value in values if isinstance(value, str)][-STATE_HASH_LIMIT:]
    except (OSError, ValueError, TypeError):
        return []


def _save_recent_hashes(hashes: list[str]) -> None:
    unique = []
    for value in hashes:
        if value and value not in unique:
            unique.append(value)
    unique = unique[-STATE_HASH_LIMIT:]
    data = {
        "recent_puzzle_hashes": unique,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        temp_file = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
        temp_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_file.replace(STATE_FILE)
    except OSError as exc:
        log(f"写入拼图指纹失败: {exc}", "WARN")


def _ensure_foreground(hwnd: int) -> bool:
    if xk_macro._is_foreground(hwnd):
        return True
    if not xk_macro.focus_window(hwnd):
        return False
    time.sleep(0.05)
    return xk_macro._is_foreground(hwnd)


def _components(mask: np.ndarray):
    """返回 mask 中所有四连通域: [(像素数, (min_x, min_y, max_x, max_y), 是否接触边界)]. """
    height, width = mask.shape
    visited = np.zeros((height, width), dtype=bool)
    found = []
    for y in range(height):
        row = mask[y]
        if not row.any():
            continue
        for x in np.flatnonzero(row):
            if visited[y, x]:
                continue
            stack = [(int(y), int(x))]
            visited[y, x] = True
            count = 0
            min_x = max_x = int(x)
            min_y = max_y = int(y)
            touches_border = False
            while stack:
                cy, cx = stack.pop()
                count += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                if cx in (0, width - 1) or cy in (0, height - 1):
                    touches_border = True
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            found.append((count, (min_x, min_y, max_x, max_y), touches_border))
    found.sort(reverse=True)
    return found


def detect_hole(image: np.ndarray):
    """在拼图中寻找目标缺口.

    缺口由一种纯色填充, 但配色随拼图变化, 因此不能使用固定 RGB.
    改为遍历高频纯色, 选取尺寸、填充率和位置符合拼图块的连通域.
    返回 (bbox, pixels, color) 或 (None, 0, None).
    """
    height, width = image.shape[:2]
    scale = width / BASE_IMAGE_WIDTH
    min_area = 1500.0 * scale * scale
    max_area = 7000.0 * scale * scale
    min_width = 42.0 * scale
    max_width = 100.0 * scale
    min_height = 48.0 * scale
    max_height = 115.0 * scale

    # 把 RGB 打包成一个 uint32 后做一维计数, 比按 axis=0 对三列去重快很多.
    packed = image[:, :, 0].astype(np.uint32) << 16
    packed |= image[:, :, 1].astype(np.uint32) << 8
    packed |= image[:, :, 2].astype(np.uint32)
    values, counts = np.unique(packed.ravel(), return_counts=True)
    eligible = np.flatnonzero(counts >= min_area)
    if eligible.size == 0:
        return None, 0, None
    order = eligible[np.argsort(counts[eligible])[::-1]][:60]
    candidates = []
    for index in order:
        value = int(values[index])
        mask = packed == value
        components = _components(mask)
        if not components:
            continue
        count, bbox, touches_border = components[0]
        if count < min_area or count > max_area or touches_border:
            continue
        x0, y0, x1, y1 = bbox
        box_width = x1 - x0 + 1
        box_height = y1 - y0 + 1
        if not (min_width <= box_width <= max_width and min_height <= box_height <= max_height):
            continue
        fill = count / (box_width * box_height)
        aspect = box_width / box_height
        if fill < 0.65 or fill > 0.97:
            continue
        if aspect < 0.55 or aspect > 1.25:
            continue
        color = [(value >> 16) & 255, (value >> 8) & 255, value & 255]
        candidates.append((count, bbox, color, round(fill, 3)))
    if not candidates:
        return None, 0, None
    # 缺口是纯色大块; 符合条件的候选中面积最大的就是目标.
    count, bbox, color, _fill = max(candidates, key=lambda item: item[0])
    return bbox, count, color


def find_captcha_widgets(page):
    if not page.dialog_visible(xk_macro.CAPTCHA_TITLE):
        return None, None
    puzzle = None
    for element in page.find(control_type=UIA.ControlType.ImageControl, visible=True):
        try:
            if element.CurrentAutomationId == "puzzleBox":
                puzzle = element
                break
        except Exception:
            pass
    slider = None
    for element in page.find(control_type=UIA.ControlType.GroupControl, visible=True):
        try:
            if element.CurrentClassName.strip() == "slider-btn":
                slider = element
                break
        except Exception:
            pass
    return puzzle, slider


def drag_slider(hwnd: int, start_x: int, start_y: int, delta_x: int) -> bool:
    if not xk_macro.focus_window(hwnd):
        return False
    if not xk_macro._is_foreground(hwnd):
        return False
    auto = xk_macro.auto
    screen_width, screen_height = auto.GetScreenSize()
    end_x = start_x + int(round(delta_x))
    end_y = start_y
    auto.SetCursorPos(start_x, start_y)
    time.sleep(0.05)
    auto.mouse_event(
        auto.MouseEventFlag.LeftDown | auto.MouseEventFlag.Absolute,
        start_x * 65535 // screen_width,
        start_y * 65535 // screen_height,
        0,
        0,
    )
    time.sleep(0.04)
    steps = 40
    for index in range(1, steps + 1):
        t = index / steps
        eased = 0.5 - 0.5 * math.cos(math.pi * t)
        x = int(round(start_x + delta_x * eased))
        y = start_y + (1 if index in (19, 20, 21) else 0)
        auto.mouse_event(
            auto.MouseEventFlag.Move | auto.MouseEventFlag.Absolute,
            x * 65535 // screen_width,
            y * 65535 // screen_height,
            0,
            0,
        )
        time.sleep(0.009)
    time.sleep(0.05)
    auto.mouse_event(
        auto.MouseEventFlag.LeftUp | auto.MouseEventFlag.Absolute,
        end_x * 65535 // screen_width,
        end_y * 65535 // screen_height,
        0,
        0,
    )
    return True


def solve(hwnd: int, dry_run: bool = False) -> int:
    with xk_macro.auto.UIAutomationInitializerInThread():
        window = xk_macro.auto.ControlFromHandle(hwnd)
        if window is None:
            log(f"无法获取窗口句柄 {hwnd}", "ERROR")
            return 3
        page = xk_macro.SelectionPage(window)

        recent_hashes = _load_recent_hashes()
        recent_set = set(recent_hashes)
        stale_since = {}
        stable_hash = None
        last_detected_hash = None
        last_detection = None
        final = None
        if not _ensure_foreground(hwnd):
            log("无法把 Edge 切换到前台", "ERROR")
            return 4
        # 给验证码弹窗留出时间加载这次的新图, 避免使用上一次的残留画面.
        time.sleep(NORMAL_SETTLE if recent_hashes else FIRST_RUN_SETTLE)
        deadline = time.monotonic() + READY_TIMEOUT
        while time.monotonic() < deadline:
            if not page.dialog_visible(xk_macro.CAPTCHA_TITLE):
                log("当前没有可见的图形验证弹窗")
                return 3
            puzzle, slider = find_captcha_widgets(page)
            if puzzle is None or slider is None:
                stable_hash = None
                time.sleep(0.05)
                continue
            if not _ensure_foreground(hwnd):
                log("等待拼图时 Edge 不在前台", "ERROR")
                return 4
            puzzle_rect = page.rect(puzzle)
            try:
                shot = ImageGrab.grab(bbox=puzzle_rect)
            except Exception as exc:
                log(f"截取拼图失败: {exc}", "ERROR")
                return 5
            image = np.asarray(shot.convert("RGB"))
            image_hash = _image_hash(image)
            now = time.monotonic()
            if image_hash in recent_set:
                if image_hash not in stale_since:
                    stale_since[image_hash] = now
                    log(
                        "当前拼图与最近使用过的验证码相同, 等待新图加载 "
                        f"(hash={image_hash[:10]})"
                    )
                if now - stale_since[image_hash] < STALE_WAIT:
                    stable_hash = None
                    time.sleep(0.1)
                    continue
                log(f"等待 {STALE_WAIT:.0f} 秒后拼图仍未变化, 按当前拼图继续", "WARN")
                recent_set.discard(image_hash)
            if image_hash == last_detected_hash:
                bbox, count, hole_color = last_detection
            else:
                bbox, count, hole_color = detect_hole(image)
                last_detected_hash = image_hash
                last_detection = (bbox, count, hole_color)
            if bbox is None:
                stable_hash = None
                time.sleep(0.1)
                continue
            if stable_hash == image_hash:
                final = (
                    puzzle_rect,
                    bbox,
                    count,
                    hole_color,
                    image_hash,
                    page.rect(slider),
                )
                break
            stable_hash = image_hash
            time.sleep(STABILITY_DELAY)
        if final is None:
            log("没有识别到稳定的目标缺口", "ERROR")
            return 5

        puzzle_rect, box, count, hole_color, image_hash, slider_rect = final
        if not page.dialog_visible(xk_macro.CAPTCHA_TITLE):
            log("拖动前图形验证弹窗已消失")
            return 3
        box_width = puzzle_rect[2] - puzzle_rect[0]
        target_center_x = puzzle_rect[0] + (box[0] + box[2]) / 2.0
        initial_piece_center_x = puzzle_rect[0] + box_width * PIECE_CENTER_RATIO
        delta = target_center_x - initial_piece_center_x
        start_x = (slider_rect[0] + slider_rect[2]) // 2
        start_y = (slider_rect[1] + slider_rect[3]) // 2
        log(
            f"puzzle={puzzle_rect} hole_bbox={box} pixels={count} "
            f"hole_color={hole_color} hash={image_hash[:10]} "
            f"target_center={target_center_x:.1f} piece_center={initial_piece_center_x:.1f} "
            f"delta={delta:.1f} slider={slider_rect}"
        )
        if dry_run:
            log("dry-run: 未拖动")
            return 0
        if delta <= 1:
            log("目标偏移不合理, 取消拖动", "ERROR")
            return 5
        recent_hashes = [value for value in recent_hashes if value != image_hash]
        recent_hashes.append(image_hash)
        recent_hashes = recent_hashes[-STATE_HASH_LIMIT:]
        _save_recent_hashes(recent_hashes)
        if not drag_slider(hwnd, start_x, start_y, int(round(delta))):
            log("无法让 Edge 保持前台或无法发送鼠标拖动", "ERROR")
            return 4
        end = time.monotonic() + 6.0
        while time.monotonic() < end:
            if not page.dialog_visible(xk_macro.CAPTCHA_TITLE):
                log("图形验证弹窗已消失", "OK")
                return 0
            time.sleep(0.05)
        log("已拖动滑块, 但图形验证弹窗仍在", "ERROR")
        return 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--hwnd", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args, _unknown = parser.parse_known_args(argv)

    # 防止同时启动多个求解器.
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "FudanXkCaptchaSolver")
    if not mutex:
        log("无法创建求解器互斥体", "ERROR")
        return 4
    try:
        if kernel32.GetLastError() == 183:
            log("已有另一个验证码求解器在运行, 本次退出", "WARN")
            return 4
        if args.hwnd:
            hwnd = int(args.hwnd, 0)
        else:
            try:
                window, _page = xk_macro.find_selection_window()
                hwnd = int(window.NativeWindowHandle)
            except Exception as exc:
                log(f"无法找到选课窗口: {exc}", "ERROR")
                return 3
        return solve(hwnd, dry_run=args.dry_run)
    finally:
        if mutex:
            kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    sys.exit(main())

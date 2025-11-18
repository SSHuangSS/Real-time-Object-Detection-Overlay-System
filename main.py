# === Window capture + YOLO + Auto Actions (Trails in the Sky) ===
import time, ctypes, threading, math
import numpy as np
import cv2 as cv
import win32gui, win32ui, win32con
import win32api

# -------------------- Utils --------------------
def center_of(c):
    return (c['x'] + c['w'] * 0.5, c['y'] + c['h'] * 0.5)

def biased_axis_direction(ex, ey, cx, cy, x_bias=2.0, y_bias=1.0):
    """回傳 'left'/'right'/'up'/'down'，x_bias>y_bias 表示更偏向水平"""
    dx = cx - ex
    dy = cy - ey
    if abs(dx) * x_bias >= abs(dy) * y_bias:
        return 'right' if dx > 0 else 'left'
    else:
        return 'down' if dy > 0 else 'up'

def find_best_by_name(coords, name, pick='max_conf'):
    name = name.strip().lower()
    cand = [c for c in coords if c['class_name'].strip().lower() == name]
    if not cand:
        return None
    if pick == 'max_conf':
        return max(cand, key=lambda c: c['conf'])
    if pick == 'largest':
        return max(cand, key=lambda c: c['w'] * c['h'])
    return cand[0]

def nearest_by_name(coords, name, pt):
    name = name.strip().lower()
    cand = [c for c in coords if c['class_name'].strip().lower() == name]
    if not cand:
        return None
    px, py = pt
    return min(cand, key=lambda c: (center_of(c)[0] - px) ** 2 + (center_of(c)[1] - py) ** 2)

def draw_hud(vis, lines, tl=(10, 10), pad=8):
    """左上角半透明 HUD。lines 為多行字串陣列。"""
    if not lines:
        return vis
    x, y = tl
    line_h = 22
    w = max(cv.getTextSize(s, cv.FONT_HERSHEY_SIMPLEX, 0.6, 2)[0][0] for s in lines) + pad*2
    h = line_h*len(lines) + pad*2
    overlay = vis.copy()
    cv.rectangle(overlay, (x, y), (x + w, y + h), (0, 0, 0), -1)
    cv.addWeighted(overlay, 0.35, vis, 0.65, 0, vis)
    for i, s in enumerate(lines):
        ty = y + pad + line_h*(i+1) - 6
        cv.putText(vis, s, (x + pad, ty), cv.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, lineType=cv.LINE_AA)
    return vis

# ---------- Optional: Desktop Duplication ----------
try:
    import dxcam
    HAVE_DXCAM = True
except Exception:
    HAVE_DXCAM = False

# DPI awareness（避免縮放導致座標錯位）
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

# ---------- Helpers ----------
def get_client_rect(hwnd):
    l, t, r, b = win32gui.GetClientRect(hwnd)
    w = max(0, r - l)
    h = max(0, b - t)
    x, y = win32gui.ClientToScreen(hwnd, (0, 0))
    return x, y, w, h

# ---------- Window Capture ----------
class WindowCapture:
    """dxcam（低延遲）-> PrintWindow -> BitBlt。回傳 RGB。只抓 client 區域。"""
    def __init__(self, window_name, prefer_dxcam=True, allow_printwindow=True):
        self.hwnd = win32gui.FindWindow(None, window_name)
        if not self.hwnd:
            raise RuntimeError(f"Window not found: {window_name}")
        self.prefer_dxcam = prefer_dxcam and HAVE_DXCAM
        self.allow_printwindow = allow_printwindow
        self._refresh_geometry()
        self.cam = None
        self.prev_region = None
        self._dx_started = False

        if self.prefer_dxcam:
            try:
                self.cam = dxcam.create(output_idx=0, max_buffer_len=1)
            except Exception:
                self.cam = None
                self.prefer_dxcam = False

    def _refresh_geometry(self):
        self.cx, self.cy, self.cw, self.ch = get_client_rect(self.hwnd)
        L, T, R, B = win32gui.GetWindowRect(self.hwnd)
        self.wx, self.wy, self.W, self.H = L, T, (R - L), (B - T)

    def _capture_dxcam(self):
        if not self.cam:
            return None
        self._refresh_geometry()
        if self.cw <= 0 or self.ch <= 0:
            return None

        # 全域→顯示器相對座標 + clamp
        try:
            hmon = win32api.MonitorFromWindow(self.hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            mi = win32api.GetMonitorInfo(hmon)
            mon_l, mon_t, mon_r, mon_b = mi["Monitor"]
            mon_w = mon_r - mon_l
            mon_h = mon_b - mon_t
            l = self.cx - mon_l; t = self.cy - mon_t
            r = l + self.cw;     b = t + self.ch
            l = max(0, min(mon_w - 1, l))
            t = max(0, min(mon_h - 1, t))
            r = max(l + 1, min(mon_w, r))
            b = max(t + 1, min(mon_h, b))
            if r - l < 2 or b - t < 2:
                return None
            region = (int(l), int(t), int(r), int(b))
        except Exception:
            return None

        try:
            if not self._dx_started:
                self.cam.start(region=region, target_fps=60)
                self._dx_started = True
                time.sleep(0.005)
            elif self.prev_region != region:
                try:
                    if getattr(self.cam, "change_region", None):
                        self.cam.change_region(region)
                    else:
                        raise RuntimeError("no change_region")
                except Exception:
                    try:
                        self.cam.stop()
                    except Exception:
                        pass
                    self._dx_started = False
                    self.cam.start(region=region, target_fps=60)
                    self._dx_started = True
                    time.sleep(0.005)
        except Exception:
            return None

        self.prev_region = region

        try:
            frame = self.cam.get_latest_frame()
        except Exception:
            frame = None
        if frame is None:
            return None
        return np.ascontiguousarray(frame)  # RGB

    def _capture_printwindow(self):
        self._refresh_geometry()
        if self.W <= 0 or self.H <= 0 or self.cw <= 0 or self.ch <= 0:
            return None
        hwndDC = win32gui.GetWindowDC(self.hwnd)
        if not hwndDC:
            return None
        srcdc = memdc = bmp = None
        try:
            srcdc = win32ui.CreateDCFromHandle(hwndDC)
            memdc = srcdc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(srcdc, self.W, self.H)
            memdc.SelectObject(bmp)
            PW_RENDERFULLCONTENT = 0x00000002
            res = ctypes.windll.user32.PrintWindow(self.hwnd, memdc.GetSafeHdc(), PW_RENDERFULLCONTENT)
            if res != 1:
                return None
            info = bmp.GetInfo()
            raw = bmp.GetBitmapBits(True)
        finally:
            if memdc: memdc.DeleteDC()
            if srcdc: srcdc.DeleteDC()
            win32gui.ReleaseDC(self.hwnd, hwndDC)
            if bmp: win32gui.DeleteObject(bmp.GetHandle())

        img = np.frombuffer(raw, dtype=np.uint8).reshape((info['bmHeight'], info['bmWidth'], 4))
        img = img[..., :3][:, :, ::-1]  # BGRA->RGB

        # 裁成 client 區域
        off_x = self.cx - self.wx
        off_y = self.cy - self.wy
        if off_x < 0 or off_y < 0:
            return None
        img = img[off_y:off_y + self.ch, off_x:off_x + self.cw, :]
        return np.ascontiguousarray(img)

    def _capture_bitblt(self):
        if win32gui.IsIconic(self.hwnd):
            return None
        self._refresh_geometry()
        if self.cw <= 0 or self.ch <= 0:
            return None
        hdc_client = win32gui.GetDC(self.hwnd)
        if not hdc_client:
            return None
        srcDC = memDC = bmp = None
        try:
            srcDC = win32ui.CreateDCFromHandle(hdc_client)
            memDC = srcDC.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(srcDC, self.cw, self.ch)
            memDC.SelectObject(bmp)
            memDC.BitBlt((0, 0), (self.cw, self.ch), srcDC, (0, 0), win32con.SRCCOPY)
            info = bmp.GetInfo()
            raw = bmp.GetBitmapBits(True)
        finally:
            if memDC: memDC.DeleteDC()
            if srcDC: srcDC.DeleteDC()
            win32gui.ReleaseDC(self.hwnd, hdc_client)
            if bmp: win32gui.DeleteObject(bmp.GetHandle())

        img = np.frombuffer(raw, dtype=np.uint8).reshape((info['bmHeight'], info['bmWidth'], 4))
        img = img[..., :3][:, :, ::-1]
        return np.ascontiguousarray(img)

    def get_screenshot(self):
        if self.prefer_dxcam and self.cam is not None:
            img = self._capture_dxcam()
            if img is not None:
                return img
        if self.allow_printwindow:
            img = self._capture_printwindow()
            if img is not None:
                return img
        return self._capture_bitblt()

    def stop(self):
        try:
            if self.cam and getattr(self.cam, "is_capturing", False):
                self.cam.stop()
        except Exception:
            pass

# ---------- SendInput（鍵鼠動作） ----------
PUL = ctypes.POINTER(ctypes.c_ulong)

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_uint),
                ("time", ctypes.c_uint),
                ("dwExtraInfo", PUL)]

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_uint),
                ("dwFlags", ctypes.c_uint),
                ("time", ctypes.c_uint),
                ("dwExtraInfo", PUL)]

class INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint), ("union", INPUT_UNION)]

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_KEYUP    = 0x0002

MOUSEEVENTF_MOVE        = 0x0001
MOUSEEVENTF_ABSOLUTE    = 0x8000
MOUSEEVENTF_RIGHTDOWN   = 0x0008
MOUSEEVENTF_RIGHTUP     = 0x0010
MOUSEEVENTF_LEFTDOWN    = 0x0002
MOUSEEVENTF_LEFTUP      = 0x0004
KEYEVENTF_EXTENDEDKEY   = 0x0001  # 對於某些鍵（如方向鍵、NumPad Enter）需要

# 方向鍵/Enter 的掃碼
SCAN_ENTER = 0x1C
SCAN_UP    = 0x48
SCAN_DOWN  = 0x50
SCAN_LEFT  = 0x4B
SCAN_RIGHT = 0x4D

def key_down_scancode(scan, extended=False):
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    down = INPUT(type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(0, scan, flags, 0, None)))
    ctypes.windll.user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(down))

def key_up_scancode(scan, extended=False):
    flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    up = INPUT(type=INPUT_KEYBOARD, union=INPUT_UNION(ki=KEYBDINPUT(0, scan, flags, 0, None)))
    ctypes.windll.user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(up))

def key_hold_scancode(scan, hold_s, extended=False):
    key_down_scancode(scan, extended=extended)
    time.sleep(max(0.0, hold_s))
    key_up_scancode(scan, extended=extended)

def key_press_scancode(scan, hold_s=0.03, extended=False):
    key_down_scancode(scan, extended=extended)
    time.sleep(max(0.0, hold_s))
    key_up_scancode(scan, extended=extended)

def key_press_vkey(vk, hold_s=0.03, extended=False):
    """
    使用 VK code 的備援按鍵（這裡用 win32api.keybd_event 簡單處理）
    """
    win32api.keybd_event(vk, 0, 0, 0)
    time.sleep(max(0.0, hold_s))
    win32api.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)

def press_enter_robust(hold_s=0.12, repeats=1, gap_s=0.08):
    """
    更可靠的 Enter：先用掃碼，再用 VK_RETURN 當後援；可設定重複次數與按住時間。
    """
    # 1) 掃碼路徑（主 Enter 的掃碼 0x1C）
    try:
        key_press_scancode(SCAN_ENTER, hold_s=hold_s)
        time.sleep(gap_s)
    except Exception:
        pass

    # 2) VK 路徑（VK_RETURN = 0x0D）
    for _ in range(repeats):
        try:
            key_press_vkey(0x0D, hold_s=hold_s, extended=False)
        except Exception:
            pass
        time.sleep(gap_s)

def bring_to_foreground(hwnd):
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.03)
    except Exception:
        pass

def get_client_center(hwnd):
    x, y, w, h = get_client_rect(hwnd)
    return x + w//2, y + h//2

# ---------- 動作執行器（背景執行緒 + 冷卻） ----------
class ActionExecutor:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.lock = threading.Lock()
        self.running = False
        self.last_ts = {"enter": 0}
        self.cooldown = {"enter": 0.20}  # 最低節流（額外於函式參數）
        self.walk_scale = 0.5   # 60% 時長 → 走更短、更慢

    def set_walk_speed(self, scale=None, preset=None):
        """可在程式執行中調整：preset='slow'|'normal'|'fast' 或 scale=0.3~1.5"""
        if preset:
            table = {'slow': 0.45, 'normal': 0.75, 'fast': 1.00}
            self.walk_scale = table.get(preset.lower(), self.walk_scale)
        elif scale is not None:
            try:
                self.walk_scale = max(0.2, min(1.5, float(scale)))
            except Exception:
                pass

    def _can_trigger(self, name):
        now = time.time()
        return (now - self.last_ts.get(name, 0)) >= self.cooldown.get(name, 0)

    def press_enter_once(self, hold_s=0.12, cooldown_s=0.30, repeats=1):
        # 防抖：限制觸發頻率
        if not self._can_trigger("enter"):
            return

        def _task():
            with self.lock:
                self.running = True
                self.last_ts["enter"] = time.time()
                bring_to_foreground(self.hwnd)
                press_enter_robust(hold_s=hold_s, repeats=repeats, gap_s=0.08)
                time.sleep(cooldown_s)
                self.running = False

        if not self.running:
            threading.Thread(target=_task, daemon=True).start()

    def step_move(self, direction: str, step_s=0.15, cooldown_s=0.05):
        # 核心：把方向鍵按住時間乘上 walk_scale，整體移動就變慢變短
        actual = max(0.06, step_s * self.walk_scale)

        d = direction.lower()
        if   d.startswith('l'): scan = SCAN_LEFT
        elif d.startswith('r'): scan = SCAN_RIGHT
        elif d.startswith('u'): scan = SCAN_UP
        elif d.startswith('d'): scan = SCAN_DOWN
        else:
            return

        def _task():
            with self.lock:
                self.running = True
                bring_to_foreground(self.hwnd)
                key_hold_scancode(scan, actual, extended=True)
                time.sleep(cooldown_s)
                self.running = False

        if not self.running:
            threading.Thread(target=_task, daemon=True).start()

# ---------- 狀態機 ----------
class StateController:
    """
    高層狀態：
      IDLE →（estelle+cover in walk）→ SEWER_APPROACH → SEWER_WAIT_EXCL → SEWER_ENTER_SPAM
      戰鬥：任何時刻 battle → 按 Enter；battle_end → BATTLE_END_SPAM 直到 walk
      pos1：看到 position1 & enemy → APPROACH_ENEMY_POS1（武裝 pos1）；戰後跳 NAV_TO_POS2
      pos2：NAV_TO_POS2 → APPROACH_ENEMY_REST/APPROACH_REST → exclamation → SEWER_ENTER_SPAM
    """
    def __init__(self, executor, distance_tol_px=120, approach_step_s=0.18):
        self.executor = executor
        self.state = 'IDLE'
        self.distance_tol_px = distance_tol_px
        self.approach_step_s = approach_step_s
        self._last_seen = {'battle':0, 'walk':0, 'ladder':0, 'exclamation':0,
                           'cover':0, 'estelle':0, 'position1':0}
        self._seen_timeout = 2.5
        self._last_dist_px = None
        self._hud_label = "IDLE"

        self._idle_seen_ec_streak = 0
        self._idle_start_tol_frames = 3

        # 戰後要直接去 NAV_TO_POS2（主線優先級）
        self._go_nav2_after_battle = False

        self._resume_target = None
        self._resume_until_ts = 0.0
        self._resume_ttl = 8.0

        # Exclamation 等待參數（舊的進階版函式現在沒有用到，但保留變數無害）
        self._wait_excl_enter_ts = 0.0
        self._wait_excl_min_dwell = 0.30
        self._wait_excl_max_wait  = 4.0
        self._excl_confirm_frames = 2
        self._excl_seen_streak    = 0

        # 任務 2/3/4
        self._right_bias = 2.5
        self._pos1_armed = False

        # 移動節奏
        self._move_cd_ts = 0.0
        self._move_cd = 0.10
        self._zigzag = 0

        # 任務 1：敵人戰鬥流程 flag
        self.enemy_battled = False

        # hero proxy / occlusion 相關
        self._hero_last_xy = None
        self._hero_seen_ts = 0.0
        self._hero_ttl = 3.0

        # REST/對話相關（節奏參數）
        self.rest_move_step_s = 0.12
        self.rest_move_cooldown = 0.10

        self.rest_blind_step_s = 0.60
        self.rest_blind_cooldown = 0.08
        self._blind_cd = 1.5

        self.rest_pause_before_open = 0.45
        self.rest_open_guard = 1.10

        self.dialog_enter_hold = 0.12
        self.dialog_enter_cd = 0.45
        self.dialog_grace = 0.60

        # Ladder 相關
        self.ladder_move_step_s = 0.10
        self.ladder_move_cooldown = 0.12
        self.ladder_blind_step_s = 0.50
        self.ladder_blind_cooldown = 0.10
        self.ladder_pause_before_open = 0.45
        self.ladder_open_guard = 1.10
        self.ladder_enter_hold = 0.12
        self.ladder_enter_cd = 0.45
        self.ladder_cover_grace = 0.50

        # 近距離遲滯與微推設定
        self.rest_enter_tol_ratio = 0.85
        self.rest_exit_tol_ratio  = 1.25
        self.rest_nudge_step_s    = 0.10
        self.rest_nudge_cooldown  = 0.15
        self.rest_nudge_every     = 0.50

        # 慢速對話 Enter 節奏
        self.dialog_enter_hold_slow = 0.14
        self.dialog_enter_cd_slow   = 0.55

    def _update_hero_proxy(self, est):
        if est is None:
            return
        x, y = center_of(est)
        self._hero_last_xy = (x, y)
        self._hero_seen_ts = time.time()

    def _get_hero(self, coords):
        for name in ('estelle', 'joshua', 'hero', 'player'):
            e = find_best_by_name(coords, name)
            if e is not None:
                return e, name
        return None, None

    def _get_anchor_xy(self):
        if self._hero_last_xy and (time.time() - self._hero_seen_ts) <= self._hero_ttl:
            return self._hero_last_xy
        return None

    def _enter_wait_exclamation(self):
        self.state = 'SEWER_WAIT_EXCL'
        self._hud_label = 'SEWER_WAIT_EXCL'
        self._wait_excl_enter_ts = time.time()
        self._excl_seen_streak = 0

    def _set_resume(self, target, ttl=None):
        self._resume_target = target
        self._resume_until_ts = time.time() + (self._resume_ttl if ttl is None else ttl)

    def _take_resume_if_valid(self):
        if self._resume_target and time.time() <= self._resume_until_ts:
            return self._resume_target
        self._resume_target = None
        return None

    def _clear_resume(self):
        self._resume_target = None
        self._resume_until_ts = 0.0

    def _mark_seen(self, name):
        self._last_seen[name] = time.time()

    def _is_recent(self, name):
        return (time.time() - self._last_seen.get(name, 0)) <= self._seen_timeout

    def get_hud_label(self):
        if self._is_recent('battle'):
            return "BATTLE: pressing Enter"
        if self.state == 'SEWER_APPROACH' and self._last_dist_px is not None:
            return f"SEWER_APPROACH  dist={self._last_dist_px:.1f}px"
        return self._hud_label

    # --- 任務 1：戰鬥中持續 Enter ---
    def _battle_loop(self, names):
        if 'battle' in names:
            self._mark_seen('battle')
            self.executor.press_enter_once(hold_s=0.12, cooldown_s=0.25)

    # --- 下水道任務：啟動條件 ---
    def _maybe_start_sewer(self, names, coords):
        if self.state != 'IDLE':
            return
        if 'walk' in names:
            self._mark_seen('walk')

        est = find_best_by_name(coords, 'estelle')
        cov = find_best_by_name(coords, 'cover')

        if est is not None and cov is not None:
            self._idle_seen_ec_streak += 1
        else:
            self._idle_seen_ec_streak = 0

        # 原條件（含 walk）
        if est is not None and cov is not None and self._is_recent('walk'):
            self._mark_seen('estelle'); self._mark_seen('cover')
            self.state = 'SEWER_APPROACH'
            return

        # 後援條件（沒 walk 也能開）
        if self._idle_seen_ec_streak >= self._idle_start_tol_frames:
            self._mark_seen('estelle'); self._mark_seen('cover')
            self.state = 'SEWER_APPROACH'
            return

    def _sewer_approach(self, coords, vis=None):
        names = {c['class_name'].strip().lower() for c in coords}

        est = find_best_by_name(coords, 'estelle')
        if est is None:
            self._last_dist_px = None
            self._hud_label = 'SEWER_APPROACH'
            setattr(self, "_approach_excl_enter_sent", False)
            return
        self._mark_seen('estelle')

        cov = nearest_by_name(coords, 'cover', center_of(est))
        if cov is None:
            self._last_dist_px = None
            self._hud_label = 'SEWER_APPROACH'
            setattr(self, "_approach_excl_enter_sent", False)
            return
        self._mark_seen('cover')

        (ex, ey) = center_of(est); (cx, cy) = center_of(cov)
        dist = math.hypot(ex - cx, ey - cy)
        self._last_dist_px = dist
        self._hud_label = 'SEWER_APPROACH'

        if vis is not None:
            cv.line(vis, (int(ex), int(ey)), (int(cx), int(cy)), (0, 255, 255), 2)
            cv.putText(vis, f"{dist:.1f}px", (int((ex+cx)/2), int((ey+cy)/2)-8),
                       cv.FONT_HERSHEY_SIMPLEX, 0.6, (0,255,255), 2, lineType=cv.LINE_AA)

        # 看到驚嘆號就按 Enter → 切 SEWER_ENTER_SPAM
        if 'exclamation' in names:
            if not getattr(self, "_approach_excl_enter_sent", False) and not self.executor.running:
                self._hud_label = 'SEWER_APPROACH → ENTER'
                self.executor.press_enter_once(hold_s=0.14, cooldown_s=0.35, repeats=1)
                self._approach_excl_enter_sent = True
            self.state = 'SEWER_ENTER_SPAM'
            self._hud_label = 'SEWER_ENTER_SPAM (from approach)'
            return
        else:
            if getattr(self, "_approach_excl_enter_sent", False):
                self._approach_excl_enter_sent = False

        # 遲滯：進/出門檻
        enter_tol = self.distance_tol_px
        exit_tol  = self.distance_tol_px * 1.15
        prev_close = (self._last_dist_px is not None and self._last_dist_px <= enter_tol)
        thresh = exit_tol if prev_close else enter_tol

        if dist > thresh:
            direction = biased_axis_direction(ex, ey, cx, cy, x_bias=1.1, y_bias=1.0)
            now = time.time()
            if now - self._move_cd_ts >= self._move_cd:
                self._move_cd_ts = now
                step = self.approach_step_s
                if direction in ('right', 'down'):
                    step *= 1.20
                self.executor.step_move(direction, step_s=step, cooldown_s=0.04)
        else:
            self._enter_wait_exclamation()

    # 簡化版 wait_exclamation（目前實際使用的是這個）
    def _sewer_wait_exclamation(self, names):
        self._hud_label = 'SEWER_WAIT_EXCL'
        if 'exclamation' in names:
            self._mark_seen('exclamation')
            self.state = 'SEWER_ENTER_SPAM'
            self._hud_label = 'SEWER_ENTER_SPAM'

    def _sewer_enter_spam(self, names):
        self._hud_label = 'SEWER_ENTER_SPAM'
        self.executor.press_enter_once(hold_s=0.5, cooldown_s=0.35)
        if 'ladder' in names:
            self._mark_seen('ladder')
            self._clear_resume()
            self._start_move_to_pos1()
            self._hud_label = 'MOVE_TO_POS1'

    def _battle_end_spam(self, names):
        self._hud_label = 'BATTLE_END_SPAM'
        self.executor.press_enter_once(hold_s=0.14, cooldown_s=0.35)

        if 'walk' in names:
            self._mark_seen('walk')

            if self._go_nav2_after_battle:
                self._go_nav2_after_battle = False
                self._clear_resume()
                self.state = 'NAV_TO_POS2'
                self._hud_label = 'NAV_TO_POS2'
                return

            if self._pos1_armed and self._is_recent('position1'):
                self._pos1_armed = False
                self._clear_resume()
                self.state = 'NAV_TO_POS2'
                self._hud_label = 'NAV_TO_POS2'
                return

            resume = self._take_resume_if_valid()
            if resume == 'APPROACH_REST':
                self.state = 'APPROACH_REST'; self._hud_label = 'APPROACH_REST'; return
            if resume == 'NAV_TO_POS2':
                self.state = 'NAV_TO_POS2'; self._hud_label = 'NAV_TO_POS2'; return
            if resume == 'FIND_LADDER':
                self.state = 'FIND_LADDER'; self._hud_label = 'FIND_LADDER'; return
            if resume == 'APPROACH_LADDER':
                self.state = 'APPROACH_LADDER'; self._hud_label = 'APPROACH_LADDER'; return

            self.state = 'IDLE'
            self._hud_label = 'IDLE'

    # === 任務切換：下水道完成後，啟動「往左上到 position1」 ===
    def _start_move_to_pos1(self):
        self.state = 'MOVE_TO_POS1'
        self._hud_label = 'MOVE_TO_POS1'
        self.enemy_battled = False
        self._zigzag = 0
        self._move_cd_ts = 0.0

    def _move_to_position1(self, names, coords):
        self._hud_label = 'MOVE_TO_POS1'

        if 'enemy' in names:
            self._go_nav2_after_battle = True
            self.state = 'APPROACH_ENEMY'
            self._hud_label = 'APPROACH_ENEMY'
            return

        est = find_best_by_name(coords, 'estelle')
        if est is not None:
            pos1 = nearest_by_name(coords, 'position1', center_of(est))
        else:
            pos1 = None

        if est is not None and pos1 is not None:
            ex, ey = center_of(est); px, py = center_of(pos1)
            if math.hypot(ex - px, ey - py) <= self.distance_tol_px * 1.2:
                self._mark_seen('position1')
                self.state = 'MOVE_UP'
                self._hud_label = 'MOVE_UP'
                return

        now = time.time()
        if now - self._move_cd_ts >= self._move_cd:
            self._move_cd_ts = now
            if (self._zigzag % 2) == 0:
                self.executor.step_move('left', step_s=1.50, cooldown_s=0.03)
            else:
                self.executor.step_move('up',   step_s=0.50, cooldown_s=0.03)
            self._zigzag += 1

    def _move_up_after_pos1(self, names, coords):
        self._hud_label = 'MOVE_UP'
        if 'enemy' in names:
            self._go_nav2_after_battle = True
            self.state = 'APPROACH_ENEMY_POS1'
            self._hud_label = 'APPROACH_ENEMY_POS1'
            self._pos1_armed = True
            return
        now = time.time()
        if now - self._move_cd_ts >= self._move_cd:
            self._move_cd_ts = now
            self.executor.step_move('up', step_s=0.5, cooldown_s=0.03)

    def _approach_enemy(self, names, coords, vis=None):
        self._hud_label = 'APPROACH_ENEMY'
        if 'battle' in names:
            self.enemy_battled = True
        if self.enemy_battled and ('walk' in names) and ('battle' not in names):
            self.state = 'IDLE'
            self._hud_label = 'IDLE'
            return
        est = find_best_by_name(coords, 'estelle')
        if est is None:
            return
        target = nearest_by_name(coords, 'enemy', center_of(est))
        if target is None:
            self.state = 'MOVE_TO_POS1'
            self._hud_label = 'MOVE_TO_POS1'
            return
        (ex, ey) = center_of(est); (tx, ty) = center_of(target)
        if vis is not None:
            cv.line(vis, (int(ex), int(ey)), (int(tx), int(ty)), (0, 200, 255), 2)
            cv.putText(vis, "to ENEMY", (int((ex+tx)/2), int((ey+ty)/2)-10),
                       cv.FONT_HERSHEY_SIMPLEX, 0.6, (0,200,255), 2, lineType=cv.LINE_AA)
        dx, dy = tx - ex, ty - ey
        now = time.time()
        if now - self._move_cd_ts >= self._move_cd:
            self._move_cd_ts = now
            if abs(dx) >= abs(dy):
                self.executor.step_move('left' if dx < 0 else 'right', step_s=0.14, cooldown_s=0.03)
            else:
                self.executor.step_move('up' if dy < 0 else 'down',     step_s=0.14, cooldown_s=0.03)

    def _approach_enemy_pos1(self, coords):
        est = find_best_by_name(coords, 'estelle')
        if est is None:
            self._hud_label = 'APPROACH_ENEMY_POS1'
            return
        enemy = nearest_by_name(coords, 'enemy', center_of(est))
        if enemy is None:
            self._hud_label = 'APPROACH_ENEMY_POS1'
            return
        ex, ey = center_of(est); cx, cy = center_of(enemy)
        dist = math.hypot(ex - cx, ey - cy)
        self._hud_label = f'APPROACH_ENEMY_POS1 d={dist:.1f}px'
        if dist > self.distance_tol_px:
            direction = biased_axis_direction(ex, ey, cx, cy, x_bias=1.0, y_bias=1.0)
            self.executor.step_move(direction, step_s=self.approach_step_s)

    # 後面 NAV_TO_POS2 / APPROACH_REST / FIND_LADDER / APPROACH_LADDER
    # 都沿用你原本的邏輯（這裡不改動，只貼你給的版本）

    def _nav_to_position2(self, coords):
        self._set_resume('NAV_TO_POS2')
        self._hud_label = 'NAV_TO_POS2'
        names = {c['class_name'].strip().lower() for c in coords}

        if 'enemy' in names:
            self.state = 'APPROACH_ENEMY_REST'
            return

        est = (find_best_by_name(coords, 'estelle')
               or find_best_by_name(coords, 'joshua')
               or find_best_by_name(coords, 'hero')
               or find_best_by_name(coords, 'player'))
        if est is not None:
            self._update_hero_proxy(est)

        anchor = center_of(est) if est is not None else self._get_anchor_xy()

        if anchor is not None:
            pos2 = nearest_by_name(coords, 'position2', anchor)
        else:
            pos2 = find_best_by_name(coords, 'position2', pick='max_conf')

        if pos2 is None:
            if not self.executor.running:
                def _combo_explore():
                    self.executor.step_move('right', step_s=3.2, cooldown_s=0.05)
                    time.sleep(3.05)
                    self.executor.step_move('down', step_s=0.4, cooldown_s=0.05)
                threading.Thread(target=_combo_explore, daemon=True).start()
            self._hud_label = 'NAV_TO_POS2 (exploring)'
            return

        if not getattr(self, "_nav2_pos2_combo_done", False) and not self.executor.running:
            def _combo_align():
                self.executor.step_move('down', step_s=0.3, cooldown_s=0.05)
                time.sleep(0.55)
                self.executor.step_move('right', step_s=2.0, cooldown_s=0.05)
            threading.Thread(target=_combo_align, daemon=True).start()
            self._nav2_pos2_combo_done = True

        if anchor is not None:
            rest = nearest_by_name(coords, 'rest', anchor)
        else:
            rest = find_best_by_name(coords, 'rest', pick='max_conf')

        if rest is not None:
            self._set_resume('APPROACH_REST')
            self.state = 'APPROACH_REST'
            self._hud_label = 'APPROACH_REST'
            return

        self._hud_label = 'NAV_TO_POS2 (searching REST)'

    def _approach_enemy_rest(self, coords):
        self._set_resume('APPROACH_REST')
        self._hud_label = 'APPROACH_ENEMY_REST'
        names = {c['class_name'].strip().lower() for c in coords}

        if 'enemy' in names and 'battle' in names:
            self.state = 'APPROACH_ENEMY_REST'
        if 'enemy' in names and 'battle' not in names:
            pass

        est = (find_best_by_name(coords, 'estelle')
               or find_best_by_name(coords, 'joshua')
               or find_best_by_name(coords, 'hero')
               or find_best_by_name(coords, 'player'))
        if est is not None:
            self._update_hero_proxy(est)
        anchor = center_of(est) if est is not None else self._get_anchor_xy()

        if anchor is None:
            if not self.executor.running and (time.time() - getattr(self, "_blind_cd_ts", 0.0)) >= getattr(self, "_blind_cd", 1.5):
                self._blind_cd_ts = time.time()
                self.executor.step_move('right', step_s=0.6, cooldown_s=0.08)
            self._hud_label = 'APPROACH_ENEMY_REST (blind)'
            return

        enemy = nearest_by_name(coords, 'enemy', anchor)
        if enemy is None:
            if not self.executor.running:
                self.executor.step_move('right', step_s=0.35, cooldown_s=0.05)
            self._hud_label = 'APPROACH_ENEMY_REST (searching enemy)'
            return

        ex, ey = anchor
        cx, cy = center_of(enemy)
        dist = math.hypot(ex - cx, ey - cy)
        close_tol = self.distance_tol_px * 0.70
        self._hud_label = f'APPROACH_ENEMY_REST d={dist:.1f}px (tol={close_tol:.1f})'

        now = time.time()
        if not hasattr(self, "_aer_last_progress_d"):
            self._aer_last_progress_d = 1e9
            self._aer_last_progress_ts = now

        if dist > close_tol:
            if now - self._move_cd_ts >= self._move_cd and not self.executor.running:
                self._move_cd_ts = now
                if   dist > self.distance_tol_px * 2.5: step = 0.22
                elif dist > self.distance_tol_px * 1.5: step = 0.18
                else:                                   step = 0.12
                direction = biased_axis_direction(ex, ey, cx, cy, x_bias=1.0, y_bias=1.0)
                self.executor.step_move(direction, step_s=step, cooldown_s=0.03)

            improving = dist < (self._aer_last_progress_d - 2.0)
            if improving:
                self._aer_last_progress_d = dist
                self._aer_last_progress_ts = now
            elif (now - self._aer_last_progress_ts) > 1.2 and not self.executor.running:
                self.executor.step_move('left' if cx<ex else 'right', step_s=0.10, cooldown_s=0.05)
                time.sleep(0.10)
                self.executor.step_move('up' if cy<ey else 'down',   step_s=0.10, cooldown_s=0.05)
                self._aer_last_progress_ts = now
        else:
            if not hasattr(self, "_aer_nudge_ts"): self._aer_nudge_ts = 0.0
            if (now - self._aer_nudge_ts) >= 0.45 and not self.executor.running:
                if abs(cx - ex) >= abs(cy - ey):
                    direction = 'left' if cx < ex else 'right'
                else:
                    direction = 'up' if cy < ey else 'down'
                self.executor.step_move(direction, step_s=0.10, cooldown_s=0.10)
                self._aer_nudge_ts = now

    def _approach_rest(self, coords):
        """
        靠近 rest + 開啟對話的流程（包含慢速 Enter spam）
        """
        self._set_resume('APPROACH_REST')
        names = {c['class_name'].strip().lower() for c in coords}
        now = time.time()

        blind_cd = getattr(self, "_blind_cd", 1.5)
        rest_blind_step_s   = getattr(self, "rest_blind_step_s", 0.60)
        rest_blind_cooldown = getattr(self, "rest_blind_cooldown", 0.08)

        enter_tol_ratio = getattr(self, 'rest_enter_tol_ratio', 0.85)
        exit_tol_ratio  = getattr(self, 'rest_exit_tol_ratio',  1.25)
        rest_move_step_s   = getattr(self, "rest_move_step_s", 0.12)
        rest_move_cooldown = getattr(self, "rest_move_cooldown", 0.10)
        rest_nudge_every    = getattr(self, 'rest_nudge_every',    0.50)
        rest_nudge_step_s   = getattr(self, 'rest_nudge_step_s',   0.10)
        rest_nudge_cooldown = getattr(self, 'rest_nudge_cooldown', 0.15)
        rest_auto_open_after = getattr(self, 'rest_auto_open_after', 1.2)

        excl_pause = getattr(self, 'rest_excl_pause', 0.60)
        open_hold  = getattr(self, 'rest_open_enter_hold', 0.18)
        open_cd    = getattr(self, 'rest_open_enter_cd',   0.65)
        open_guard = getattr(self, 'rest_open_guard',      1.00)

        d_hold   = getattr(self, 'dialog5_enter_hold', 0.16)
        d_cd     = getattr(self, 'dialog5_enter_cd',   0.65)
        d_times  = getattr(self, 'dialog5_times',      5)
        dialog_grace = getattr(self, 'dialog_grace',   0.40)

        # === 黏著態（對話階段） ===
        if hasattr(self, "_rest_phase"):
            phase = self._rest_phase

            if phase == 'pause_on_excl':
                self._hud_label = 'FIND: exclamation (pause)'
                if (now - self._rest_phase_ts) >= excl_pause and not self.executor.running:
                    self._rest_phase = 'open_once'
                    self._rest_phase_ts = now
                return

            if phase == 'open_once':
                self._hud_label = 'FIND: exclamation (open)'
                if not getattr(self, "_rest_open_sent", False) and not self.executor.running:
                    self.executor.press_enter_once(hold_s=open_hold, cooldown_s=open_cd, repeats=1)
                    self._rest_open_sent = True
                    self._rest_phase_ts = now
                    return

                dialog_seen = ('dialog' in names) or ('talk' in names)
                if dialog_seen or (now - self._rest_phase_ts) >= open_guard:
                    self._rest_phase = 'dialog5'
                    self._rest_phase_ts = now
                    self._dialog_last_seen_ts = now if dialog_seen else 0.0
                    self._dialog_next_enter_ts = now
                return

            if phase == 'dialog5':
                self._hud_label = f'FIND: dialog (slow 5x {getattr(self,"_rest_enter_sent_cnt",0)}/{d_times})'
                if ('dialog' in names) or ('talk' in names):
                    self._dialog_last_seen_ts = now

                sent = getattr(self, "_rest_enter_sent_cnt", 0)
                if sent < d_times and (now >= getattr(self, "_dialog_next_enter_ts", 0.0)) and (not self.executor.running):
                    self.executor.press_enter_once(hold_s=d_hold, cooldown_s=d_cd, repeats=1)
                    self._rest_enter_sent_cnt = sent + 1
                    self._dialog_next_enter_ts = now + d_cd
                    return

                if (sent >= d_times) or ((now - getattr(self, "_dialog_last_seen_ts", now)) > dialog_grace):
                    for attr in ("_rest_phase","_rest_phase_ts","_rest_open_sent",
                                 "_dialog_last_seen_ts","_dialog_next_enter_ts",
                                 "_rest_enter_sent_cnt"):
                        if hasattr(self, attr):
                            try: delattr(self, attr)
                            except Exception:
                                pass
                    self._clear_resume()
                    self._enter_find_ladder()
                    return

            self._rest_phase = 'pause_on_excl'
            self._rest_phase_ts = now
            return

        # === 非黏著態 ===
        if 'enemy' in names:
            self.state = 'APPROACH_ENEMY_REST'
            self._hud_label = 'APPROACH_ENEMY_REST'
            return

        est = (find_best_by_name(coords, 'estelle')
               or find_best_by_name(coords, 'joshua')
               or find_best_by_name(coords, 'hero')
               or find_best_by_name(coords, 'player'))
        if est is not None:
            self._update_hero_proxy(est)
        anchor = center_of(est) if est is not None else self._get_anchor_xy()

        if anchor is None:
            if not self.executor.running and (now - getattr(self, "_blind_cd_ts", 0.0)) >= blind_cd:
                self._blind_cd_ts = now
                self.executor.step_move('right', step_s=rest_blind_step_s, cooldown_s=rest_blind_cooldown)
            self._hud_label = 'APPROACH_REST (blind right)'
            return

        rest = nearest_by_name(coords, 'rest', anchor)
        if rest is None:
            if not self.executor.running and (now - getattr(self, "_blind_cd_ts", 0.0)) >= blind_cd:
                self._blind_cd_ts = now
                self.executor.step_move('right', step_s=rest_blind_step_s, cooldown_s=rest_blind_cooldown)
            self._hud_label = 'APPROACH_REST (searching REST)'
            if hasattr(self, "_rest_close_start_ts"): self._rest_close_start_ts = 0.0
            return

        ex, ey = anchor
        rx, ry = center_of(rest)
        dist = math.hypot(ex - rx, ey - ry)
        self._hud_label = f'APPROACH_REST d={dist:.1f}px'

        enter_tol = self.distance_tol_px * enter_tol_ratio
        exit_tol  = self.distance_tol_px * exit_tol_ratio

        if not hasattr(self, '_rest_near_ts'):
            self._rest_near_ts = 0.0
        if not hasattr(self, '_rest_last_nudge_ts'):
            self._rest_last_nudge_ts = 0.0
        if not hasattr(self, '_rest_nudge_toggle'):
            self._rest_nudge_toggle = 0
        if not hasattr(self, '_rest_close_start_ts'):
            self._rest_close_start_ts = 0.0

        was_near = (self._rest_near_ts > 0.0)
        is_near  = dist <= (exit_tol if was_near else enter_tol)

        if 'exclamation' in names:
            self._rest_phase = 'pause_on_excl'
            self._rest_phase_ts = now
            self._hud_label = 'FIND: exclamation (pause)'
            return

        if is_near:
            if self._rest_close_start_ts == 0.0:
                self._rest_close_start_ts = now
            elif (now - self._rest_close_start_ts) >= rest_auto_open_after:
                self._rest_phase = 'pause_on_excl'
                self._rest_phase_ts = now
                self._hud_label = 'FIND: exclamation (auto pause)'
                return
        else:
            self._rest_close_start_ts = 0.0

        if not is_near:
            if not self.executor.running:
                direction = biased_axis_direction(ex, ey, rx, ry, x_bias=1.0, y_bias=1.0)
                self.executor.step_move(
                    direction,
                    step_s=min(rest_move_step_s, max(0.08, self.approach_step_s * 0.5)),
                    cooldown_s=rest_move_cooldown
                )
            self._rest_near_ts = 0.0
        else:
            if self._rest_near_ts == 0.0:
                self._rest_near_ts = now
            if (now - self._rest_last_nudge_ts) >= rest_nudge_every and not self.executor.running:
                if abs(rx - ex) >= abs(ry - ey):
                    direction = 'left' if rx < ex else 'right'
                else:
                    direction = 'up' if ry < ey else 'down'
                if abs(rx - ex) < 4 and abs(ry - ey) < 4:
                    direction = 'down' if (self._rest_nudge_toggle % 2 == 0) else 'right'
                    self._rest_nudge_toggle += 1
                self.executor.step_move(direction, step_s=rest_nudge_step_s, cooldown_s=rest_nudge_cooldown)
                self._rest_last_nudge_ts = now

    def _enter_find_ladder(self):
        self.state = 'FIND_LADDER'
        self._hud_label = 'FIND_LADDER'
        self._set_resume('FIND_LADDER')

        self._ladder_cycle_idx = 0
        self._ladder_next_ts = 0.0
        self._ladder_step_plan = [('down', 3.0), ('left', 1.0)]
        self._ladder_step_gap = 0.05
        self._ladder_cycle_pause = 0.25

    def _find_ladder(self, coords):
        self._set_resume('FIND_LADDER')
        self._hud_label = 'FIND_LADDER'
        names = {c['class_name'].strip().lower() for c in coords}

        if 'enemy' in names:
            self.state = 'APPROACH_ENEMY_REST'
            return

        est = (find_best_by_name(coords, 'estelle')
               or find_best_by_name(coords, 'joshua')
               or find_best_by_name(coords, 'hero')
               or find_best_by_name(coords, 'player'))
        if est is not None:
            self._update_hero_proxy(est)
        anchor = center_of(est) if est is not None else self._get_anchor_xy()

        ladder = nearest_by_name(coords, 'ladder', anchor) if anchor is not None else \
                 find_best_by_name(coords, 'ladder', pick='max_conf')

        if ladder is not None:
            self._set_resume('APPROACH_LADDER')
            self.state = 'APPROACH_LADDER'
            self._hud_label = 'APPROACH_LADDER'
            self._ladder_cycle_idx = 0
            self._ladder_next_ts = 0.0
            return

        now = time.time()
        if not hasattr(self, '_ladder_step_plan') or not self._ladder_step_plan:
            self._ladder_step_plan = [('left', 3.0), ('down', 1.0)]
            self._ladder_cycle_idx = 0
            self._ladder_next_ts = 0.0
            self._ladder_step_gap = 0.05
            self._ladder_cycle_pause = 0.25

        if (now >= getattr(self, '_ladder_next_ts', 0.0)) and (not self.executor.running):
            direction, dur = self._ladder_step_plan[self._ladder_cycle_idx]
            self.executor.step_move(direction, step_s=dur, cooldown_s=self._ladder_step_gap)
            self._ladder_next_ts = now + dur + self._ladder_step_gap + self._ladder_cycle_pause
            self._ladder_cycle_idx = (self._ladder_cycle_idx + 1) % len(self._ladder_step_plan)

        total = len(self._ladder_step_plan)
        idx = getattr(self, '_ladder_cycle_idx', 0)
        self._hud_label = f'FIND_LADDER (cycle {idx+1}/{total})'

    def _approach_ladder(self, coords):
        self._set_resume('APPROACH_LADDER')
        self._hud_label = 'APPROACH_LADDER'
        names = {c['class_name'].strip().lower() for c in coords}

        if 'enemy' in names:
            self.state = 'APPROACH_ENEMY_REST'
            return

        est = (find_best_by_name(coords, 'estelle')
               or find_best_by_name(coords, 'joshua')
               or find_best_by_name(coords, 'hero')
               or find_best_by_name(coords, 'player'))
        if est is not None:
            self._update_hero_proxy(est)
        anchor = center_of(est) if est is not None else self._get_anchor_xy()

        ladder = nearest_by_name(coords, 'ladder', anchor) if anchor is not None else \
                 find_best_by_name(coords, 'ladder', pick='max_conf')

        if ladder is None:
            self.state = 'FIND_LADDER'
            self._hud_label = 'FIND_LADDER'
            for k in ("_lad_probe_idx","_lad_probe_next_ts","_lad_stuck_ts"):
                if hasattr(self, k): delattr(self, k)
            return

        if 'exclamation' in names:
            now = time.time()
            if not hasattr(self, "_ladder_excl_phase"):
                self._ladder_excl_phase = 'pause'
                self._ladder_excl_ts = now
                self._ladder_pause_before_open = getattr(self, "ladder_pause_before_open", 0.45)
                self._ladder_enter_hold = getattr(self, "ladder_enter_hold", 0.12)

            if self._ladder_excl_phase == 'pause':
                self._hud_label = 'FIND: exclamation'
                if (now - self._ladder_excl_ts) >= self._ladder_pause_before_open and not self.executor.running:
                    self._ladder_excl_phase = 'enter'
                    self._ladder_excl_ts = now
                return

            if self._ladder_excl_phase == 'enter':
                self._hud_label = 'FIND: exclamation → ENTER'
                if not self.executor.running:
                    self.executor.press_enter_once(hold_s=self._ladder_enter_hold, cooldown_s=0.25, repeats=1)
                    for attr in ("_ladder_excl_phase","_ladder_excl_ts","_ladder_pause_before_open","_ladder_enter_hold"):
                        if hasattr(self, attr):
                            try: delattr(self, attr)
                            except Exception: pass
                    for k in ("_lad_probe_idx","_lad_probe_next_ts","_lad_stuck_ts"):
                        if hasattr(self, k): delattr(self, k)
                    self._clear_resume()
                    self.state = 'SEWER_APPROACH'
                    self._hud_label = 'SEWER_APPROACH'
                return

        if anchor is None:
            if not self.executor.running:
                step = getattr(self, "ladder_blind_step_s", 0.50)
                cd   = getattr(self, "ladder_blind_cooldown", 0.10)
                self.executor.step_move('left', step_s=step, cooldown_s=cd)
            self._hud_label = 'APPROACH_LADDER (blind)'
            return

        ex, ey = anchor
        lx, ly = center_of(ladder)
        dist = math.hypot(ex - lx, ey - ly)
        self._hud_label = f'APPROACH_LADDER d={dist:.1f}px'

        if dist > self.distance_tol_px and not self.executor.running:
            direction = biased_axis_direction(ex, ey, lx, ly, x_bias=1.0, y_bias=1.0)
            step = min(getattr(self, "ladder_move_step_s", 0.10), max(0.08, self.approach_step_s * 0.4))
            cd   = getattr(self, "ladder_move_cooldown", 0.12)
            self.executor.step_move(direction, step_s=step, cooldown_s=cd)

        now = time.time()
        probe_plan = [('down', 0.35), ('right', 0.45), ('down', 0.20), ('right', 0.30)]
        probe_gap  = 0.06
        probe_cycle_pause = 0.20
        stuck_after = 0.80

        if not hasattr(self, "_lad_stuck_ts"):
            self._lad_stuck_ts = now
        if 'exclamation' in names:
            self._lad_stuck_ts = now

        if (now - self._lad_stuck_ts) >= stuck_after:
            if not hasattr(self, "_lad_probe_idx"):
                self._lad_probe_idx = 0
                self._lad_probe_next_ts = 0.0

            if (now >= getattr(self, "_lad_probe_next_ts", 0.0)) and (not self.executor.running):
                d, dur = probe_plan[self._lad_probe_idx]
                self._hud_label = f'APPROACH_LADDER probe: {d} {dur:.2f}s'
                self.executor.step_move(d, step_s=dur, cooldown_s=probe_gap)
                self._lad_probe_next_ts = now + dur + probe_gap + probe_cycle_pause
                self._lad_probe_idx = (self._lad_probe_idx + 1) % len(probe_plan)
        else:
            for k in ("_lad_probe_idx","_lad_probe_next_ts"):
                if hasattr(self, k): delattr(self, k)

    def update(self, coords, vis=None):
        names = {c['class_name'].strip().lower() for c in coords}
        self._battle_loop(names)
        if 'walk' in names:
            self._mark_seen('walk')
        if 'position1' in names:
            self._mark_seen('position1')
        if 'battle_end' in names:
            self.state = 'BATTLE_END_SPAM'

        if self.state == 'IDLE':
            self._hud_label = 'IDLE'
            self._maybe_start_sewer(names, coords)
            if 'position1' in names and 'enemy' in names:
                self.state = 'APPROACH_ENEMY_POS1'
                self._hud_label = 'APPROACH_ENEMY_POS1'
                self._pos1_armed = True
                return
        elif self.state == 'SEWER_APPROACH':
            self._sewer_approach(coords, vis=vis)
        elif self.state == 'SEWER_WAIT_EXCL':
            self._sewer_wait_exclamation(names)
        elif self.state == 'SEWER_ENTER_SPAM':
            self._sewer_enter_spam(names)
        elif self.state == 'BATTLE_END_SPAM':
            self._battle_end_spam(names)
        elif self.state == 'MOVE_TO_POS1':
            self._move_to_position1(names, coords)
        elif self.state == 'MOVE_UP':
            self._move_up_after_pos1(names, coords)
        elif self.state == 'MOVE_UP_AFTER_POS1':
            self._move_up_after_pos1(names, coords)
        elif self.state == 'APPROACH_ENEMY':
            self._approach_enemy(names, coords, vis=vis)
        elif self.state == 'APPROACH_ENEMY_POS1':
            self._approach_enemy_pos1(coords)
        elif self.state == 'NAV_TO_POS2':
            self._nav_to_position2(coords)
        elif self.state == 'APPROACH_ENEMY_REST':
            self._approach_enemy_rest(coords)
        elif self.state == 'APPROACH_REST':
            self._approach_rest(coords)
        elif self.state == 'FIND_LADDER':
            self._find_ladder(coords)
        elif self.state == 'APPROACH_LADDER':
            self._approach_ladder(coords)

# ---------- YOLO ----------
class ImageProcessor:
    def __init__(self, cfg_file, weights_file, prefer_cuda=True, names_path='yolov4-tiny/obj.names'):
        self.net = cv.dnn.readNetFromDarknet(cfg_file, weights_file)
        if prefer_cuda:
            try:
                self.net.setPreferableBackend(cv.dnn.DNN_BACKEND_CUDA)
                self.net.setPreferableTarget(cv.dnn.DNN_TARGET_CUDA_FP16)
            except Exception:
                self.net.setPreferableBackend(cv.dnn.DNN_BACKEND_OPENCV)
                self.net.setPreferableTarget(cv.dnn.DNN_TARGET_CPU)
        else:
            try:
                self.net.setPreferableBackend(cv.dnn.DNN_BACKEND_OPENCV)
                self.net.setPreferableTarget(cv.dnn.DNN_TARGET_OPENCL)
            except Exception:
                self.net.setPreferableTarget(cv.dnn.DNN_TARGET_CPU)

        self.ln = self.net.getLayerNames()
        self.ln = [self.ln[i-1] for i in self.net.getUnconnectedOutLayers()]
        with open(names_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        self.classes = {i: line.strip() for i, line in enumerate(lines)}
        self.colors = [(0,0,255),(0,255,0),(255,0,0),(255,255,0),(255,0,255),(0,255,255)]
        self.input_size = (416, 416)

    def infer(self, img_bgr):
        self.origH, self.origW = img_bgr.shape[:2]
        blob = cv.dnn.blobFromImage(img_bgr, 1/255.0, self.input_size, swapRB=True, crop=False)
        self.net.setInput(blob)
        outputs = self.net.forward(self.ln)
        return np.vstack(outputs)

    def post(self, outputs, conf=0.5, nms=0.45):
        boxes, confidences, classIDs = [], [], []
        Sx = self.origW / float(self.input_size[0])
        Sy = self.origH / float(self.input_size[1])
        for output in outputs:
            scores = output[5:]
            classID = int(np.argmax(scores))
            confidence = float(scores[classID])
            if confidence > conf:
                x, y, w, h = output[:4]
                x *= self.input_size[0]; y *= self.input_size[1]
                w *= self.input_size[0]; h *= self.input_size[1]
                x *= Sx; y *= Sy; w *= Sx; h *= Sy
                p0x = int(x - w / 2); p0y = int(y - h / 2)
                boxes.append([p0x, p0y, int(w), int(h)])
                confidences.append(confidence)
                classIDs.append(classID)
        indices = cv.dnn.NMSBoxes(boxes, confidences, conf, nms)
        coords=[]
        if len(indices) > 0:
            for i in indices.flatten():
                x,y,w,h=boxes[i]
                x=max(0,x); y=max(0,y); w=max(1,w); h=max(1,h)
                coords.append({'x':x,'y':y,'w':w,'h':h,
                               'class':classIDs[i],
                               'class_name':self.classes.get(classIDs[i], str(classIDs[i])),
                               'conf':confidences[i]})
        return coords

    def draw(self, img_bgr, coords, show_conf=False):
        for c in coords:
            x,y,w,h=c['x'],c['y'],c['w'],c['h']
            color=self.colors[c['class']%len(self.colors)]
            cv.rectangle(img_bgr,(x,y),(x+w,y+h),color,2)
            label=c['class_name']
            if show_conf: label += f" {c['conf']:.2f}"
            cv.putText(img_bgr,label,(x,max(0,y-6)),
                       cv.FONT_HERSHEY_SIMPLEX,0.6,color,2,lineType=cv.LINE_AA)
        return img_bgr

# ---------- Main ----------
def main():
    window_name = "The Legend of Heroes: Trails in the Sky"
    cfg_file_name = "./yolov4-tiny/yolov4-tiny-custom.cfg"
    weights_file_name = "yolov4-tiny-custom_last.weights"
    names_path = "yolov4-tiny/obj.names"  # 檔內含你的 classes 列表

    wcap = WindowCapture(window_name, prefer_dxcam=True, allow_printwindow=True)
    executor = ActionExecutor(wcap.hwnd)
    state = StateController(executor, distance_tol_px=120, approach_step_s=0.18)

    print("Waiting for first frame ...")
    first = None
    for _ in range(200):
        first = wcap.get_screenshot()
        if first is not None and first.size > 0:
            break
        time.sleep(0.01)
    if first is None:
        wcap.stop()
        raise RuntimeError("Still no frame. Check: window visible, admin rights, dxcam installed, title correct")

    cv.namedWindow('window', cv.WINDOW_AUTOSIZE)
    improc = ImageProcessor(cfg_file_name, weights_file_name, prefer_cuda=True, names_path=names_path)

    frames = 0
    t0 = time.time()
    detect_every_n = 2
    last_coords = []
    show_fps = True

    while True:
        img_rgb = wcap.get_screenshot()
        if img_rgb is None:
            k = cv.waitKey(1) & 0xFF
            if k in (27, ord('q')):
                break
            continue

        img_bgr = cv.cvtColor(img_rgb, cv.COLOR_RGB2BGR)

        if frames % detect_every_n == 0:
            outputs = improc.infer(img_bgr)
            last_coords = improc.post(outputs, conf=0.5, nms=0.45)

            counts = {}
            for c in last_coords:
                kname = c['class_name'].strip().lower()
                counts[kname] = counts.get(kname, 0) + 1
            print("[counts]", counts)

        vis = improc.draw(img_bgr, last_coords, show_conf=False)

        est = find_best_by_name(last_coords, 'estelle')
        cov = nearest_by_name(last_coords, 'cover', center_of(est)) if est is not None else None
        if est is not None and cov is not None:
            ex, ey = map(int, center_of(est))
            cx, cy = map(int, center_of(cov))
            dist = math.hypot(ex - cx, ey - cy)
            cv.line(vis, (ex, ey), (cx, cy), (0, 255, 255), 2)
            midx, midy = (ex + cx)//2, (ey + cy)//2
            cv.putText(vis, f"{dist:.1f}px", (midx, max(0, midy - 8)),
                       cv.FONT_HERSHEY_SIMPLEX, 0.6, (0,255,255), 2, lineType=cv.LINE_AA)

        state.update(last_coords, vis=vis)

        hud = state.get_hud_label()
        mode = "WALK" if any(c['class_name'].strip().lower() == 'walk' for c in last_coords) else ""
        lines = [f"Task: {hud}"]
        if mode:
            lines.append(f"Mode: {mode}")
        vis = draw_hud(vis, lines, tl=(10, 10))

        frames += 1
        if show_fps and frames % 10 == 0:
            dt = time.time() - t0
            fps = frames / max(dt, 1e-6)
            cv.putText(vis, f'{fps:.1f} FPS (det/{detect_every_n})', (10, 26),
                       cv.FONT_HERSHEY_SIMPLEX, 0.8, (0,255,0), 2, lineType=cv.LINE_AA)
            cv.setWindowTitle('window', f'window - {fps:.1f} FPS (det every {detect_every_n})')

        cv.imshow('window', vis)

        k = cv.waitKey(1) & 0xFF
        if k in (27, ord('q')):
            break
        elif k == ord('p'):
            show_fps = not show_fps
        elif k == ord('['):
            detect_every_n = min(10, detect_every_n + 1)
        elif k == ord(']'):
            detect_every_n = max(1, detect_every_n - 1)

    wcap.stop()
    cv.destroyAllWindows()

if __name__ == "__main__":
    main()

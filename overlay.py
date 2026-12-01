# -*- coding: utf-8 -*-
"""置顶透明字幕条（Win32 原生窗口，不依赖 tkinter）。

- 无边框、半透明、鼠标穿透（不挡你点播放器，也不抢焦点）
- 窗口高度按字幕内容自动伸缩，多行也不会被裁
- 两种操作方式，任选其一：
    1) 右下角托盘小图标（译）右键 —— 所有功能都在菜单里，不用记快捷键
    2) 只需记住一个规则：按住 Alt 再按一个字母
       Alt+Q 退出   Alt+H 隐藏/显示   Alt+E 中英文切换
"""

import ctypes
import os
import time
from ctypes import wintypes

import win32api
import win32con
import win32gui
import win32ui

WM_UPDATE = win32con.WM_APP + 1
WM_TRAY = win32con.WM_APP + 2
WM_OPEN_MENU = win32con.WM_APP + 3
TRAY_ID = 1

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32

# 圆角半径：字幕条四个角的圆润程度（像素）
CORNER_RADIUS = 14


def _apply_round_corner(hwnd, w, h, radius=CORNER_RADIUS):
    """给窗口切一个圆角外形，让字幕条不再是生硬的直角色块。"""
    try:
        rgn = _gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius * 2, radius * 2)
        if rgn:
            # 第三个参数 True：设置后系统接管并销毁 rgn，不要手动删
            _user32.SetWindowRgn(hwnd, rgn, True)
    except Exception:  # noqa: BLE001
        pass

DT_CALCRECT = 0x00000400


class _RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


_user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                              ctypes.POINTER(_RECT), wintypes.UINT]
_user32.DrawTextW.restype = ctypes.c_int

HK_QUIT, HK_EN, HK_HIDE, HK_MENU = range(1, 5)

# 菜单命令 id
M_EN, M_HIDE, M_BIGGER, M_SMALLER, M_UP, M_DOWN, M_RESET, M_QUIT = range(101, 109)

M_BACKDROP = 109
KEY = win32api.RGB(0, 0, 0)
PANEL = win32api.RGB(24, 31, 38)
WHITE = win32api.RGB(249, 247, 239)
GRAY = win32api.RGB(199, 209, 215)
DIM = GRAY
STATUS_FG = win32api.RGB(173, 190, 196)
ACCENT = win32api.RGB(111, 222, 192)
LEVEL_TRACK = win32api.RGB(69, 83, 89)
LEVEL_FILL = ACCENT
PAD = 24
FOOTER = 36

# 全局热键：统一用 Alt + 一个字母，好记；忘了就按 Alt+M 看菜单
HOTKEYS = [
    (HK_MENU, 0x4D, 'Alt+M 菜单'),
    (HK_HIDE, 0x48, 'Alt+H 隐藏/显示'),
    (HK_EN, 0x45, 'Alt+E 中英切换'),
    (HK_QUIT, 0x51, 'Alt+Q 退出'),
]

TRAY_TIP = '译声 · 实时中英字幕\nAlt+M 打开菜单，Alt+Q 退出'


def hotkey_hint():
    """一行能塞进字幕条右下角的提示。"""
    return 'Alt+M  菜单'

BASE_FLAGS = win32con.DT_CENTER | win32con.DT_WORDBREAK | win32con.DT_NOPREFIX


class Overlay(object):
    def __init__(self, cfg=None):
        cfg = cfg or {}
        self.backdrop = cfg.get('subtitle_backdrop', True)
        self.show_en = cfg.get('show_en', True)
        self.zh_size = int(cfg.get('zh_size', 30))
        self.en_size = int(cfg.get('en_size', 15))
        self.prev_size = int(cfg.get('prev_size', 15))
        self.status_size = int(cfg.get('status_size', 11))
        # 右下角常驻的操作提示，忘词了看一眼
        self.status_hint = cfg.get('status_hint', hotkey_hint())
        self.min_height = int(cfg.get('height', 150))
        self.bottom_margin = int(cfg.get('bottom_margin', 56))
        self.width_pct = int(cfg.get('text_width', 66))

        self._zh = ''
        self._en = ''
        self._prev = ''
        self._status = '启动中…'
        self.hwnd = None
        self._fonts = {}
        self._h_prev = 0
        self._h_zh = 0
        self._h_en = 0
        self._w = 0
        self._bottom = 0
        # 实时音量：用来判断"到底有没有抓到视频的声音"
        self._level = 0.0
        self._level_ts = 0.0

    # ------------------- 任意线程可调用 -------------------
    def set_level(self, level):
        """传入当前采集到的峰值（0~1），画成右下角的小音量条。"""
        now = time.time()
        if now - self._level_ts < 0.12:   # 限流，避免疯狂重绘
            return
        self._level_ts = now
        self._level = max(0.0, min(1.0, float(level or 0.0)))
        self._post()

    def set_status(self, text):
        if text == self._status:
            return
        self._status = text
        self._post()

    def push(self, zh, en):
        # 新一句开始：不再保留上一句，让字幕条只聚焦「当前句」，
        # 英文和它的中文紧密相邻、一一对应，避免新旧内容混在一起分不清。
        self._prev = ''
        self._zh = zh
        self._en = en
        self._post()

    def set_zh(self, zh):
        """只更新当前中文，不改英文；用于"先出英文、翻译完成后再补中文"。"""
        if zh == self._zh:
            return
        self._zh = zh
        self._post()

    def set_en(self, en):
        """只更新当前英文，不动中文；用于流式识别的中间结果实时上屏。"""
        if en == self._en:
            return
        self._en = en
        self._post()

    def log(self, text):
        print(text, flush=True)

    def _post(self):
        if self.hwnd:
            try:
                win32gui.PostMessage(self.hwnd, WM_UPDATE, 0, 0)
            except Exception:  # noqa: BLE001
                pass

    # ------------------- 字体与测量 -------------------
    def _font(self, size, bold=False):
        key = (size, bold)
        if key not in self._fonts:
            self._fonts[key] = win32ui.CreateFont({
                'name': 'Microsoft YaHei',
                'height': -int(size * 1.36),
                'weight': 700 if bold else 400,
                'charset': 134,
                'quality': 5,
            })
        return self._fonts[key]

    def _measure(self, text, size, bold, width):
        if not text:
            return 0
        hdc = win32gui.GetDC(0)
        try:
            dc = win32ui.CreateDCFromHandle(hdc)
            dc.SelectObject(self._font(size, bold))
            r = _RECT(0, 0, width, 0)
            _user32.DrawTextW(hdc, text, -1, ctypes.byref(r), BASE_FLAGS | DT_CALCRECT)
            del dc
            return r.bottom
        finally:
            win32gui.ReleaseDC(0, hdc)

    def _relayout(self):
        """按内容算高度，窗口贴底向上伸缩。"""
        if not self.hwnd:
            return
        l, _t, r, _b = win32gui.GetWindowRect(self.hwnd)
        w = r - l
        avail_w = max(1, w - 2 * PAD)
        self._h_prev = (self._measure(self._prev, self.prev_size, False, avail_w) + 4
                        if self._prev else 0)
        self._h_zh = self._measure(self._zh, self.zh_size, True, avail_w)
        self._h_en = (self._measure(self._en, self.en_size, False, avail_w) + 4
                      if (self.show_en and self._en) else 0)
        content = self._h_prev + self._h_zh + self._h_en
        total = max(self.min_height, content + FOOTER + 24) if content else FOOTER + 4
        screen_h = win32api.GetSystemMetrics(1)
        total = min(total, int(screen_h * 0.45))
        y = self._bottom - total
        if (_t, _b) == (y, y + total):
            return
        win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, l, y, w, total,
                              win32con.SWP_NOACTIVATE)
        _apply_round_corner(self.hwnd, w, total)
        if os.environ.get('YS_DEBUG_UI') == '1':
            print('[ui] prev=%d zh=%d en=%d total=%d rect=%s'
                  % (self._h_prev, self._h_zh, self._h_en, total,
                     win32gui.GetWindowRect(self.hwnd)), flush=True)

    # ------------------- 绘制 -------------------
    def _draw_level(self, dc, rect):
        """右下角的小音量条：有声音就跳，一直是一条暗线就是没抓到声音。"""
        try:
            l, t, r, b = rect
            dc.FillSolidRect((l, t, r, b), LEVEL_TRACK)
            span = r - l
            # 用对数刻度，小音量也能看出来
            v = self._level
            ratio = 0.0 if v <= 0.0005 else min(1.0, (v ** 0.4) * 1.35)
            n = int(span * ratio)
            if n > 0:
                dc.FillSolidRect((l, t, l + n, b), LEVEL_FILL)
        except Exception:  # noqa: BLE001
            pass

    def _draw(self, dc, hdc, text, rect, size, color, bold=False, flags=None):
        if not text:
            return
        old = dc.SelectObject(self._font(size, bold))
        dc.SetTextColor(color)
        dc.SetBkMode(win32con.TRANSPARENT)
        r = _RECT(*rect)
        try:
            _user32.DrawTextW(hdc, text, -1, ctypes.byref(r),
                              BASE_FLAGS if flags is None else flags)
        except Exception:  # noqa: BLE001
            pass
        dc.SelectObject(old)

    def _on_paint(self):
        hdc, ps = win32gui.BeginPaint(self.hwnd)
        try:
            dc = win32ui.CreateDCFromHandle(hdc)
            _, _, w, h = win32gui.GetClientRect(self.hwnd)
            self._paint_content(dc, hdc, w, h)
            del dc
        finally:
            win32gui.EndPaint(self.hwnd, ps)

    def _paint_content(self, dc, hdc, w, h):
        dc.FillSolidRect((0, 0, w, h), PANEL if self.backdrop else KEY)
        right = w - PAD
        footer_y = max(0, h - FOOTER)
        content = self._h_prev + self._h_zh + self._h_en
        y = max(6, (footer_y - content) // 2)
        for text, height, size, color, bold in (
                (self._prev, self._h_prev, self.prev_size, DIM, False),
                (self._zh, self._h_zh, self.zh_size, WHITE, True),
                (self._en, self._h_en, self.en_size, GRAY, False)):
            if height and y < footer_y:
                self._draw(dc, hdc, text, (PAD, y, right, min(y + height, footer_y)),
                           size, color, bold)
                y += height
        if content and self.backdrop:
            dc.FillSolidRect((PAD, footer_y, right, footer_y + 1), LEVEL_TRACK)
        mid = footer_y + FOOTER // 2
        self._draw_level(dc, (PAD, mid - 2, PAD + 36, mid + 2))
        flags = (win32con.DT_SINGLELINE | win32con.DT_VCENTER
                 | win32con.DT_END_ELLIPSIS | win32con.DT_NOPREFIX)
        hint_width = min(180, w // 3) if self.status_hint and w >= 400 else 0
        status_right = right - hint_width
        self._draw(dc, hdc, self._status, (PAD + 48, footer_y, status_right, h),
                   self.status_size, STATUS_FG, flags=flags)
        if hint_width:
            self._draw(dc, hdc, self.status_hint, (status_right, footer_y, right, h),
                       self.status_size, GRAY, flags=flags | win32con.DT_RIGHT)

    def _apply_backdrop(self):
        if self.backdrop:
            win32gui.SetLayeredWindowAttributes(self.hwnd, 0, 235, win32con.LWA_ALPHA)
        else:
            win32gui.SetLayeredWindowAttributes(self.hwnd, KEY, 0, win32con.LWA_COLORKEY)

    # ------------------- 动作（热键和菜单共用） -------------------
    def _act_quit(self):
        win32gui.DestroyWindow(self.hwnd)

    def _act_toggle_en(self):
        self.show_en = not self.show_en
        self._relayout()
        win32gui.InvalidateRect(self.hwnd, None, True)

    def _act_toggle_hide(self):
        if win32gui.IsWindowVisible(self.hwnd):
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        else:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
            win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
                                  | win32con.SWP_NOACTIVATE)

    def _act_move(self, shift):
        rect = win32gui.GetWindowRect(self.hwnd)
        self._bottom += shift
        win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST,
                              rect[0], rect[1] + shift, 0, 0,
                              win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)

    def _act_resize(self, step):
        self.zh_size = max(16, min(60, self.zh_size + step))
        self.en_size = max(10, min(30, self.en_size + int(step * 0.6) or 0))
        self._relayout()
        win32gui.InvalidateRect(self.hwnd, None, True)

    def _act_reset(self):
        sw = win32api.GetSystemMetrics(0)
        sh = win32api.GetSystemMetrics(1)
        w = int(sw * self.width_pct / 100.0)
        x = (sw - w) // 2
        y = sh - self.min_height - self.bottom_margin
        self._w = w
        self._bottom = y + self.min_height
        self.zh_size = 30
        self.en_size = 15
        self._relayout()
        win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, x, y, w, self.min_height,
                              win32con.SWP_NOACTIVATE)
        win32gui.InvalidateRect(self.hwnd, None, True)

    # ------------------- 热键 -------------------
    def _on_hotkey(self, hid):
        if hid == HK_QUIT:
            self._act_quit()
        elif hid == HK_EN:
            self._act_toggle_en()
        elif hid == HK_HIDE:
            self._act_toggle_hide()
        elif hid == HK_MENU:
            # 菜单里有自己的消息循环，放到消息队列里开，避免嵌套
            win32gui.PostMessage(self.hwnd, WM_OPEN_MENU, 0, 0)

    # ------------------- 托盘图标 -------------------
    def _tray_add(self):
        hicon = None
        path = os.path.join(BASE_DIR, 'assets', 'icon.ico')
        if os.path.exists(path):
            try:
                hicon = win32gui.LoadImage(
                    0, path, win32con.IMAGE_ICON, 16, 16,
                    win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE)
            except Exception:  # noqa: BLE001
                hicon = None
        if not hicon:
            hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        self._hicon = hicon
        try:
            self._tray_set(self._tip_tuple(icon=hicon, tip=TRAY_TIP))
        except Exception as exc:  # noqa: BLE001
            print('[warn] 托盘图标创建失败: %s' % exc, flush=True)

    def _tip_tuple(self, icon=None, tip=TRAY_TIP, info=None):
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        icon = icon if icon is not None else self._hicon
        if info:
            flags |= win32gui.NIF_INFO
            return (self.hwnd, TRAY_ID, flags, WM_TRAY, icon, tip,
                    info, 4000, win32gui.NIIF_INFO)
        return (self.hwnd, TRAY_ID, flags, WM_TRAY, icon, tip)

    def _tray_set(self, nid):
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)

    def _tray_remove(self):
        try:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_DELETE, (self.hwnd, TRAY_ID, 0, 0, None, ''))
        except Exception:  # noqa: BLE001
            pass

    def _tray_update_icon(self):
        try:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_MODIFY, self._tip_tuple(icon=self._hicon))
        except Exception:  # noqa: BLE001
            pass

    def _build_menu(self):
        menu = win32gui.CreatePopupMenu()
        check = win32con.MF_CHECKED if self.show_en else win32con.MF_UNCHECKED
        visible = win32gui.IsWindowVisible(self.hwnd)
        win32gui.AppendMenu(menu, win32con.MF_STRING | check, M_EN,
                            '显示英文原文\tAlt+E')
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if self.backdrop else 0),
                            M_BACKDROP, '深色字幕底板')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_HIDE,
                            ('隐藏字幕条' if visible else '显示字幕条') + '\tAlt+H')
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, '')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_BIGGER, '字体调大')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_SMALLER, '字体调小')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_UP, '字幕上移')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_DOWN, '字幕下移')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_RESET, '恢复默认位置和大小')
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, '')
        win32gui.AppendMenu(menu, win32con.MF_STRING, M_QUIT, '退出\tAlt+Q')
        return menu

    def _show_menu(self, at=None):
        menu = self._build_menu()
        if at is None:
            at = win32gui.GetCursorPos()
        x, y = at[0], at[1]
        try:
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception:  # noqa: BLE001
            pass
        cmd = 0
        try:
            cmd = win32gui.TrackPopupMenu(
                menu,
                win32con.TPM_LEFTALIGN | win32con.TPM_BOTTOMALIGN
                | win32con.TPM_RIGHTBUTTON | win32con.TPM_RETURNCMD
                | win32con.TPM_NONOTIFY,
                x, y, 0, self.hwnd, None)
        finally:
            # 菜单开着的这段时间窗口可能已被关掉，句柄要先验一下
            if win32gui.IsWindow(self.hwnd):
                try:
                    win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)
                except Exception:  # noqa: BLE001
                    pass
            try:
                win32gui.DestroyMenu(menu)
            except Exception:  # noqa: BLE001
                pass
        if cmd:
            self._on_menu(int(cmd))

    def _on_menu(self, cmd):
        if cmd == M_EN:
            self._act_toggle_en()
        elif cmd == M_BACKDROP:
            self.backdrop = not self.backdrop
            self._apply_backdrop()
            win32gui.InvalidateRect(self.hwnd, None, False)
        elif cmd == M_HIDE:
            self._act_toggle_hide()
        elif cmd == M_BIGGER:
            self._act_resize(2)
        elif cmd == M_SMALLER:
            self._act_resize(-2)
        elif cmd == M_UP:
            self._act_move(-40)
        elif cmd == M_DOWN:
            self._act_move(40)
        elif cmd == M_RESET:
            self._act_reset()
        elif cmd == M_QUIT:
            self._act_quit()

    # ------------------- 窗口 -------------------
    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            self._on_paint()
            return 0
        if msg == WM_UPDATE:
            self._relayout()
            win32gui.InvalidateRect(hwnd, None, True)
            return 0
        if msg == win32con.WM_HOTKEY:
            self._on_hotkey(int(wparam))
            return 0
        if msg == WM_OPEN_MENU:
            if win32gui.IsWindowVisible(self.hwnd):
                r = win32gui.GetWindowRect(self.hwnd)
                self._show_menu((r[0] + 40, r[1] - 12))
            else:
                self._show_menu()
            return 0
        if msg == WM_TRAY:
            if lparam in (win32con.WM_LBUTTONUP, win32con.WM_RBUTTONUP):
                self._show_menu()
            return 0
        if msg == win32con.WM_DESTROY:
            self._tray_remove()
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def run(self, on_ready=None):
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass

        hinst = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance = hinst
        wc.lpszClassName = 'YiShengSubtitle'
        wc.lpfnWndProc = self._wndproc
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.hbrBackground = win32gui.GetStockObject(win32con.BLACK_BRUSH)
        cls = win32gui.RegisterClass(wc)

        sw = win32api.GetSystemMetrics(0)
        sh = win32api.GetSystemMetrics(1)
        w = int(sw * self.width_pct / 100.0)
        x = (sw - w) // 2
        y = sh - self.min_height - self.bottom_margin
        self._w = w
        self._bottom = y + self.min_height

        ex = (win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT
              | win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW
              | win32con.WS_EX_NOACTIVATE)
        self.hwnd = win32gui.CreateWindowEx(
            ex, cls, '译声 · 实时字幕', win32con.WS_POPUP,
            x, y, w, self.min_height, 0, 0, hinst, None)
        self._apply_backdrop()
        _apply_round_corner(self.hwnd, w, self.min_height)
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        win32gui.UpdateWindow(self.hwnd)

        self._tray_add()

        ok = []
        for hid, vk, label in HOTKEYS:
            try:
                win32gui.RegisterHotKey(self.hwnd, hid, win32con.MOD_ALT, vk)
                ok.append(label)
            except Exception:  # noqa: BLE001
                pass
        print('[hint] 托盘图标已就绪；热键: %s' % ' | '.join(ok), flush=True)
        if not ok:
            print('[warn] 热键注册失败，用右下角托盘图标操作', flush=True)
        # 托盘气泡：一次性的操作提示
        try:
            win32gui.Shell_NotifyIcon(
                win32gui.NIM_MODIFY,
                self._tip_tuple(info='正在监听系统声音。按 Alt+M 打开设置菜单，Alt+Q 退出。'))
        except Exception:  # noqa: BLE001
            pass

        if on_ready:
            import threading

            threading.Thread(target=on_ready, daemon=True).start()

        win32gui.PumpMessages()

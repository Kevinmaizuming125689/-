"""Nota · 原生无边框桌面应用（支持 macOS Cocoa/WKWebView & Windows EdgeChromium）"""
import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer

if os.name == "nt":
    from ctypes import wintypes

IS_MACOS = sys.platform == "darwin"
IS_FROZEN = getattr(sys, "frozen", False)
ROOT = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class _SafeNoConsoleStream:
    """Crash-proof UTF-8 stream (prevents Windows OSError: [Errno 22] Invalid argument when Nota.exe closes startup pipe after 2.8s!)."""
    encoding = "utf-8"

    def __init__(self, log_path=None):
        self._fp = None
        if log_path:
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                self._fp = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
            except Exception:
                self._fp = None

    def write(self, s):
        txt = str(s)
        if self._fp is not None:
            try:
                self._fp.write(txt)
            except Exception:
                pass
        return len(txt)

    def writelines(self, lines):
        for ln in lines:
            self.write(ln)

    def flush(self):
        if self._fp is not None:
            try:
                self._fp.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    def fileno(self):
        if self._fp is not None:
            try:
                return self._fp.fileno()
            except Exception:
                pass
        raise OSError("no fileno")


def _get_app_support_dir():
    if os.name == "nt":
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Nota")
    if IS_MACOS:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Nota")
    return os.path.join(os.path.expanduser("~"), ".nota")


def _ensure_safe_stdio():
    """Redirect sys.stdout/stderr AND OS fd 1/2 to nota_runtime.log when running headless/bundled.
    On Windows (Nota.exe launcher) or frozen macOS .app, this prevents broken-pipe OSError [Errno 22]."""
    if not os.name == "nt" and not IS_FROZEN and sys.stdout is not None and getattr(sys.stdout, "isatty", lambda: False)():
        return
    if IS_MACOS:
        log_p = os.path.join(os.path.expanduser("~"), "Library", "Logs", "Nota", "nota_runtime.log")
    else:
        log_p = os.path.join(_get_app_support_dir(), "nota_runtime.log")
    safe_stream = _SafeNoConsoleStream(log_p)
    sys.stdout = safe_stream
    sys.stderr = safe_stream
    # Also redirect low-level C file descriptors 1 and 2 so C++/ONNXRuntime/OpenCV/MuPDF never write to a broken pipe!
    if safe_stream._fp is not None:
        try:
            fd = safe_stream._fp.fileno()
            os.dup2(fd, 1)
            os.dup2(fd, 2)
        except Exception:
            pass


_ensure_safe_stdio()

# 1. Must be set BEFORE creating any GUI window so Windows Taskbar creates a dedicated Nota slot
if os.name == "nt":
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Nota.Desktop.Studio.v3")
    except Exception:
        pass

import webview
import web_server


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


# Properly declare 64-bit Win32 signatures so HICON / HWND / LPARAM are NEVER truncated to 32-bit!
if os.name == "nt":
    _user32 = ctypes.windll.user32
    _dwmapi = ctypes.windll.dwmapi
    _user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.LoadImageW.restype = wintypes.HANDLE
    _user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _user32.SendMessageW.restype = ctypes.c_ssize_t
    _user32.SetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetClassLongPtrW.restype = ctypes.c_ssize_t
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _user32.SetWindowLongW.restype = ctypes.c_long
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int


# Keep icon handles alive for the entire process lifetime so Windows never drops them
_ICON_HANDLES = []
_SINGLE_MUTEX = None


_SINGLE_LOCK_FP = None


def _acquire_single_instance_or_focus():
    """Ensure only ONE Nota window ever runs. If another instance is already open,
    restore & bring the existing Nota window to the foreground and return False."""
    global _SINGLE_MUTEX, _SINGLE_LOCK_FP
    if os.name != "nt":
        try:
            import fcntl
            lock_dir = _get_app_support_dir()
            os.makedirs(lock_dir, exist_ok=True)
            lock_path = os.path.join(lock_dir, ".nota.lock")
            fp = open(lock_path, "w", encoding="ascii")
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fp.write(str(os.getpid()))
            fp.flush()
            _SINGLE_LOCK_FP = fp
            return True
        except BlockingIOError:
            if IS_MACOS:
                try:
                    subprocess.run(
                        ["osascript", "-e", 'tell application "Nota" to activate'],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                    )
                except Exception:
                    pass
            return False
        except Exception:
            return True
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.GetLastError.restype = wintypes.DWORD
        h_mutex = k32.CreateMutexW(None, False, "Local\\NotaDesktopStudio_SingleInstance_v1")
        err = k32.GetLastError()
        _SINGLE_MUTEX = h_mutex
        if err == 183:  # ERROR_ALREADY_EXISTS
            hwnd = 0
            hwnd_file = os.path.join(ROOT, ".nota_hwnd")
            if os.path.isfile(hwnd_file):
                try:
                    cand = int(open(hwnd_file, "r", encoding="ascii").read().strip())
                    if cand and _user32.IsWindow(cand):
                        hwnd = cand
                except Exception:
                    hwnd = 0
            if not hwnd:
                hwnd = _user32.FindWindowW(None, "Nota")
            if hwnd:
                try:
                    # Restore if minimized (SW_RESTORE=9), else show (SW_SHOW=5)
                    if _user32.IsIconic(hwnd):
                        _user32.ShowWindow(hwnd, 9)
                    else:
                        _user32.ShowWindow(hwnd, 5)
                    # AttachThreadInput trick so Windows reliably grants foreground focus
                    fg = _user32.GetForegroundWindow()
                    cur_tid = k32.GetCurrentThreadId()
                    fg_tid = _user32.GetWindowThreadProcessId(fg, None) if fg else 0
                    if fg_tid and fg_tid != cur_tid:
                        _user32.AttachThreadInput(fg_tid, cur_tid, True)
                    _user32.BringWindowToTop(hwnd)
                    _user32.SetForegroundWindow(hwnd)
                    if fg_tid and fg_tid != cur_tid:
                        _user32.AttachThreadInput(fg_tid, cur_tid, False)
                except Exception:
                    pass
            return False
    except Exception:
        pass
    return True


def find_free_port(preferred=8765):
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
        except OSError:
            continue
    return 8765


def _find_own_hwnd():
    """Find the top-level HWND belonging to this exact process."""
    if os.name != "nt":
        return 0
    my_pid = os.getpid()
    found = [0]
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == my_pid:
            buf = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value == "Nota":
                found[0] = hwnd
                return False
        return True

    _user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0]


def _get_work_area():
    rc = RECT()
    _user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rc), 0)  # SPI_GETWORKAREA
    return (rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top)


def _center_hwnd_exact(hwnd):
    """Dead-center the window in the monitor's exact DPI-matched working area."""
    if not hwnd or os.name != "nt":
        return
    wa_x, wa_y, wa_w, wa_h = _get_work_area()
    rc = RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rc))
    w = rc.right - rc.left
    h = rc.bottom - rc.top
    # Clamp if window exceeds screen work area
    new_w = min(w, wa_w - 40)
    new_h = min(h, wa_h - 40)
    cx = wa_x + max(0, (wa_w - new_w) // 2)
    cy = wa_y + max(0, (wa_h - new_h) // 2)
    SWP_NOZORDER = 0x0004
    _user32.SetWindowPos(hwnd, 0, cx, cy, new_w, new_h, SWP_NOZORDER)


def _apply_taskbar_icon_and_corners(hwnd, icon_path):
    """Apply Win11 rounded corners + 64-bit safe HICON to BOTH Window & Window Class (zero cross-thread WinForms calls!)."""
    if not hwnd or os.name != "nt":
        return
    try:
        # 1. Windows 11 native rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2)
        pref = ctypes.c_int(2)
        _dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))

        # 2. Enable native DWM minimize/maximize animations on our frameless window
        GWL_STYLE = -16
        WS_MAXIMIZEBOX = 0x00010000
        WS_MINIMIZEBOX = 0x00020000
        WS_SYSMENU = 0x00080000
        st = _user32.GetWindowLongW(hwnd, GWL_STYLE)
        need = WS_MAXIMIZEBOX | WS_MINIMIZEBOX | WS_SYSMENU
        if (st & need) != need:
            _user32.SetWindowLongW(hwnd, GWL_STYLE, st | need)

        # 3. 64-bit safe LoadImageW using exact system big/small icon metrics -> updates Taskbar & Alt+Tab immediately!
        if os.path.isfile(icon_path):
            IMAGE_ICON = 1
            LR_LOADFROMFILE = 0x0010
            WM_SETICON = 0x0080
            GCLP_HICON = -14
            GCLP_HICONSM = -34
            cx_big = max(32, _user32.GetSystemMetrics(11))   # SM_CXICON
            cy_big = max(32, _user32.GetSystemMetrics(12))   # SM_CYICON
            cx_sm = max(16, _user32.GetSystemMetrics(49))    # SM_CXSMICON
            cy_sm = max(16, _user32.GetSystemMetrics(50))    # SM_CYSMICON

            h_big = _user32.LoadImageW(0, icon_path, IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
            h_sm = _user32.LoadImageW(0, icon_path, IMAGE_ICON, cx_sm, cy_sm, LR_LOADFROMFILE)
            if h_big:
                _ICON_HANDLES.append(h_big)
                _user32.SendMessageW(hwnd, WM_SETICON, 1, h_big)
                _user32.SetClassLongPtrW(hwnd, GCLP_HICON, h_big)
            if h_sm:
                _ICON_HANDLES.append(h_sm)
                _user32.SendMessageW(hwnd, WM_SETICON, 0, h_sm)
                _user32.SetClassLongPtrW(hwnd, GCLP_HICONSM, h_sm)
    except Exception:
        pass


class WindowApi:
    def __init__(self):
        self._window = None
        self._hwnd = 0
        self._is_max = False

    def attach(self, window):
        self._window = window

    def _ensure_hwnd(self):
        if not self._hwnd:
            self._hwnd = _find_own_hwnd()
        return self._hwnd

    def minimize(self):
        hwnd = self._ensure_hwnd()
        if hwnd and os.name == "nt":
            _user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE (pure native Windows DWM animation)
        elif self._window:
            self._window.minimize()

    def toggle_maximize(self):
        hwnd = self._ensure_hwnd()
        if not hwnd or os.name != "nt":
            if self._window:
                if self._is_max:
                    self._window.restore()
                    self._is_max = False
                else:
                    self._window.maximize()
                    self._is_max = True
            return self._is_max

        is_zoomed = bool(_user32.IsZoomed(hwnd))
        if not is_zoomed:
            _user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE (pure native Windows DWM animation)
            self._is_max = True
        else:
            _user32.ShowWindow(hwnd, 9)  # SW_RESTORE (pure native Windows DWM animation)
            self._is_max = False
        return self._is_max

    def close(self):
        try:
            if self._window:
                self._window.destroy()
        except Exception:
            os._exit(0)

    def save_file_dialog(self, filename, b64_data, file_desc="文件", ext=""):
        """Open native OS Save File dialog (Windows & macOS) for PDF / MusicXML / MIDI / PNG exports."""
        import base64, re
        if not self._window:
            return {"saved": False, "cancelled": False, "error": "窗口未就绪"}
        ext_norm = str(ext or "").strip().lower()
        if ext_norm and not ext_norm.startswith("."):
            ext_norm = "." + ext_norm
        safe = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(filename or "Nota_Export").strip())[:90] or "Nota_Export"
        if ext_norm and not safe.lower().endswith(ext_norm):
            safe += ext_norm
        downloads = os.path.join(os.path.expanduser("~"), "Downloads")
        if not os.path.isdir(downloads):
            downloads = os.path.expanduser("~")
        try:
            dlg_type = webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG
            ft = (f"{file_desc} (*{ext_norm})",) if ext_norm else ("所有文件 (*.*)",)
            result = self._window.create_file_dialog(
                dlg_type,
                directory=downloads,
                save_filename=safe,
                file_types=ft,
            )
            if not result:
                return {"saved": False, "cancelled": True, "path": ""}
            out_path = result[0] if isinstance(result, (list, tuple)) else str(result)
            if ext_norm and not out_path.lower().endswith(ext_norm):
                out_path += ext_norm
            with open(out_path, "wb") as f:
                f.write(base64.b64decode(b64_data))
            return {"saved": True, "cancelled": False, "path": out_path}
        except Exception as ex:
            return {"saved": False, "cancelled": False, "error": str(ex)}

    def save_pdf_dialog(self, title, b64_pdf):
        return self.save_file_dialog(title, b64_pdf, "PDF 文档", ".pdf")


def _on_window_ready(api, icon_path):
    """Runs inside pywebview's background startup hook — pure Win32 SendMessage (thread-safe, zero freeze!)."""
    if os.name != "nt":
        return
    hwnd = 0
    for _ in range(80):
        hwnd = _find_own_hwnd()
        if hwnd:
            break
        time.sleep(0.05)
    if not hwnd:
        return
    api._hwnd = hwnd
    try:
        with open(os.path.join(ROOT, ".nota_hwnd"), "w", encoding="ascii") as _hf:
            _hf.write(str(int(hwnd)))
    except Exception:
        pass
    _center_hwnd_exact(hwnd)
    _apply_taskbar_icon_and_corners(hwnd, icon_path)
    # Re-apply icon once more after WebView2 finishes mounting so Taskbar never reverts
    time.sleep(0.35)
    _apply_taskbar_icon_and_corners(hwnd, icon_path)


def main():
    if not _acquire_single_instance_or_focus():
        sys.exit(0)
    port = find_free_port(8765)
    srv = ThreadingHTTPServer(("127.0.0.1", port), web_server.NotaHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    api = WindowApi()
    first_run_flag = os.path.join(ROOT, ".first_run")
    is_first_run = os.path.isfile(first_run_flag)
    if is_first_run:
        try:
            os.remove(first_run_flag)
        except Exception:
            pass
    url = (
        f"http://127.0.0.1:{port}/?desktop=1"
        + ("&platform=macos" if IS_MACOS else "")
        + ("&firstRun=1" if is_first_run else "")
        + ("&skipOnboard=1" if os.environ.get("NOTA_SKIP_ONBOARD") == "1" else "")
    )

    # Compute initial centered coordinates so window spawns near center immediately
    init_w, init_h = 1260, 860
    init_x, init_y = None, None
    if os.name == "nt":
        try:
            wa_x, wa_y, wa_w, wa_h = _get_work_area()
            init_w = min(1260, wa_w - 60)
            init_h = min(860, wa_h - 60)
            init_x = wa_x + max(0, (wa_w - init_w) // 2)
            init_y = wa_y + max(0, (wa_h - init_h) // 2)
        except Exception:
            pass
    elif IS_MACOS:
        try:
            from AppKit import NSScreen
            frame = NSScreen.mainScreen().visibleFrame()
            wa_w, wa_h = int(frame.size.width), int(frame.size.height)
            init_w = min(1260, max(960, wa_w - 80))
            init_h = min(860, max(660, wa_h - 80))
        except Exception:
            pass

    window = webview.create_window(
        title="Nota",
        url=url,
        width=init_w,
        height=init_h,
        x=init_x,
        y=init_y,
        min_size=(920, 640),
        frameless=not IS_MACOS,
        easy_drag=False,
        background_color="#eceef3",
        text_select=True,
        js_api=api,
    )
    api.attach(window)

    ico_path = os.path.join(ROOT, "nota.ico")
    gui_backend = "edgechromium" if os.name == "nt" else ("cocoa" if IS_MACOS else None)

    try:
        webview.start(
            func=_on_window_ready,
            args=(api, ico_path),
            gui=gui_backend,
            private_mode=False,
        )
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    main()

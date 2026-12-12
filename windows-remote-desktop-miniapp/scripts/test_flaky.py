"""Диагностика нестабильности: почему иногда ' -> ж, , -> я.

Гипотеза 1: задержка 4 мс слишком мала, события SendInput склеиваются.
Гипотеза 2: раскладка вмешивается в отдельные символы.
Гипотеза 3: проблема в чтении из контрола, а не во вводе.

Проверяем: гоняем одну и ту же строку много раз с разными задержками.
"""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import typing_in as ti

u = ctypes.windll.user32
gdi = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32

u.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.SendMessageW.restype = ctypes.c_ssize_t
u.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u.DefWindowProcW.restype = ctypes.c_ssize_t

PAYLOAD = "!@#$%^&*()_+-=[]{}|;:',.<>/?`~"

WM_DESTROY, WM_CLOSE, WM_SETFONT = 0x0002, 0x0010, 0x0030
WM_GETTEXT, WM_GETTEXTLENGTH, WM_SETTEXT = 0x000D, 0x000E, 0x000C
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_CHILD, WS_VISIBLE, WS_BORDER, WS_VSCROLL = 0x40000000, 0x10000000, 0x00800000, 0x00200000
ES_MULTILINE, ES_AUTOVSCROLL = 0x0004, 0x0040

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t)

S = {"ready": threading.Event()}
_live = []


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


def read_edit(h):
    n = u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXTLENGTH), 0, 0)
    if n <= 0:
        return ""
    CAP = max(n + 2, 1024)
    b = ctypes.create_unicode_buffer(CAP)
    ctypes.memset(ctypes.addressof(b), 0, CAP * ctypes.sizeof(ctypes.c_wchar))
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXT), ctypes.c_size_t(CAP),
                   ctypes.c_ssize_t(ctypes.addressof(b)))
    raw = ctypes.wstring_at(ctypes.addressof(b), CAP)
    e = raw.find("\x00")
    return raw if e < 0 else raw[:e]

def set_edit(h, s):
    """WM_SETTEXT: LPARAM = указатель на wide-строку.

    КРИТИЧНО: нельзя брать адрес у временного c_wchar_p(s) —
    объект уничтожается сразу после .value, и в контрол уезжает мусор
    из освобождённой памяти (симптом: после очистки появлялись 3 битых
    символа, из-за чего len() врал на +3). Нужен ЖИВОЙ буфер.
    """
    _buf = ctypes.create_unicode_buffer(s)          # держим до SendMessage
    u.SendMessageW(wt.HWND(h), wt.UINT(WM_SETTEXT),
                   ctypes.c_size_t(0),
                   ctypes.c_ssize_t(ctypes.addressof(_buf)))


def worker():
    hinst = k32.GetModuleHandleW(None)
    cls = "FlakyTest"

    def wp(h, msg, w, l):
        if msg == WM_CLOSE:
            u.DestroyWindow(wt.HWND(h)); return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0); return 0
        return u.DefWindowProcW(wt.HWND(h), wt.UINT(msg), w, l)

    proc = WNDPROC(wp); _live.append(proc)
    wc = WNDCLASS()
    wc.lpfnWndProc = proc; wc.hInstance = hinst; wc.lpszClassName = cls
    wc.hCursor = u.LoadCursorW(None, 32512)
    wc.hbrBackground = gdi.CreateSolidBrush(0x00202020)
    u.RegisterClassW(ctypes.byref(wc))
    hwnd = u.CreateWindowExW(0, cls, "FLAKY TEST", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                             300, 250, 760, 300, None, None, hinst, None)
    edit = u.CreateWindowExW(0, "Edit", "",
                             WS_CHILD | WS_VISIBLE | WS_BORDER | ES_MULTILINE
                             | ES_AUTOVSCROLL | WS_VSCROLL,
                             12, 12, 730, 230, hwnd, 1001, hinst, None)
    f = gdi.CreateFontW(-20, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, "Consolas")
    _live.append(f)
    u.SendMessageW(wt.HWND(edit), wt.UINT(WM_SETFONT), ctypes.c_size_t(f), ctypes.c_ssize_t(1))
    S["hwnd"], S["edit"] = hwnd, edit
    u.ShowWindow(wt.HWND(hwnd), 5); u.UpdateWindow(wt.HWND(hwnd))
    S["ready"].set()
    msg = wt.MSG()
    while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u.TranslateMessage(ctypes.byref(msg))
        u.DispatchMessageW(ctypes.byref(msg))


def focus(hwnd, edit):
    fg = u.GetForegroundWindow()
    cur = k32.GetCurrentThreadId()
    ftid = u.GetWindowThreadProcessId(wt.HWND(fg), None)
    if ftid and ftid != cur:
        u.AttachThreadInput(wt.DWORD(ftid), wt.DWORD(cur), True)
    u.BringWindowToTop(wt.HWND(hwnd))
    u.SetForegroundWindow(wt.HWND(hwnd))
    u.SetFocus(wt.HWND(edit))
    if ftid and ftid != cur:
        u.AttachThreadInput(wt.DWORD(ftid), wt.DWORD(cur), False)


def main():
    threading.Thread(target=worker, daemon=True).start()
    if not S["ready"].wait(10):
        print("FAIL: окно не создано"); return
    hwnd, edit = S["hwnd"], S["edit"]
    time.sleep(0.7)

    for delay in (0.0, 0.002, 0.006, 0.015):
        fails = 0
        RUNS = 6
        errs = []
        for _ in range(RUNS):
            set_edit(edit, "")
            time.sleep(0.06)
            focus(hwnd, edit)
            time.sleep(0.10)
            ti.type_text(PAYLOAD, delay=delay)
            time.sleep(0.25)
            got = read_edit(edit).replace("\r\n", "\n")
            if got != PAYLOAD:
                fails += 1
                if len(errs) < 2:
                    errs.append(got)
        print(f"delay={delay*1000:>4.0f}ms : {RUNS-fails}/{RUNS} точно", end="")
        if errs:
            print(f"   пример сбоя: {errs[0]!r}")
        else:
            print()

    set_edit(edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(hwnd), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()

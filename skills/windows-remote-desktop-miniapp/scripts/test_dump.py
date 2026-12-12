"""Точная диагностика: что реально лежит в контроле после ввода."""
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
WM_GETTEXT2 = 0x000D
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


def dump_edit(h, label):
    n = u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXTLENGTH), 0, 0)
    CAP = 4096
    b = ctypes.create_unicode_buffer(CAP)
    ctypes.memset(ctypes.addressof(b), 0xFF, CAP * ctypes.sizeof(ctypes.c_wchar))  # мусор
    got = u.SendMessageW(wt.HWND(h), wt.UINT(WM_GETTEXT), ctypes.c_size_t(CAP),
                         ctypes.c_ssize_t(ctypes.addressof(b)))
    raw = ctypes.wstring_at(ctypes.addressof(b), CAP)
    first_nul = raw.find("\x00")
    clean = raw if first_nul < 0 else raw[:first_nul]
    print(f"  [{label}] LEN-msg={n} WM_GETTEXT-return={got} "
          f"nul_at={first_nul} len(clean)={len(clean)}")
    print(f"      clean={clean!r}")
    if first_nul > len(PAYLOAD):
        tail = clean[len(PAYLOAD):]
        print(f"      ХВОСТ ({len(tail)}): {tail!r}  кодпоинты={[hex(ord(c)) for c in tail[:6]]}")
    return clean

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
    cls = "DumpTest"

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
    hwnd = u.CreateWindowExW(0, cls, "DUMP TEST", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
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
        print("FAIL")
        return
    hwnd, edit = S["hwnd"], S["edit"]
    time.sleep(0.7)

    print("A. после set_edit('')")
    set_edit(edit, "")
    time.sleep(0.15)
    dump_edit(edit, "empty")

    print("\nB. после ввода")
    focus(hwnd, edit)
    time.sleep(0.15)
    ti.type_text(PAYLOAD, delay=0.006)
    time.sleep(0.4)
    clean = dump_edit(edit, "typed")

    print(f"\nC. ожидалось: {PAYLOAD!r}")
    print(f"   совпадает: {clean == PAYLOAD}")
    print(f"   длина: ожид {len(PAYLOAD)}, факт {len(clean)}")

    set_edit(edit, "")
    time.sleep(0.2)
    u.PostMessageW(wt.HWND(hwnd), wt.UINT(WM_CLOSE), 0, 0)


if __name__ == "__main__":
    main()

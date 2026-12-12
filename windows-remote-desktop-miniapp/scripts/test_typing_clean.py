"""Тест ввода: создаём блокнот через Win32 напрямую, без файлов.

Notepad в Win11 одноэкземплярный — `notepad.exe file.txt` открывает файл
в УЖЕ работающем процессе. Поэтому запускаем через ShellExecuteW с
проверкой, что окон не было до этого, и работаем только со свежим окном.
"""
import ctypes
import ctypes.wintypes as wt
import subprocess
import os
import sys
import time

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import typing_in as ti

u = ctypes.windll.user32

TEXTS = [
    ("латиница",    "Hello World 123"),
    ("кириллица",   "Привет, мир! Ёж и ёлка"),
    ("спецсимволы", "!@#$%^&*()_+-=[]{}|;:',.<>/?`~"),
    ("дроби/знаки", "½ ¼ ¾ × ÷ ° § ± №"),
    ("смесь",       "Заказ №42: 3×5 = 15, 50% скидка"),
    ("эмодзи",      "тест 🎯✅🔥"),
]


def notepad_windows():
    """Все окна класса Notepad."""
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, l):
        if not u.IsWindowVisible(h):
            return True
        c = ctypes.create_unicode_buffer(100)
        u.GetClassNameW(h, c, 100)
        if c.value == "Notepad":
            t = ctypes.create_unicode_buffer(300)
            u.GetWindowTextW(h, t, 300)
            out.append((h, t.value))
        return True

    u.EnumWindows(cb, 0)
    return out


def find_edit(hwnd):
    edit = u.FindWindowExW(hwnd, None, "Edit", None)
    if edit:
        return edit
    child = u.FindWindowExW(hwnd, None, None, None)
    while child:
        e = u.FindWindowExW(child, None, "Edit", None)
        if e:
            return e
        child = u.FindWindowExW(hwnd, child, None, None)
    return None


def read_text(edit):
    n = u.SendMessageW(edit, 0x000E, 0, 0)
    if n <= 0:
        return ""
    b = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(edit, 0x000D, n + 1, ctypes.byref(b))
    return b.value


def set_text(edit, s):
    u.SendMessageW(edit, 0x000C, 0, s)


def main():
    before = {h for h, _ in notepad_windows()}
    print(f"окон Notepad до запуска: {len(before)}")

    subprocess.Popen(["notepad.exe"])

    hwnd = title = None
    for _ in range(40):
        time.sleep(0.25)
        for h, t in notepad_windows():
            if h not in before:
                hwnd, title = h, t
                break
        if hwnd:
            break

    if not hwnd:
        print("FAIL: новое окно не появилось")
        return

    print(f"новое окно: hwnd={hwnd} title={title!r}")
    edit = find_edit(hwnd)
    print("edit:", edit)
    if not edit:
        print("FAIL: Edit не найден")
        return

    u.SetForegroundWindow(hwnd)
    u.BringWindowToTop(hwnd)
    time.sleep(1.0)

    ok_count = 0
    for name, text in TEXTS:
        set_text(edit, "")
        time.sleep(0.12)
        u.SetForegroundWindow(hwnd)
        time.sleep(0.12)

        ok, n = ti.type_text(text, delay=0.008)
        time.sleep(0.4)
        got = read_text(edit)
        match = (got == text)
        ok_count += match
        print(f"{'OK ' if match else '!! '} {name:13} ввод={n}")
        if not match:
            print(f"      ожидалось: {text!r}")
            print(f"      получено : {got!r}")
            for i, (a, b) in enumerate(zip(text, got)):
                if a != b:
                    print(f"      расхождение #{i}: {a!r} U+{ord(a):04X} -> {b!r} U+{ord(b):04X}")
                    break

    print("\n" + "=" * 54)
    print(f"ИТОГ: {ok_count} из {len(TEXTS)} введены точно")
    print("=" * 54)

    # закрыть своё окно (оно пустое — не должно быть диалога)
    set_text(edit, "")
    time.sleep(0.2)
    u.PostMessageW(hwnd, 0x0010, 0, 0)


if __name__ == "__main__":
    main()

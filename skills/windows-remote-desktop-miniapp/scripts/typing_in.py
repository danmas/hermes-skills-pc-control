"""Ввод текста через SendInput с KEYEVENTF_UNICODE.

Ключевая идея: символ передаётся как UTF-16 код в wScan, минуя раскладку
клавиатуры и любые языковые настройки. Работает для кириллицы, иероглифов,
эмодзи — всего, что есть в Unicode.

Обычный keybd_event/VkKeyScan НЕ работает: он привязан к текущей раскладке,
и для русской буквы нужен либо VK под русскую раскладку, либо переключение
языка. UNICODE-режим эту проблему снимает полностью.
"""
import ctypes
import ctypes.wintypes as wt
import time

u = ctypes.windll.user32

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

VK_RETURN = 0x0D
VK_TAB = 0x09
VK_BACK = 0x08
VK_ESCAPE = 0x1B


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wt.ULONG))]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def _send_key(wVk, wScan, flags):
    inp = INPUT(type=INPUT_KEYBOARD, u=_U(ki=KEYBDINPUT(
        wVk=wVk, wScan=wScan, dwFlags=flags, time=0, dwExtraInfo=None)))
    return u.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1


def type_char(ch):
    """Один Unicode-символ: down + up.

    Суррогатная пара (эмодзи вне BMP) обрабатывается автоматически —
    Python отдаёт её как один символ, но в UTF-16 это два кода.
    Кодируем в utf-16-le и шлём каждое 16-битное слово по порядку.
    """
    raw = ch.encode("utf-16-le")
    ok = True
    for i in range(0, len(raw), 2):
        unit = int.from_bytes(raw[i:i + 2], "little")
        ok &= _send_key(0, unit, KEYEVENTF_UNICODE)
        ok &= _send_key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
    return ok


def press_key(vk, settle=0.02):
    """Служебная клавиша (Enter, Tab, Backspace, Esc)."""
    ok = _send_key(vk, 0, 0)
    time.sleep(settle)
    ok &= _send_key(vk, 0, KEYEVENTF_KEYUP)
    return ok


def press_ctrl(letter, settle=0.02):
    """Ctrl+<буква>: 'c' — копировать, 'v' — вставить, 'a' — выделить всё.

    Отдельная функция, потому что комбинации Ctrl+* используются в нескольких
    местах (копирование, вставка, выделение всего). VK берём из ASCII-кода
    в верхнем регистре — для латинских букв это совпадает.
    """
    VK_CONTROL = 0x11
    ch = (letter or "").upper()
    if len(ch) != 1 or not ("A" <= ch <= "Z"):
        return False
    vk = ord(ch)
    ok = _send_key(VK_CONTROL, 0, 0)
    time.sleep(settle)
    ok &= _send_key(vk, 0, 0)
    time.sleep(settle)
    ok &= _send_key(vk, 0, KEYEVENTF_KEYUP)
    time.sleep(settle)
    ok &= _send_key(VK_CONTROL, 0, KEYEVENTF_KEYUP)
    return ok


def type_text(text, delay=0.0, restore_clipboard=False):
    """Ввести произвольный Unicode-текст.

    delay — пауза между символами (для медленных приложений).
    Возвращает (успех, число введённых символов).
    """
    if not text:
        return True, 0
    n = 0
    for ch in text:
        if ch == "\n":
            press_key(VK_RETURN)
        elif ch == "\t":
            press_key(VK_TAB)
        else:
            if not type_char(ch):
                return False, n
        n += 1
        if delay:
            time.sleep(delay)
    return True, n


def type_text_clipboard(text):
    """Альтернатива для больших объёмов: буфер обмена + Ctrl+V.

    Быстро для простыней текста, но ЗАТИРАЕТ буфер обмена пользователя.
    Поэтому по умолчанию не используется.
    """
    import subprocess
    prev = None
    try:
        prev = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                              capture_output=True, text=True, timeout=5).stdout
    except Exception:
        pass

    # кладём текст через powershell (Set-Clipboard не портит переводы строк)
    p = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
                       input=text, capture_output=True, text=True, timeout=15)
    if p.returncode != 0:
        return False

    time.sleep(0.12)
    VK_CONTROL = 0x11
    VK_V = 0x56
    _send_key(VK_CONTROL, 0, 0)
    _send_key(VK_V, 0, 0)
    _send_key(VK_V, 0, KEYEVENTF_KEYUP)
    _send_key(VK_CONTROL, 0, KEYEVENTF_KEYUP)

    # вернуть прежний буфер
    if restore_clipboard and prev:
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
                           input=prev, capture_output=True, text=True, timeout=15)
        except Exception:
            pass
    return True


if __name__ == "__main__":
    import sys
    text = sys.argv[1] if len(sys.argv) > 1 else "Привет, мир! Test 123 @#$%^&*()"
    print("ввожу через 3 сек:", repr(text))
    time.sleep(3)
    ok, n = type_text(text, delay=0.01)
    print("успех:", ok, "символов:", n)

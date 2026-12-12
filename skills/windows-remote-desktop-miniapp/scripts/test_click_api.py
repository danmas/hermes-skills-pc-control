"""Сквозной тест клика через HTTP API: своё окно, своя кнопка.

Проверяет полную цепочку: API -> core.element_at -> input.click -> реальное нажатие.
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass

import tkinter as tk

# адрес тестового сервера — из config.json рядом со скриптами
_CFG = {}
_cp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "scripts", "config.json")
if not os.path.exists(_cp):
    _cp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
if os.path.exists(_cp):
    try:
        _CFG = json.load(open(_cp, encoding="utf-8")) or {}
    except Exception:
        _CFG = {}
B = "http://127.0.0.1:%s/s/%s" % (_CFG.get("port", 8898),
                                  _CFG.get("route", "CHANGE_ME"))
state = {"hits": 0, "geom": None, "btn": None}
ready = threading.Event()


def build():
    root = tk.Tk()
    root.title("REMOTE CLICK TEST")
    root.geometry("520x320+400+260")
    root.attributes("-topmost", True)

    lbl = tk.Label(root, text="0 нажатий", font=("Segoe UI", 16))
    lbl.place(relx=0.5, rely=0.2, anchor="center")

    btn = tk.Button(root, text="НАЖМИ МЕНЯ", width=20, height=3, font=("Segoe UI", 14))
    btn.place(relx=0.5, rely=0.6, anchor="center")

    def hit(e=None):
        state["hits"] += 1
        lbl.config(text=f"{state['hits']} нажатий")
    btn.config(command=hit)
    btn.bind("<Button-1>", hit)

    def geom():
        root.update_idletasks()
        state["geom"] = (root.winfo_rootx(), root.winfo_rooty(),
                         root.winfo_width(), root.winfo_height())
        state["btn"] = (btn.winfo_rootx() + btn.winfo_width() // 2,
                        btn.winfo_rooty() + btn.winfo_height() // 2)
        state["label"] = lbl
        ready.set()

    root.after(500, geom)
    root.after(25000, root.destroy)
    root.mainloop()


def post(path, t=60):
    req = urllib.request.Request(B + path, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=t) as r:
        return json.loads(r.read())


def get(path, t=60):
    with urllib.request.urlopen(B + path, timeout=t) as r:
        return json.loads(r.read())


if __name__ == "__main__":
    # вытащить окно на передний план
    t = threading.Thread(target=build, daemon=True)
    t.start()
    if not ready.wait(15):
        print("FAIL: окно не появилось")
        sys.exit(1)

    # дать окну отрисоваться и получить фокус (UIA иногда не видит сразу)
    time.sleep(1.5)
    hwnd = ctypes.windll.user32.FindWindowW(None, "REMOTE CLICK TEST")
    if hwnd:
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        ctypes.windll.user32.BringWindowToTop(hwnd)
        time.sleep(0.8)
        print("окно поднято, hwnd:", hwnd)

    x, y, w, h = state["geom"]
    bx, by = state["btn"]
    print(f"окно: {x},{y} {w}x{h}")
    print(f"кнопка (центр): {bx},{by}")

    # 1. что видит UIA в этой точке
    # ВАЖНО: mon=0 => картинка 1:1 с физическими пикселями монитора 1,
    # поэтому координаты из Tkinter подходят напрямую. С mon=all картинка
    # сжата (k=0.44) и координаты надо было бы делить на k.
    j = post(f"/api/probe?vx={bx}&vy={by}&mon=0")
    hit = j.get("hit") or {}
    print(f"\nUIA в точке: {hit.get('type')} '{hit.get('name')}' "
          f"precision={j.get('precision')} click_at={j.get('click_at')}")

    # 2. клик через API по вычисленной сервером точке
    pt = j.get("click_at") or j.get("center")
    if not pt:
        print("FAIL: сервер не вычислил точку клика")
        sys.exit(1)

    before = state["hits"]
    print(f"\nклик через API по {pt} ...")
    res = post(f"/api/click?x={pt[0]}&y={pt[1]}")
    print("ответ:", res)
    time.sleep(0.8)

    after = state["hits"]
    print(f"\nнажатий: {before} -> {after}")

    # 3. аварийный стоп
    print("\n--- проверка аварийного стопа ---")
    post("/api/panic?reason=test")
    try:
        post(f"/api/click?x={pt[0]}&y={pt[1]}")
        print("FAIL: клик прошёл после PANIC!")
    except urllib.error.HTTPError as e:
        print(f"клик после PANIC -> HTTP {e.code} (ожидаемо 403)")
    post("/api/resume")

    ok = after > before
    print("\n" + "="*46)
    print("ВЕРДИКТ:", "КЛИК ЧЕРЕЗ API РАБОТАЕТ" if ok else "КЛИК НЕ СРАБОТАЛ")
    print("="*46)

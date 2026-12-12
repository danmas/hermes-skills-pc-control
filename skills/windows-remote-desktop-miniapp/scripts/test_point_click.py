"""Проверка: клик уходит ровно в тапнутую точку, без привязки к элементу."""
import ctypes
import ctypes.wintypes as wt
import json
import os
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
S = {"clicks": [], "geom": None, "ready": threading.Event()}


def build():
    root = tk.Tk()
    root.title("POINT CLICK TEST")
    root.geometry("560x360+420+280")
    root.attributes("-topmost", True)

    lbl = tk.Label(root, text="тапни в любое место окна", font=("Segoe UI", 13))
    lbl.place(relx=0.5, rely=0.12, anchor="center")
    info = tk.Label(root, text="", font=("Consolas", 11), fg="#2ea6ff")
    info.place(relx=0.5, rely=0.3, anchor="center")

    cv = tk.Canvas(root, bg="#1d2733", highlightthickness=0)
    cv.place(x=20, y=130, width=520, height=210)

    def on_click(e):
        x, y = e.x_root, e.y_root
        S["clicks"].append((x, y))
        info.config(text=f"клик #{len(S['clicks'])}: {x},{y}")
        cv.create_oval(e.x - 7, e.y - 7, e.x + 7, e.y + 7,
                       outline="#2ea6ff", width=2)

    root.bind("<Button-1>", on_click)

    def geom():
        root.update_idletasks()
        S["geom"] = (root.winfo_rootx(), root.winfo_rooty(),
                     root.winfo_width(), root.winfo_height())
        S["ready"].set()

    root.after(400, geom)
    root.after(30000, root.destroy)
    root.mainloop()


def post(path, t=60):
    req = urllib.request.Request(B + path, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=t) as r:
        return json.loads(r.read())


if __name__ == "__main__":
    t = threading.Thread(target=build, daemon=True)
    t.start()
    if not S["ready"].wait(15):
        print("FAIL: окно не появилось"); sys.exit(1)
    time.sleep(1.2)

    hwnd = ctypes.windll.user32.FindWindowW(None, "POINT CLICK TEST")
    if hwnd:
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        ctypes.windll.user32.BringWindowToTop(hwnd)
        time.sleep(0.7)

    x, y, w, h = S["geom"]
    print(f"окно: {x},{y} {w}x{h}\n")

    # 3 произвольные точки ВНУТРИ окна (не по элементам, просто координаты)
    targets = [(x + 80,  y + 200),
               (x + 250, y + 300),
               (x + 430, y + 240)]

    ok_all = True
    for tx, ty in targets:
        before = len(S["clicks"])
        # что сервер думает об этой точке
        j = post(f"/api/probe?vx={tx}&vy={ty}&mon=0")
        print(f"тап ({tx},{ty}) -> сервер: phys={j['phys']} "
              f"элемент={(j.get('hit') or {}).get('type')}")
        # кликаем ровно по точке тапа
        res = post(f"/api/click?x={tx}&y={ty}")
        time.sleep(0.6)
        after = len(S["clicks"])
        got = S["clicks"][-1] if after > before else None
        hit_ok = got is not None and abs(got[0]-tx) <= 1 and abs(got[1]-ty) <= 1
        print(f"   клик API ok={res.get('ok')} | событие получено в {got} "
              f"| {'ТОЧНО' if hit_ok else 'ПРОМАХ'}")
        ok_all = ok_all and hit_ok
        print()

    print("="*50)
    print("ВЕРДИКТ:", "КЛИК УХОДИТ В ТОЧКУ ТАПА" if ok_all else "ЕСТЬ ПРОМАХИ")
    print("="*50)

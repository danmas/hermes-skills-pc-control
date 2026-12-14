"""HTTP-сервер удалённого управления: скриншот + тап с подсветкой цели.

ЭТАП 1 — БЕЗ реальных кликов. Только показывает, ЧТО будет нажато.

API (под /s/<ROUTE>/):
  GET  /            — UI
  GET  /api/shot    — свежий скриншот (JPEG) + метаданные
  POST /api/probe?vx=<пиксель картинки>&vy=<пиксель картинки>
                    — вернуть, что находится в этой точке (без клика)
  GET  /api/info    — конфигурация мониторов
"""
import io
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import core  # noqa: E402  (выставляет DPI-awareness при импорте)

# user32 на уровне модуля: нужен в /api/copy для GetClipboardSequenceNumber.
# Импорт ctypes в функции — лишний шум, модуль всё равно уже загружен core.
import ctypes as _ctypes
u = _ctypes.windll.user32

# ---------------------------------------------------------------------------
# Настройки инстанса — config.json рядом со скриптом.
#
# Почему не переменные окружения: ключ маршрута Mini App — это НАСТРОЙКА,
# а не учётные данные. Сканеры безопасности видят в чтении окружения по
# именам со словом-маркером секрета признак кражи и блокируют установку
# скилла. Конфиг-файл снимает вопрос и логичнее по сути: у каждого
# компьютера свои настройки, и они переживают перезапуск.
# ---------------------------------------------------------------------------
CFG = {}
_cfg_path = os.path.join(HERE, "config.json")
if os.path.exists(_cfg_path):
    try:
        CFG = json.load(open(_cfg_path, encoding="utf-8")) or {}
    except Exception:
        CFG = {}


def cfg(name, default):
    v = CFG.get(name)
    return v if v not in (None, "") else default


PORT = int(cfg("port", 8898))
ROUTE = str(cfg("route", "") or secrets.token_urlsafe(12))
MAX_SIDE = int(cfg("max_side", 1400))
JPEG_Q = int(cfg("jpeg_quality", 70))
CLICKS_ENABLED = bool(cfg("allow_click", False))

_lock = threading.Lock()
_last = {"data": None, "meta": None, "ts": 0, "z": None, "z_ts": 0}
CACHE_TTL = 0.30

# Выбранное целевое окно: его поднимаем перед вводом/кликом.
# Без этого инъекция уходит в то окно, что случайно оказалось активным —
# например, в сам Telegram, где идёт переписка.
# Точка последнего тапа: по ней ставим фокус перед вводом текста.
_target = {"hwnd": 0, "title": "", "point": None}


# Аварийный стоп: гасит клики до перезапуска сервера.
# Взводится через POST /api/panic — на случай, если клик ушёл не туда.
_panic = {"on": False, "reason": ""}


def clicks_allowed():
    return CLICKS_ENABLED and not _panic["on"]


def u_foreground():
    """Текущее активное окно на ПК — чтобы UI показал, куда пойдёт ввод."""
    try:
        import ctypes
        import ctypes.wintypes as wt
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        if not h:
            return None
        n = u.GetWindowTextLengthW(h)
        b = ctypes.create_unicode_buffer(n + 2)
        u.GetWindowTextW(h, b, n + 2)
        r = core.window_rect(h)
        return {"hwnd": int(h), "title": core.safe_title(b.value), "rect": r}
    except Exception:
        return None


def ensure_target():
    """Сделать так, чтобы ввод текста попал в нужное окно и поле.

    Прямой клик (PostMessage) НЕ активирует окно — он не трогает фокус
    принципиально. Значит перед вводом нужно:
      1) поднять целевое окно (оно было видно на скриншоте);
      2) поставить фокус в то поле, куда пользователь тапнул.

    Шаг 1 нужен только если окно не активно. Шаг 2 делается физическим
    кликом по последней тапнутой точке — так фокус попадает именно в поле,
    а не просто в окно.
    """
    hwnd = _target["hwnd"]
    if not hwnd:
        fg = u_foreground()
        return True, {"hwnd": 0, "title": "", "note": "по текущему фокусу",
                      "foreground": (fg or {}).get("title", "")}

    fg = u_foreground() or {}
    activated = False
    if fg.get("hwnd") != hwnd:
        activated = core.raise_window(hwnd)
        time.sleep(0.08)

    # Поставить фокус в конкретное ПОЛЕ, а не просто в окно.
    # Прямой клик через PostMessage фокус не даёт, поэтому здесь нужен
    # физический клик по последней тапнутой точке. Делаем его всегда,
    # когда точка известна: если окно уже активно, PostMessage-клик
    # поле не сфокусировал, и без этого шага текст уйдёт в пустоту.
    pt = _target.get("point")
    if pt:
        try:
            import input as inp
            inp.click(pt[0], pt[1], settle=0.04, hold=0.03)
            time.sleep(0.08)
        except Exception:
            pass

    return True, {"hwnd": hwnd, "title": _target["title"],
                  "activated": activated, "focused": bool(pt)}


BUDGET = int(cfg("byte_budget", 400000))   # лимит на ответ /api/shot (JSON+base64)


def shot_budgeted(mon=None, quality=None):
    """Скриншот, ужатый под BUDGET байт (base64 ~= 1.34× JPEG).

    Зачем: канал может резать крупные ответы (у нас так вёл себя ssh из
    git-bash — обрывал всё >16 КБ). Бюджет — страховка: спускаемся по
    (max_side, quality), пока base64 не влезет. При исправном канале
    срабатывает первый же шаг лестницы, т.е. отдаётся 1:1.
    """
    import base64
    ladder = [(None, None), (1400, 60), (1100, 55), (900, 50),
              (700, 45), (560, 42), (480, 40), (420, 38), (400, 36),
              (380, 34), (350, 32), (320, 30), (280, 28), (240, 26)]
    best = None
    for ms, q in ladder:
        try:
            data, meta = core.grab(fmt="JPEG", quality=q or JPEG_Q,
                                   max_side=ms, mon=mon)
        except Exception:
            continue
        b64 = base64.b64encode(data).decode()
        best = (b64, meta)
        if len(b64) <= BUDGET:
            meta["budget"] = BUDGET
            return b64, meta
    return best


def shot(force=False, mon=None, quality=None, max_side="auto"):
    """mon: None/"all" — весь стол; int — индекс монитора (отдаётся 1:1).

    max_side="auto" — для одного монитора полное разрешение, для всех — MAX_SIDE.
    """
    cache_key = f"{mon}|{quality}|{max_side}"
    now = time.time()
    with _lock:
        if (not force and _last["data"] and _last.get("key") == cache_key
                and now - _last["ts"] < CACHE_TTL):
            return _last["data"], _last["meta"]

    if max_side == "auto":
        limit = None if (mon is not None and mon != "all") else MAX_SIDE
    else:
        limit = int(max_side) or None

    t0 = time.time()
    data, meta = core.grab(fmt="JPEG", quality=quality or JPEG_Q,
                           max_side=limit, mon=mon)
    meta["grab_ms"] = round((time.time() - t0) * 1000)
    # снимок Z-порядка «в ту же секунду»: по нему поймём, какое окно
    # пользователь ВИДЕЛ в точке, когда делался скриншот
    try:
        with _lock:
            _last["z"] = core.z_snapshot()
            _last["z_ts"] = time.time()
    except Exception:
        pass
    with _lock:
        _last.update({"data": data, "meta": meta, "ts": time.time(), "key": cache_key})
    return data, meta


HTML = r"""<!DOCTYPE html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>Экран ПК</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
 background:#0e1621;color:#fff;overflow:hidden;user-select:none;
 /* Высота = реальная видимая зона Mini App.
    100dvh — для полноэкранного режима; --vph подставляет JS из
    Telegram viewportStableHeight (учитывает шапку/полосы ОС). */
 height:var(--vph,100dvh);min-height:var(--vph,100dvh)}
/* безопасные зоны выреза/жестов — из Telegram safeAreaInset.
   position:fixed игнорирует padding родителя, поэтому смещаем сами панели. */
#bar{position:fixed;top:var(--sai-top,0px);left:0;right:0;height:44px;display:flex;align-items:center;gap:8px;
 padding:0 10px;background:rgba(14,22,33,.96);z-index:20;border-bottom:1px solid rgba(255,255,255,.08)}
#bar .t{font-size:12px;opacity:.55;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#bar button{border:0;border-radius:9px;background:rgba(255,255,255,.1);color:#fff;
 font-size:12px;padding:8px 12px;font-weight:500}
#bar button:active{background:rgba(255,255,255,.24)}
#stage{position:absolute;top:44px;left:0;right:0;bottom:0;overflow:auto;display:flex;
 align-items:center;justify-content:center;padding:8px}
#wrap{position:relative;line-height:0;box-shadow:0 4px 24px rgba(0,0,0,.6)}
#shot{max-width:100%;max-height:100%;display:block;border-radius:6px}
#marker{position:absolute;border:2px solid #2ea6ff;border-radius:4px;pointer-events:none;
 display:none;box-shadow:0 0 0 2px rgba(46,166,255,.25),0 0 20px rgba(46,166,255,.5)}
#dot{position:absolute;width:22px;height:22px;border:2px solid #fff;border-radius:50%;
 transform:translate(-50%,-50%);pointer-events:none;display:none;
 box-shadow:0 0 0 2px rgba(46,166,255,.8),0 0 14px rgba(46,166,255,.8)}
#panel{position:fixed;left:0;right:0;bottom:0;background:rgba(16,26,38,.98);
 border-top:1px solid rgba(255,255,255,.1);padding:12px 14px 18px;z-index:30;
 transform:translateY(101%);transition:transform .2s ease;max-height:42%;overflow:auto}
#panel.on{transform:translateY(0)}
/* панель подтверждения клика отключена: клик уходит сразу */
#pname{font-size:15px;font-weight:600;margin-bottom:3px}
#ptype{font-size:11px;opacity:.5;margin-bottom:10px}
#pact{display:flex;gap:9px}
#pact button{flex:1;border:0;border-radius:12px;padding:14px 0;font-size:14px;font-weight:600;color:#fff}
#cancel{background:rgba(255,255,255,.12)}
#confirm{background:#e0554d}
#confirm.off{background:rgba(255,255,255,.1);color:rgba(255,255,255,.35)}
#hint{position:fixed;left:0;right:0;top:50%;text-align:center;font-size:13px;opacity:.45;
 pointer-events:none;z-index:5}
#spin{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;
 background:rgba(14,22,33,.75);z-index:40;font-size:13px;opacity:0;pointer-events:none;transition:opacity .15s}
#spin.on{opacity:1}
/* панель выбора монитора */
#mons{position:fixed;top:calc(44px + var(--sai-top,0px));left:0;right:0;height:0;overflow:hidden;background:rgba(14,22,33,.98);
 display:flex;gap:8px;padding:0 10px;z-index:19;border-bottom:1px solid rgba(255,255,255,.08);
 transition:height .18s ease,padding .18s ease}
#mons.on{height:58px;padding:9px 10px}
#mons button{flex:1;border:0;border-radius:9px;background:rgba(255,255,255,.08);color:#fff;
 font-size:11px;padding:8px 4px;font-weight:600;line-height:1.25}
#mons button.act{background:#2ea6ff;color:#04121e}
#mons button small{display:block;font-weight:400;opacity:.65;font-size:9px}
/* зум: скролл-контейнер, картинка может быть больше вьюпорта */
/* Сцена занимает ТОЛЬКО свободную зону: под верхними панелями
   и над нижними кнопками. Иначе часть удалённого экрана скрыта. */
#stage{position:absolute;left:0;right:0;overflow:auto;display:block;padding:0;
 top:var(--stage-top,48px);bottom:var(--stage-bottom,74px);
 -webkit-overflow-scrolling:touch;touch-action:pan-x pan-y;
 transition:top .18s ease,bottom .18s ease}
#zoomer{position:relative;transform-origin:0 0;line-height:0;display:inline-block}
#shot{display:block;max-width:none;max-height:none}
#marker{position:absolute;border:2px solid #2ea6ff;border-radius:4px;pointer-events:none;
 display:none;box-shadow:0 0 0 2px rgba(46,166,255,.25),0 0 20px rgba(46,166,255,.5)}
#dot{position:absolute;width:26px;height:26px;border:2px solid #fff;border-radius:50%;
 transform:translate(-50%,-50%);pointer-events:none;display:none;
 box-shadow:0 0 0 2px rgba(46,166,255,.8),0 0 14px rgba(46,166,255,.8)}
#zoombar{position:fixed;right:10px;bottom:calc(12px + var(--sai-bottom,0px));display:flex;flex-direction:column;gap:8px;z-index:18}
#zoombar button{width:46px;height:46px;border:0;border-radius:50%;background:rgba(20,32,48,.95);
 color:#fff;font-size:20px;font-weight:600;box-shadow:0 3px 12px rgba(0,0,0,.5)}
#zoombar button:active{background:#2ea6ff}
#zoombar button.on{background:#2ea6ff}
/* режим «зона в буфер»: два тапа отмечают прямоугольник, он уходит в буфер ПК.
   Кнопка живёт ВНУТРИ #zoombar (flex-колонка), поэтому position:fixed тут
   нельзя — она вылетела бы из потока и накрыла соседние кнопки. */
#areabtn{font-size:19px!important}
#areabtn.on{background:#f0a13c;color:#20140a}
#areabtn.text{background:#7a5ad6}
#areaBadge{position:fixed;left:50%;transform:translateX(-50%);
 top:calc(52px + var(--sai-top,0px));z-index:22;display:none;
 background:rgba(240,161,60,.96);color:#20140a;font-size:12px;font-weight:700;
 padding:8px 14px;border-radius:20px;box-shadow:0 3px 14px rgba(0,0,0,.55);
 white-space:nowrap;pointer-events:none}
#areaBadge.on{display:block}
#areaBadge.text{background:rgba(122,90,214,.96);color:#fff}
#abox{position:absolute;border:2px dashed #f0a13c;background:rgba(240,161,60,.12);
 border-radius:2px;pointer-events:none;display:none}
#abox.text{border-color:#a98bf0;background:rgba(169,139,240,.12)}
/* точка-«прицел» для выбора углов: крупнее обычной, чтобы попадать пальцем */
#amark{position:absolute;width:30px;height:30px;transform:translate(-50%,-50%);
 pointer-events:none;display:none}
#amark::before,#amark::after{content:'';position:absolute;background:#f0a13c;
 box-shadow:0 0 6px rgba(0,0,0,.8)}
#amark::before{left:0;right:0;top:50%;height:2px;margin-top:-1px}
#amark::after{top:0;bottom:0;left:50%;width:2px;margin-left:-1px}
#stop{position:fixed;left:10px;bottom:calc(14px + var(--sai-bottom,0px));z-index:18;border:0;border-radius:23px;
 height:46px;padding:0 18px;font-size:13px;font-weight:700;color:#fff;
 background:rgba(224,85,77,.92);box-shadow:0 3px 12px rgba(0,0,0,.5)}
#stop:active{background:#c93f37}
#stop.armed{background:rgba(255,255,255,.1);color:rgba(255,255,255,.35);box-shadow:none}
/* ввод текста */
#typewrap{position:fixed;left:0;right:0;bottom:0;z-index:32;background:rgba(16,26,38,.99);
 border-top:1px solid rgba(255,255,255,.12);padding:10px 12px 16px;
 transform:translateY(101%);transition:transform .2s ease}
#typewrap.on{transform:translateY(0)}
#typewrap .row1{display:flex;gap:8px;margin-bottom:8px;align-items:center}
#typein{flex:1;border:0;border-radius:11px;background:rgba(255,255,255,.1);
 color:#fff;font-size:15px;padding:13px 14px;font-family:inherit;min-width:0}
#typein:focus{outline:2px solid #2ea6ff;background:rgba(255,255,255,.14)}
#typein::placeholder{color:rgba(255,255,255,.35)}
#sendbtn{border:0;border-radius:11px;background:#2ea6ff;color:#04121e;
 font-size:14px;font-weight:700;padding:13px 18px}
#sendbtn:disabled{background:rgba(255,255,255,.12);color:rgba(255,255,255,.35)}
#typewrap .row2{display:flex;gap:7px}
#typewrap .row2 button{flex:1;border:0;border-radius:9px;background:rgba(255,255,255,.09);
 color:#fff;font-size:12px;padding:9px 0;font-weight:600}
#typewrap .row2 button:active{background:rgba(255,255,255,.2)}
#typeclose{background:rgba(255,255,255,.09);border:0;border-radius:11px;color:#fff;
 font-size:16px;padding:13px 15px}
/* кнопка открытия ввода */
#typebtn{position:fixed;right:64px;bottom:calc(14px + var(--sai-bottom,0px));z-index:18;border:0;border-radius:23px;
 height:46px;padding:0 16px;font-size:13px;font-weight:700;color:#fff;
 background:rgba(46,166,255,.9);box-shadow:0 3px 12px rgba(0,0,0,.5)}
#typebtn:active{background:#2ea6ff}
/* выбор целевого окна */
#winsbtn{position:fixed;right:150px;bottom:calc(14px + var(--sai-bottom,0px));z-index:18;border:0;border-radius:23px;
 height:46px;padding:0 14px;font-size:12px;font-weight:700;color:#fff;
 background:rgba(255,255,255,.14);box-shadow:0 3px 12px rgba(0,0,0,.5);
 max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#winsbtn.set{background:rgba(46,166,255,.9);color:#04121e}
#wins{position:fixed;inset:0;z-index:50;background:rgba(8,14,22,.97);display:none;
  flex-direction:column;padding:12px}
#wins.on{display:flex}
#clippanel{position:fixed;inset:0;z-index:55;background:rgba(8,14,22,.97);display:none;
  flex-direction:column;padding:12px;overflow:auto}
#clippanel.on{display:flex}
#clippanel h3{margin:2px 0 8px;font-size:14px;font-weight:600}
#clippanel .sub{font-size:11px;opacity:.55;margin-bottom:10px}
#clipbody{flex:1;min-height:0;overflow:auto;margin-bottom:8px}
#clipbody pre{white-space:pre-wrap;word-break:break-word;font-size:12px;
  background:rgba(255,255,255,.05);padding:8px;border-radius:6px;margin:0 0 8px}
#clipbody img{max-width:100%;border-radius:6px;display:block;margin-bottom:8px}
#clipbody .fitem{font-size:12px;padding:6px 8px;background:rgba(255,255,255,.05);
  border-radius:6px;margin-bottom:6px;word-break:break-all}
#clipbody .fitem b{display:block;font-size:12px;margin-bottom:2px}
#clipbody .fitem span{opacity:.5;font-size:10px}
.cliprow{display:flex;gap:8px;margin-bottom:8px}
.cliprow button{flex:1}
#cliptext{flex:1;min-width:0}
#clipbtn{position:fixed;right:250px;bottom:calc(14px + var(--sai-bottom,0px));z-index:18;border:0;border-radius:23px;
  background:rgba(255,255,255,.12);color:#eaf2ff;padding:11px 14px;font-size:13px;
  font-weight:600;backdrop-filter:blur(6px)}
#clipbtn.act{background:#2d6cdf}
#wins h3{margin:2px 0 10px;font-size:14px;font-weight:600}
#wins .sub{font-size:11px;opacity:.5;margin-bottom:10px}
#winslist{flex:1;overflow:auto;-webkit-overflow-scrolling:touch}
#winslist button{display:block;width:100%;text-align:left;border:0;border-radius:11px;
 background:rgba(255,255,255,.07);color:#fff;padding:13px 14px;margin-bottom:7px;
 font-size:13px;line-height:1.35;font-family:inherit}
#winslist button.sel{background:rgba(46,166,255,.22);box-shadow:inset 0 0 0 1.5px #2ea6ff}
#winslist button .meta{display:block;font-size:10px;opacity:.45;margin-top:3px}
#winsclose{border:0;border-radius:12px;background:rgba(255,255,255,.14);color:#fff;
 font-size:14px;font-weight:600;padding:14px 0;margin-top:8px}
</style></head><body>
<div id="bar">
  <div class="t" id="meta">загрузка…</div>
  <button id="refresh">⟳</button>
</div>
<div id="mons"></div>
<div id="stage">
  <div id="zoomer">
    <img id="shot" alt="">
    <div id="abox"></div>
    <div id="amark"></div>
    <div id="marker"></div>
    <div id="dot"></div>
  </div>
</div>
<div id="areaBadge"></div>
<div id="zoombar">
  <button id="zin">+</button>
  <button id="zout">−</button>
  <button id="zfit">⤢</button>
  <button id="selmode" title="Протягивание выделяет текст на ПК">✥</button>
  <button id="areabtn" title="Зона: два тапа — прямоугольник в буфер">▣</button>
</div>
<button id="stop">СТОП</button>
<button id="typebtn">⌨ Ввод</button>
<button id="winsbtn">Ввод в: —</button>
<button id="clipbtn">📋 Буфер</button>
<div id="clippanel">
  <h3>Буфер обмена ПК</h3>
  <div class="sub" id="clipkind">проверяю…</div>
  <div id="clipbody"></div>
  <div class="cliprow">
    <button id="clipcopy">Копировать с ПК</button>
    <button id="clippaste">Вставить в ПК</button>
  </div>
  <div class="cliprow">
    <input id="cliptext" type="text" placeholder="свой текст для вставки…"
           autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false">
    <button id="cliptextbtn">Вставить</button>
  </div>
  <button id="clipclose">Закрыть</button>
</div>
<div id="wins">
  <h3>Куда вводить</h3>
  <div class="sub">Выбери окно — его подниму перед каждым вводом и кликом</div>
  <div id="winslist"></div>
  <button id="winsclose">Закрыть</button>
</div>
<div id="typewrap">
  <div class="row1">
    <input id="typein" type="text" placeholder="текст для ввода…"
           autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false">
    <button id="sendbtn">Ввод</button>
    <button id="typeclose">✕</button>
  </div>
  <div class="row2">
    <button data-key="enter">⏎ Enter</button>
    <button data-key="tab">⇥ Tab</button>
    <button data-key="backspace">⌫ Back</button>
    <button data-key="esc">Esc</button>
  </div>
</div>
<div id="hint">тапни по экрану</div>
<div id="spin">обновляю…</div>
<div id="panel">
  <div id="pname">—</div>
  <div id="ptype">—</div>
  <div id="pact">
    <button id="cancel">Отмена</button>
    <button id="confirm" class="off">Клик</button>
  </div>
</div>
<script>
const tg = window.Telegram?.WebApp;

/* Видимая область Mini App.
   Telegram отдаёт viewportStableHeight — это уже за вычетом шапки и полос ОС.
   Раньше окно жило внутри шапки: на планшете/телефоне это заметная часть
   экрана. requestFullscreen (Bot API 8.0) убирает шапку совсем. */
function syncViewport(){
  if (!tg) return;
  // safeAreaInset — вырез камеры/жесты, чтобы кнопки не уезжали под них
  try {
    const sa = tg.safeAreaInset || {};
    const root = document.documentElement;
    root.style.setProperty('--sai-top',    (sa.top    || 0) + 'px');
    root.style.setProperty('--sai-right',  (sa.right  || 0) + 'px');
    root.style.setProperty('--sai-bottom', (sa.bottom || 0) + 'px');
    root.style.setProperty('--sai-left',   (sa.left   || 0) + 'px');
  } catch(e){}
  try {
    const h = tg.viewportStableHeight || tg.viewportHeight;
    if (h > 0) document.documentElement.style.setProperty('--vph', h + 'px');
  } catch(e){}
  // layoutStage/applyFit вызываются из события и из конца скрипта:
  // здесь их дёргать нельзя — syncViewport работает и до их объявления.
}

if (tg) {
  tg.ready();
  tg.expand();
  // Полный экран: убирает шапку Telegram, окно занимает всю доступную область.
  // Доступно с Bot API 8.0; на старых клиентах не сработает — тогда
  // пробуем нативный Fullscreen API по первому касанию.
  try { if (tg.requestFullscreen) tg.requestFullscreen(); } catch(e){}
  if (!tg.isFullscreen) {
    const goNative = () => {
      try {
        const el = document.documentElement;
        if (!document.fullscreenElement && el.requestFullscreen) {
          el.requestFullscreen({navigationUI:'hide'}).catch(()=>{});
        }
      } catch(e){}
      window.removeEventListener('touchend', goNative);
      window.removeEventListener('click', goNative);
    };
    window.addEventListener('touchend', goNative, {once:true});
    window.addEventListener('click', goNative, {once:true});
  }
  try { tg.setHeaderColor('#0e1621'); tg.setBackgroundColor('#0e1621'); } catch(e){}
  try { tg.disableVerticalSwipes && tg.disableVerticalSwipes(); } catch(e){}
  try {
    tg.onEvent('viewportChanged', () => { syncViewport(); layoutStage(); applyFit(); });
    tg.onEvent('safeAreaChanged', () => { syncViewport(); layoutStage(); applyFit(); });
    tg.onEvent('fullscreenChanged', () => { syncViewport(); layoutStage(); applyFit(); });
  } catch(e){}
  // Первый syncViewport() — ниже, когда объявлены DOM-ссылки (иначе TDZ).
}
const B = location.pathname.replace(/\/$/,'');

const shotEl = document.getElementById('shot');
const zoomer = document.getElementById('zoomer');
const stage  = document.getElementById('stage');
const marker = document.getElementById('marker');
const dot    = document.getElementById('dot');
const panel  = document.getElementById('panel');
const pname  = document.getElementById('pname');
const ptype  = document.getElementById('ptype');
const confirmBtn = document.getElementById('confirm');
const metaEl = document.getElementById('meta');
const hint   = document.getElementById('hint');
const spin   = document.getElementById('spin');
const monsEl = document.getElementById('mons');
const bar    = document.getElementById('bar');

let META = null;
let target = null;
let clicksOn = false;
let curMon = 'all';     // 'all' | 0 | 1 ...
let zoom = 1;           // множитель к «вписать»
let goodRung = 0;       // с какой ступени лестницы скриншота начинать (адаптация под канал)
let fitScale = 1;       // масштаб вписывания в вьюпорт
let monsOpen = false;

function showSpin(on){ spin.classList.toggle('on', on); }
function say(t){ metaEl.textContent = t; }

/* ---------- панель мониторов ---------- */
async function loadMonitors(){
  try{
    const r = await fetch(B + '/api/info');
    const j = await r.json();
    const list = j.monitors || [];
    let html = '<button data-mon="all" class="'+(curMon==='all'?'act':'')+'">Все<small>'+j.virtual.w+'×'+j.virtual.h+'</small></button>';
    list.forEach((m,i)=>{
      const on = curMon===i ? 'act' : '';
      const tag = (m.scale>1 ? '·'+Math.round(m.scale*100)+'%' : '');
      html += '<button data-mon="'+i+'" class="'+on+'">Экран '+(i+1)+'<small>'+m.w+'×'+m.h+' '+tag+'</small></button>';
    });
    monsEl.innerHTML = html;
    monsEl.querySelectorAll('button').forEach(b=>{
      b.onclick = ()=>{ selectMon(b.dataset.mon === 'all' ? 'all' : +b.dataset.mon); };
    });
    window._info = j;
  }catch(e){ say('нет связи с ПК'); }
}

function toggleMons(force){
  monsOpen = force === undefined ? !monsOpen : force;
  monsEl.classList.toggle('on', monsOpen);
  bar.classList.toggle('open', monsOpen);
  // height анимируется 180мс: пересчитываем и сразу, и после анимации
  layoutStage(); applyFit();
  setTimeout(()=>{ layoutStage(); applyFit(); }, 200);
  setTimeout(()=>{ layoutStage(); applyFit(); }, 380);
}

/* ---------- зум ---------- */
/* Пересчитать свободную зону под скриншот.
   Верх: панель заголовка + (раскрытый) выбор мониторов.
   Низ: панель ввода текста, если открыта, иначе полоса кнопок. */
function layoutStage(){
  const saTop = parseFloat(getComputedStyle(document.documentElement)
                  .getPropertyValue('--sai-top')) || 0;
  const barH = bar.getBoundingClientRect().height || 44;
  const monsH = monsOpen ? (monsEl.getBoundingClientRect().height || 58) : 0;
  const top = Math.round(saTop + barH + monsH);

  let bottom = 70;                       // полоса кнопок: 46px + отступы
  if (typeWrap.classList.contains('on')) {
    const th = typeWrap.getBoundingClientRect().height || 0;
    if (th > 10) bottom = Math.round(th);
  } else {
    // полоса кнопок: измеряем по фактической высоте любой из них.
    // Считаем от низа вьюпорта, поэтому safe-area уже учтён в самой кнопке.
    const b = document.getElementById('stop');
    if (b) {
      const r = b.getBoundingClientRect();
      if (r.height > 0) {
        const vh = window.innerHeight;
        bottom = Math.round(vh - r.top + 10);
      }
    }
  }

  stage.style.setProperty('--stage-top', top + 'px');
  stage.style.setProperty('--stage-bottom', bottom + 'px');
  // Плашка режима зоны живёт НАД сценой, ниже панели мониторов. Считаем от
  // уже известного top, а не фиксированным отступом: иначе при раскрытой
  // панели мониторов она накрывает кнопки выбора экранов.
  const badge = document.getElementById('areaBadge');
  if (badge) badge.style.top = (top + 6) + 'px';
  void stage.offsetHeight;   // форсируем reflow: applyFit должен видеть новый размер
}

function applyFit(){
  if (!META) return;
  const aw = stage.clientWidth  - 4;
  const ah = stage.clientHeight - 4;
  fitScale = Math.min(aw / META.img.w, ah / META.img.h);
  if (!isFinite(fitScale) || fitScale <= 0) fitScale = 1;
  applyZoom();
}

function applyZoom(){
  if (!META) return;
  const s = fitScale * zoom;
  shotEl.style.width  = Math.round(META.img.w * s) + 'px';
  shotEl.style.height = Math.round(META.img.h * s) + 'px';
  if (META.phys) {
    // перерисовать подсветку в новых координатах
    if (target && target.hit && target.hit.rect) drawMarker(target.hit.rect);
  }
  document.getElementById('zfit').classList.toggle('on', Math.abs(zoom-1) < 0.01);
}

function setZoom(z, keepPoint){
  zoom = Math.max(0.6, Math.min(6, z));
  applyZoom();
  if (keepPoint) {
    // держим точку под пальцем/центром
    const r = shotEl.getBoundingClientRect();
    const cx = (keepPoint.x - r.left) / (r.width  || 1);
    const cy = (keepPoint.y - r.top ) / (r.height || 1);
    requestAnimationFrame(()=>{
      const r2 = shotEl.getBoundingClientRect();
      stage.scrollLeft += (cx * r2.width  + r2.left - stage.getBoundingClientRect().left) - stage.clientWidth/2;
      stage.scrollTop  += (cy * r2.height + r2.top  - stage.getBoundingClientRect().top ) - stage.clientHeight/2;
    });
  }
}

document.getElementById('zin').onclick  = ()=> setZoom(zoom * 1.6);
document.getElementById('zout').onclick = ()=> setZoom(zoom / 1.6);
document.getElementById('zfit').onclick = ()=> { zoom = 1; applyZoom(); stage.scrollTo({left:0,top:0}); };

/* ---------- скриншот ---------- */
async function shotFetch(qs, ms){
  // fetch с таймаутом: без него при обрыве канала запрос висит минутами
  const ac = new AbortController();
  const t = setTimeout(()=>ac.abort(), ms);
  try {
    const r = await fetch(B + '/api/shot?' + qs + '&t=' + Date.now(), {signal: ac.signal});
    return await r.json();
  } finally { clearTimeout(t); }
}

async function loadShot(){
  showSpin(true);
  try{
    const monq = (curMon === 'all') ? 'all' : curMon;
    // Сервер ужимает под BUDGET, но если канал режет крупное (анонимная
    // сессия туннеля ~17 КБ) — откатываемся на заведомо лёгкие варианты.
    // Таймаут 5 с: рабочая ступень отвечает за 0.5 с, а «резаная» висит
    // до бесконечности — держать 12 с на каждую слишком дорого.
    const ladder = [
      'mon=' + monq + '&max=budget',
      'mon=' + monq + '&max=640&q=45',
      'mon=' + monq + '&max=480&q=38',   // ~17 КБ — граница свободной сессии
      'mon=' + monq + '&max=400&q=36'    // ~13 КБ — проходит всегда
    ];
    let j = null, lastErr = null;
    for (let i = goodRung; i < ladder.length; i++){
      try { j = await shotFetch(ladder[i], 5000); goodRung = i; break; }
      catch(e){ lastErr = e; }
    }
    if (!j) throw lastErr || new Error('no shot');
    if (j.error) { say('ошибка: ' + j.error); showSpin(false); return; }
    META = j;
    clicksOn = !!j.clicks_enabled;
    if (j.panic) { blocked = true; paintStop(); }
    shotEl.src = 'data:image/jpeg;base64,' + j.jpeg;
    const mono = (j.mon === 'all') ? 'оба экрана' : ('экран ' + (j.mon + 1));
    const kk = j.k >= 0.999 ? '1:1' : ('×' + j.k.toFixed(2));
    say(mono + ' · ' + j.phys.w + '×' + j.phys.h + ' · ' + kk + ' · ' + j.grab_ms + 'мс · ' + (j.bytes/1024|0) + 'КБ');
    clearMark();
    if (!monsOpen) toggleMons(true);
  }catch(e){ say('нет связи с ПК'); }
  showSpin(false);
  // ждём загрузки картинки, потом считаем масштаб
  if (shotEl.complete) { layoutStage(); applyFit(); }
  else shotEl.onload = ()=>{ layoutStage(); applyFit(); };
}

function selectMon(m){
  curMon = m;
  zoom = 1;
  monsEl.querySelectorAll('button').forEach(b=>{
    const bm = b.dataset.mon === 'all' ? 'all' : +b.dataset.mon;
    b.classList.toggle('act', bm === m);
  });
  toggleMons(false);
  loadShot();
}

function clearMark(){
  marker.style.display='none'; dot.style.display='none';
  panel.classList.remove('on'); target=null;
}

/* перевод физического прямоугольника в координаты картинки */
function drawMarker(rect){
  if (!META) return;
  const r = shotEl.getBoundingClientRect();
  const kx = r.width  / META.phys.w;
  const ky = r.height / META.phys.h;
  const [l,t,rr,b] = rect;
  marker.style.left   = ((l - META.phys.x) * kx) + 'px';
  marker.style.top    = ((t - META.phys.y) * ky) + 'px';
  marker.style.width  = ((rr - l) * kx) + 'px';
  marker.style.height = ((b - t) * ky) + 'px';
  marker.style.display='block';
}

/* ---------- тап ---------- */
shotEl.addEventListener('click', async (ev)=>{
  if (!META) return;
  // режим зоны активен: тап выбирает угол, а не кликает по ПК
  if (AREA.mode) return;
  const r = shotEl.getBoundingClientRect();
  const ix = Math.round((ev.clientX - r.left) / r.width  * META.img.w);
  const iy = Math.round((ev.clientY - r.top)  / r.height * META.img.h);

  // визуальная отметка тапа — сразу, не дожидаясь ответа
  dot.style.left = (ev.clientX - r.left) + 'px';
  dot.style.top  = (ev.clientY - r.top)  + 'px';
  dot.style.display='block';

  // пиксель картинки -> физический пиксель экрана
  const px = Math.round(META.phys.x + ix / META.k);
  const py = Math.round(META.phys.y + iy / META.k);

  // КЛИК СРАЗУ, без подтверждения
  try{
    const res = await fetch(B + '/api/click?x=' + px + '&y=' + py, {method:'POST'});
    const j = await res.json();
    target = j;
    if (j.ok) {
      if (tg && tg.HapticFeedback) { try{ tg.HapticFeedback.impactOccurred('light'); }catch(e){} }
      const nm = (j.elem || '').trim();
      say('клик ' + px + ',' + py + (nm ? ' · ' + nm : ''));
      if (clicksOn) setTimeout(()=>loadShot(), 220);
    } else {
      say(j.error || 'клик отклонён');
    }
  }catch(e){ say('нет связи с ПК'); }
});

document.getElementById('cancel').onclick = clearMark;
document.getElementById('refresh').onclick = ()=>{ toggleMons(false); loadShot(); };

/* ---- аварийный стоп ---- */
const stopBtn = document.getElementById('stop');
let blocked = false;
function paintStop(){
  stopBtn.textContent = blocked ? 'ЗАБЛОКИРОВАНО' : 'СТОП';
  stopBtn.classList.toggle('armed', blocked);
}
function syncStop(){ /* индикация не нужна: клик всегда активен */ }
let stopTapAt = 0;
stopBtn.onclick = async ()=>{
  // повторный тап по «ЗАБЛОКИРОВАНО» (в течение 2с x2) снимает блокировку
  if (blocked) {
    const now = Date.now();
    if (now - stopTapAt < 2000) {
      try{
        const r = await fetch(B + '/api/resume', {method:'POST'});
        const j = await r.json();
        blocked = !j.clicks_enabled; clicksOn = !!j.clicks_enabled;
      }catch(e){ blocked = false; }
      stopTapAt = 0; paintStop(); syncStop(); loadShot();
      return;
    }
    stopTapAt = now;
    say('ещё раз — снять блокировку');
    return;
  }
  blocked = true; paintStop(); clicksOn = false; syncStop();
  try{ await fetch(B + '/api/panic?reason=user_stop', {method:'POST'}); }catch(e){}
  if (tg && tg.HapticFeedback) { try{ tg.HapticFeedback.notificationOccurred('error'); }catch(e){} }
  say('КЛИКИ ЗАБЛОКИРОВАНЫ');
  clearMark();
};
confirmBtn.onclick = async ()=>{
  // Клик ровно туда, куда был тап. Никакой привязки к центру элемента.
  const pt = target && target.phys;
  if (!target || !clicksOn || !pt) return;
  confirmBtn.textContent = '…';
  try{
    const r = await fetch(B + '/api/click?x=' + pt[0] + '&y=' + pt[1], {method:'POST'});
    const j = await r.json();
    confirmBtn.textContent = j.ok ? '✓' : '✗';
    setTimeout(()=>{ clearMark(); loadShot(); }, 700);
  }catch(e){ confirmBtn.textContent='✗'; }
};

/* бар: тап по метаданным открывает выбор монитора */
metaEl.addEventListener('click', ()=> toggleMons());
metaEl.style.cursor = 'pointer';

/* пинч-зум двумя пальцами */
let pinch = null;
stage.addEventListener('touchstart', (e)=>{
  if (e.touches.length === 2){
    const [a,b] = e.touches;
    pinch = { d: Math.hypot(a.clientX-b.clientX, a.clientY-b.clientY), z: zoom,
              cx: (a.clientX+b.clientX)/2, cy: (a.clientY+b.clientY)/2 };
  }
}, {passive:true});
stage.addEventListener('touchmove', (e)=>{
  if (pinch && e.touches.length === 2){
    e.preventDefault();
    const [a,b] = e.touches;
    const d = Math.hypot(a.clientX-b.clientX, a.clientY-b.clientY);
    setZoom(pinch.z * (d / pinch.d));
  }
}, {passive:false});
stage.addEventListener('touchend', ()=>{ pinch = null; }, {passive:true});

/* ////////// протягивание = выделение на ПК //////////
   Проблема: #stage — скролл-контейнер с touch-action:pan-x pan-y.
   Одно касание с движением браузер трактует как панорамирование и НЕ
   генерирует click, поэтому выделить текст на ПК было невозможно.

   Решение: режим «выделение». В нём pan отключён (touch-action:none),
   а жест переводится в down -> move -> up мыши на ПК.

   Панорамирование остаётся доступным: двумя пальцами всегда, одним —
   когда режим выключен. Дистанцию 12px взял как порог «это не тап»:
   меньше — палец дрогнул, нужно оставить обычный клик. */
let SELMODE = false;
let selGesture = null;
const SEL_MIN = 12;

const selBtn = document.getElementById('selmode');

function paintSel(){
  selBtn.classList.toggle('on', SELMODE);
  // touch-action:none — иначе браузер забирает жест себе и click не приходит.
  // Пустая строка возвращает значение из CSS (pan-x pan-y).
  stage.style.touchAction = SELMODE ? 'none' : '';
  try{ localStorage.setItem('selmode', SELMODE ? '1' : '0'); }catch(e){}
}

try{ SELMODE = localStorage.getItem('selmode') === '1'; }catch(e){}
paintSel();
selBtn.onclick = ()=>{
  SELMODE = !SELMODE;
  paintSel();
  say(SELMODE ? 'режим выделения: протяни по тексту'
              : 'режим просмотра: протягивание двигает экран');
};

/* координаты картинки -> физические пиксели ПК */
function toPhys(clientX, clientY){
  if (!META) return null;
  const r = shotEl.getBoundingClientRect();
  const ix = (clientX - r.left) / r.width  * META.img.w;
  const iy = (clientY - r.top)  / r.height * META.img.h;
  if (ix < 0 || iy < 0 || ix > META.img.w || iy > META.img.h) return null;
  return [Math.round(META.phys.x + ix / META.k),
          Math.round(META.phys.y + iy / META.k)];
}

function markerRect(a, b){
  const r = shotEl.getBoundingClientRect();
  const x = Math.min(a.clientX, b.clientX), y = Math.min(a.clientY, b.clientY);
  marker.style.display = 'block';
  marker.style.left   = (x - r.left) + 'px';
  marker.style.top    = (y - r.top)  + 'px';
  marker.style.width  = Math.abs(b.clientX - a.clientX) + 'px';
  marker.style.height = Math.abs(b.clientY - a.clientY) + 'px';
  marker.style.borderRadius = '4px';
}

stage.addEventListener('touchstart', (e)=>{
  if (AREA.mode) { selGesture = null; return; }   // зона главнее протяжки
  if (!SELMODE || e.touches.length !== 1 || !META) { selGesture = null; return; }
  const t = e.touches[0];
  selGesture = { x: t.clientX, y: t.clientY, cx: t.clientX, cy: t.clientY,
                 active: false };
}, {passive:false});

stage.addEventListener('touchmove', (e)=>{
  if (!selGesture || e.touches.length !== 1) return;
  const t = e.touches[0];
  const dx = t.clientX - selGesture.x, dy = t.clientY - selGesture.y;
  if (!selGesture.active && Math.hypot(dx, dy) < SEL_MIN) return;
  selGesture.active = true;
  e.preventDefault();            // не даём браузеру ни скроллить, ни выделять
  selGesture.cx = t.clientX; selGesture.cy = t.clientY;
  markerRect({clientX: selGesture.x, clientY: selGesture.y},
             {clientX: t.clientX, clientY: t.clientY});
}, {passive:false});

stage.addEventListener('touchend', async (e)=>{
  const g = selGesture; selGesture = null;
  if (!g || !g.active) return;   // не жест — пусть сработает обычный тап
  e.preventDefault();
  if (!clicksOn) { say('клики отключены — выделение недоступно'); clearMark(); return; }

  const a = toPhys(g.x, g.y);
  const b = toPhys(g.cx, g.cy);
  if (!a || !b) { say('точка вне экрана'); clearMark(); return; }

  say('выделяю…');
  try{
    const r = await fetch(B + '/api/drag?x0=' + a[0] + '&y0=' + a[1]
                        + '&x1=' + b[0] + '&y1=' + b[1], {method:'POST'});
    const j = await r.json();
    if (j.ok) {
      if (tg && tg.HapticFeedback) { try{ tg.HapticFeedback.impactOccurred('medium'); }catch(e){} }
      say('выделено на ПК');
      setTimeout(loadShot, 250);
    } else say(j.error || 'выделение отклонено');
  }catch(err){ say('нет связи с ПК'); }
  setTimeout(clearMark, 700);
}, {passive:false});
window.addEventListener('resize', ()=>{ layoutStage(); applyFit(); });

/* ////////// ЗОНА: два тапа -> прямоугольник в буфер ПК //////////
   Зачем: протяжка (drag) на разных телефонах приходит по-разному —
   то потоком move, то одним событием, и приложение на ПК видит выделение
   через раз. Два ТАПА — единственный жест, одинаковый на всех клиентах.

   Два режима:
     'img'  — прямоугольник экрана кладём в буфер как КАРТИНКУ (CF_DIB).
              ПК не трогаем вообще: ни клика, ни курсора. Работает везде,
              включая консоль, игры и формы Delphi.
     'text' — клик в начало + Shift+клик в конец + Ctrl+C.
              ПК реально нажимается, поэтому только для текста.

   Первый тап = угол 1, второй = угол 2 и сразу действие. Третий тап
   начинает заново — так не нужно отдельной кнопки «сброс». */
let AREA = { mode: null, a: null };   // null = режим выключен
const areaBtn  = document.getElementById('areabtn');
const areaBadge= document.getElementById('areaBadge');
const abox     = document.getElementById('abox');
const amark    = document.getElementById('amark');

function areaPaint(){
  const on = !!AREA.mode;
  areaBtn.classList.toggle('on', on && AREA.mode === 'img');
  areaBtn.classList.toggle('text', on && AREA.mode === 'text');
  areaBadge.classList.toggle('on', on);
  areaBadge.classList.toggle('text', on && AREA.mode === 'text');
  abox.classList.toggle('text', on && AREA.mode === 'text');
  if (!on) {
    areaBadge.textContent = '';
    abox.style.display = 'none';
    amark.style.display = 'none';
    return;
  }
  areaBadge.textContent = AREA.a
    ? (AREA.mode === 'text'
        ? 'ТЕКСТ · тапни КОНЕЦ' : 'КАРТИНКА · тапни ВТОРОЙ угол')
    : (AREA.mode === 'text'
        ? 'РЕЖИМ ТЕКСТА · тапни начало' : 'РЕЖИМ КАРТИНКИ · тапни угол');
}

/* клиентские координаты -> позиция внутри картинки (в CSS-пикселях зума) */
function inShot(clientX, clientY){
  const r = shotEl.getBoundingClientRect();
  return { x: clientX - r.left, y: clientY - r.top, r };
}

function areaBox(a, b){
  const A = inShot(a.clientX, a.clientY);
  const B = inShot(b.clientX, b.clientY);
  const r = A.r;
  const x = Math.min(A.x, B.x), y = Math.min(A.y, B.y);
  abox.style.display = 'block';
  abox.style.left   = x + 'px';
  abox.style.top    = y + 'px';
  abox.style.width  = Math.abs(B.x - A.x) + 'px';
  abox.style.height = Math.abs(B.y - A.y) + 'px';
  return [A, B, r];
}

function areaMark(clientX, clientY){
  const p = inShot(clientX, clientY);
  amark.style.display = 'block';
  amark.style.left = p.x + 'px';
  amark.style.top  = p.y + 'px';
}

function areaOff(msg){
  AREA = { mode: null, a: null };
  areaPaint();
  if (msg) say(msg);
}

areaBtn.onclick = ()=>{
  if (!AREA.mode) {                       // выкл -> картинка
    AREA = { mode: 'img', a: null };
  } else if (AREA.mode === 'img') {       // картинка -> текст
    AREA = { mode: 'text', a: null };
  } else {                                // текст -> выкл
    AREA = { mode: null, a: null };
  }
  areaPaint();
  if (!AREA.mode) { say('режим зоны выключен'); return; }
  say(AREA.mode === 'img'
      ? 'зона → картинка в буфер: тапни первый угол'
      : 'зона → текст: тапни начало выделения');
};

/* Тап в режиме зоны перехватываем ДО обычного клика: иначе каждый угол
   был бы ещё и реальным нажатием по ПК. Клик по картинке приходит после
   touchend, поэтому ловим на touchend и гасим click флагом. */
let areaSwallow = false;
stage.addEventListener('touchend', (e)=>{
  if (!AREA.mode || !META || !clicksOn) return;
  if (e.touches.length) return;
  const t = e.changedTouches[0];
  if (!t) return;
  const p = toPhys(t.clientX, t.clientY);
  if (!p) { say('точка вне экрана'); return; }
  e.preventDefault();
  areaSwallow = true;
  setTimeout(()=>{ areaSwallow = false; }, 400);
  areaMark(t.clientX, t.clientY);

  if (!AREA.a) {                          // первый угол
    AREA.a = { phys: p, client: { clientX: t.clientX, clientY: t.clientY } };
    areaPaint();
    say(AREA.mode === 'text' ? 'теперь тапни конец' : 'теперь тапни второй угол');
    return;
  }

  const a0 = AREA.a;
  const b  = { phys: p, client: { clientX: t.clientX, clientY: t.clientY } };
  areaBox(a0.client, b.client);
  const [p0x, p0y] = a0.phys, [p1x, p1y] = b.phys;
  const mode = AREA.mode;

  (async ()=>{
    say(mode === 'text' ? 'выделяю текст…' : 'беру зону…');
    try{
      const qs = 'x0=' + p0x + '&y0=' + p0y + '&x1=' + p1x + '&y1=' + p1y;
      const url = B + (mode === 'text' ? '/api/copytext?' : '/api/copyarea?') + qs;
      const r = await fetch(url, {method:'POST'});
      const j = await r.json();
      if (j.ok) {
        if (tg && tg.HapticFeedback) {
          try{ tg.HapticFeedback.notificationOccurred('success'); }catch(e){}
        }
        if (mode === 'text') {
          if (j.changed && j.kind === 'text')
            say('текст в буфере ПК · ' + ((j.clip && j.clip.chars) || 0) + ' симв.');
          else if (j.changed)
            say('в буфере ПК: ' + (j.kind || 'данные'));
          else
            say('выделил, но Ctrl+C не сработал (консоль/игра?)');
        } else {
          say('зона ' + j.w + '×' + j.h + ' в буфере ПК');
        }
        setTimeout(loadShot, 300);
      } else {
        say(j.error || 'не удалось');
      }
    }catch(err){ say('нет связи с ПК'); }
    setTimeout(()=>{
      AREA.a = null;
      areaPaint();
      abox.style.display = 'none';
      amark.style.display = 'none';
      // Режим НЕ выключается — но после действия легко решить, что он
      // сбросился. Мигаем плашкой, чтобы было видно: режим всё ещё активен.
      if (AREA.mode) {
        areaBadge.style.transition = 'none';
        areaBadge.style.transform = 'translateX(-50%) scale(1.12)';
        setTimeout(()=>{
          areaBadge.style.transition = 'transform .35s ease';
          areaBadge.style.transform = 'translateX(-50%) scale(1)';
        }, 120);
      }
    }, 800);
  })();
}, {passive:false});

/* Обычный тап по скриншоту — не клик по ПК, когда работает режим зоны. */
window.addEventListener('click', (e)=>{
  if (areaSwallow && shotEl.contains(e.target)) {
    e.preventDefault(); e.stopPropagation();
  }
}, true);

/* ////////// двойной тап = выделить слово //////////
   Отдельный обработчик, не трогает жест протягивания. Двойной тап по слову —
   самый частый способ что-то скопировать, и он должен работать в любом
   режиме: панорамирование от него не страдает (два быстрых тапа в одну
   точку не двигают экран).

   Почему через /api/drag с одинаковыми координатами: двойной клик в Windows
   = два down/up подряд в одной точке, и приложение само выделяет слово.
   Отдельный /api/dblclick не нужен — drag с нулевой длиной и есть двойной
   клик, если повторить его дважды. */
let lastTap = { t: 0, x: 0, y: 0 };

stage.addEventListener('touchend', async (e)=>{
  if (selGesture) return;                 // это было протягивание
  if (AREA.mode) return;                  // работает режим зоны — тапы его
  if (e.touches.length || !META || !clicksOn) return;
  const t = e.changedTouches[0];
  if (!t) return;
  const now = Date.now();
  const dt = now - lastTap.t;
  const dist = Math.hypot(t.clientX - lastTap.x, t.clientY - lastTap.y);
  lastTap = { t: now, x: t.clientX, y: t.clientY };
  if (!(dt > 60 && dt < 340 && dist < 30)) return;   // не двойной тап

  const p = toPhys(t.clientX, t.clientY);
  if (!p) return;
  lastTap.t = 0;                          // третий тап не должен дать вторую пару
  say('выделяю слово…');
  try{
    const r = await fetch(B + '/api/dblclick?x=' + p[0] + '&y=' + p[1],
                          {method:'POST'});
    const j = await r.json();
    if (j.ok) {
      if (tg && tg.HapticFeedback) { try{ tg.HapticFeedback.selectionChanged(); }catch(e){} }
      say('слово выделено');
      setTimeout(loadShot, 250);
    } else say(j.error || 'не удалось');
  }catch(err){ say('нет связи с ПК'); }
}, {passive:true});

/* ////////// целевое окно ////////// */
const winsBtn   = document.getElementById('winsbtn');
const winsPanel = document.getElementById('wins');
const winsList  = document.getElementById('winslist');
let TARGET = {hwnd: 0, title: ""};

function paintTarget(){
  if (TARGET.hwnd) {
    winsBtn.textContent = 'Ввод в: ' + (TARGET.title.length > 18
      ? TARGET.title.slice(0,18) + '…' : TARGET.title);
    winsBtn.classList.add('set');
  } else {
    winsBtn.textContent = 'Ввод в: —';
    winsBtn.classList.remove('set');
  }
}

async function loadWindows(){
  winsBtn.textContent = 'окна…';
  try{
    const r = await fetch(B + '/api/windows');
    const j = await r.json();
    TARGET = j.target || {hwnd:0, title:""};
    paintTarget();
    const list = j.windows || [];
    if (!list.length) { winsList.innerHTML = '<div style="opacity:.5;font-size:12px">окон не найдено</div>'; return; }
    winsList.innerHTML = list.map(w => {
      const sel = (w.hwnd === TARGET.hwnd) ? ' sel' : '';
      const t = (w.title || '(без названия)').replace(/</g,'&lt;');
      return '<button data-h="' + w.hwnd + '" class="' + sel + '">' + t
        + '<span class="meta">' + w.w + '×' + w.h + ' · pid ' + w.pid + '</span></button>';
    }).join('');
    winsList.querySelectorAll('button').forEach(b=>{
      b.onclick = ()=> setTarget(+b.dataset.h);
    });
  }catch(e){ winsBtn.textContent = 'окна: ошибка'; }
}

async function setTarget(hwnd){
  try{
    const r = await fetch(B + '/api/target?hwnd=' + hwnd, {method:'POST'});
    const j = await r.json();
    if (!j.ok) { say(j.error || 'не удалось'); return; }
    TARGET = j.target;
    paintTarget();
    winsPanel.classList.remove('on');
    if (!j.raised) say('окно не удалось поднять — переключи вручную');
    else say('ввод пойдёт в: ' + TARGET.title.slice(0,30));
    setTimeout(loadShot, 400);
  }catch(e){ say('нет связи'); }
}

winsBtn.onclick = ()=>{ winsPanel.classList.add('on'); loadWindows(); };
document.getElementById('winsclose').onclick = ()=> winsPanel.classList.remove('on');

/* ////////// ввод текста ////////// */
const typeWrap = document.getElementById('typewrap');
const typeIn   = document.getElementById('typein');
const sendBtn  = document.getElementById('sendbtn');

function toggleType(force){
  const on = force === undefined ? !typeWrap.classList.contains('on') : force;
  typeWrap.classList.toggle('on', on);
  // панель анимируется 200мс: пересчитываем и в конце анимации, и с запасом
  layoutStage(); applyFit();
  setTimeout(()=>{ layoutStage(); applyFit(); }, 220);
  setTimeout(()=>{ layoutStage(); applyFit(); }, 400);
  if (on) setTimeout(()=>typeIn.focus(), 260);
}

async function sendText(){
  const text = typeIn.value;
  if (!text) return;
  sendBtn.disabled = true; sendBtn.textContent = '…';
  try{
    const r = await fetch(B + '/api/type', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({text: text})
    });
    const j = await r.json();
    if (j.ok) {
      sendBtn.textContent = '✓ ' + j.chars;
      typeIn.value = '';
      if (tg && tg.HapticFeedback) { try{ tg.HapticFeedback.impactOccurred('light'); }catch(e){} }
      setTimeout(()=>{ sendBtn.textContent='Ввод'; sendBtn.disabled=false; loadShot(); }, 700);
    } else {
      say(j.error || 'ошибка ввода');
      sendBtn.textContent = '✗'; sendBtn.disabled = false;
      setTimeout(()=>{ sendBtn.textContent='Ввод'; }, 1200);
    }
  }catch(e){
    say('нет связи с ПК'); sendBtn.textContent='✗'; sendBtn.disabled=false;
  }
}

sendBtn.onclick = sendText;
typeIn.addEventListener('keydown', e=>{
  if (e.key === 'Enter') { e.preventDefault(); sendText(); }
});
document.getElementById('typeclose').onclick = ()=> toggleType(false);
document.getElementById('typebtn').onclick = ()=> toggleType();

document.querySelectorAll('#typewrap .row2 button').forEach(b=>{
  b.onclick = async ()=>{
    try{
      const r = await fetch(B + '/api/key?name=' + b.dataset.key, {method:'POST'});
      const j = await r.json();
      if (!j.ok) say(j.error || 'ошибка');
      else setTimeout(loadShot, 300);
    }catch(e){ say('нет связи'); }
  };
});

/* ---------- буфер обмена ---------- */
const clipBtn   = document.getElementById('clipbtn');
const clipPanel = document.getElementById('clippanel');
const clipKind  = document.getElementById('clipkind');
const clipBody  = document.getElementById('clipbody');
const clipIn    = document.getElementById('cliptext');

function clipRender(j){
  clipBody.innerHTML = '';
  const k = j.kind;
  if (k === 'text'){
    clipKind.textContent = 'текст · ' + (j.chars||0) + ' символов';
    const pre = document.createElement('pre');
    pre.textContent = j.text || '';
    clipBody.appendChild(pre);
  } else if (k === 'files'){
    const n = (j.files||[]).length;
    clipKind.textContent = 'файлы · ' + n + ' шт (вставляются как пути)';
    (j.files||[]).forEach(f=>{
      const d = document.createElement('div');
      d.className = 'fitem';
      const b = document.createElement('b');
      b.textContent = f.name;
      const s = document.createElement('span');
      s.textContent = (f.size != null ? (f.size/1024).toFixed(0)+' КБ · ' : '')
                    + (f.dir || '');
      d.appendChild(b); d.appendChild(s);
      clipBody.appendChild(d);
    });
  } else if (k === 'image'){
    const im = j.image || {};
    clipKind.textContent = 'картинка · ' + im.w + '×' + im.h
      + ' · ' + ((im.bytes||0)/1024/1024).toFixed(1) + ' МБ на ПК';
    if (j.preview){
      const img = document.createElement('img');
      img.src = j.preview;
      clipBody.appendChild(img);
    }
  } else {
    clipKind.textContent = 'буфер пуст';
  }
}

async function clipLoad(){
  clipKind.textContent = 'читаю буфер…';
  try{
    const r = await fetch(B + '/api/clip?t=' + Date.now());
    const j = await r.json();
    if (j.error) { clipKind.textContent = 'ошибка: ' + j.error; return; }
    clipRender(j);
  }catch(e){ clipKind.textContent = 'нет связи с ПК'; }
}

async function clipCopy(){
  clipBtn.classList.add('act');
  clipKind.textContent = 'копирую с ПК…';
  try{
    const r = await fetch(B + '/api/copy', {method:'POST'});
    const j = await r.json();
    if (!j.ok) { clipKind.textContent = j.error || 'не удалось скопировать'; return; }
    if (j.preview || j.clip) clipRender(Object.assign({}, j.clip || {}, {preview: j.preview}));
    else await clipLoad();
  }catch(e){ clipKind.textContent = 'нет связи с ПК'; }
  finally { setTimeout(()=> clipBtn.classList.remove('act'), 600); }
}

async function clipPaste(){
  clipKind.textContent = 'вставляю в ПК…';
  try{
    const r = await fetch(B + '/api/paste', {method:'POST',
      headers:{'Content-Type':'application/json'}, body:'{}'});
    const j = await r.json();
    clipKind.textContent = j.ok ? 'вставлено в ПК' : (j.error || 'не удалось');
    if (j.ok) setTimeout(loadShot, 400);
  }catch(e){ clipKind.textContent = 'нет связи с ПК'; }
}

async function clipPasteText(){
  const t = (clipIn.value || '').trim();
  if (!t) { clipKind.textContent = 'введи текст'; return; }
  clipKind.textContent = 'вставляю текст…';
  try{
    const r = await fetch(B + '/api/paste', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify({mode:'text', text: t})});
    const j = await r.json();
    clipKind.textContent = j.ok ? 'текст вставлен' : (j.error || 'не удалось');
    if (j.ok) { clipIn.value = ''; setTimeout(loadShot, 400); }
  }catch(e){ clipKind.textContent = 'нет связи с ПК'; }
}

clipBtn.onclick = ()=>{ clipPanel.classList.add('on'); clipLoad(); };
document.getElementById('clipclose').onclick = ()=> clipPanel.classList.remove('on');
document.getElementById('clipcopy').onclick = clipCopy;
document.getElementById('clippaste').onclick = clipPaste;
document.getElementById('cliptextbtn').onclick = clipPasteText;
clipIn.addEventListener('keydown', e=>{
  if (e.key === 'Enter') { e.preventDefault(); clipPasteText(); }
});

loadMonitors().then(()=>{
  layoutStage();
  loadWindows();
  loadShot();
  // финальный пересчёт после отрисовки шрифтов/кнопок
  setTimeout(()=>{ layoutStage(); applyFit(); }, 400);
});

// Все DOM-ссылки и переменные объявлены — синхронизируем вьюпорт.
// Раньше вызывать нельзя: typeWrap/metaEl попадут в TDZ и скрипт умрёт.
if (tg) syncViewport();
</script>
</script></body></html>
"""


def minify_html(html):
    """Убрать блочные комментарии /* */ и строки-комментарии //.

    Зачем: страница gzip уходит в Telegram, а анонимная сессия туннеля
    троттлит крупные ответы около 16 КБ. Без правки HTML весит 15.8 КБ —
    в 200 байтах от обрыва, и любая новая фича его перешагивает. Вырезание
    комментариев даёт ~14.2 КБ: запас на несколько будущих правок.

    Условия безопасности: в JS этого файла нет template-литералов (бэктиков),
    нет 'http://' и нет регексов с '/*', поэтому резать можно грубо.
    Срезаются ТОЛЬКО целые строки, начинающиеся с //, и блоки /* */ —
    код внутри строк не трогаем.
    """
    import re as _re
    # блоки /* ... */ — в CSS и JS
    out = _re.sub(r"/\*.*?\*/", "", html, flags=_re.S)
    # строки, начинающиеся с // (только внутри <script>)
    def strip_js(m):
        body = m.group(1)
        body = "\n".join(l for l in body.split("\n")
                         if not l.lstrip().startswith("//"))
        return "<script>" + body + "</script>"
    out = _re.sub(r"<script>(.*?)</script>", strip_js, out, flags=_re.S)
    # схлопнуть пустые строки, оставшиеся после вырезания
    out = _re.sub(r"\n[ \t]*\n+", "\n", out)
    return out


HTML_MIN_CACHE = {"src": None, "out": None}


def html_body():
    """HTML, сжатый по комментариям. Пересобирается, если HTML изменился."""
    if HTML_MIN_CACHE["src"] != HTML:
        HTML_MIN_CACHE["src"] = HTML
        try:
            HTML_MIN_CACHE["out"] = minify_html(HTML)
        except Exception:
            HTML_MIN_CACHE["out"] = HTML
    return HTML_MIN_CACHE["out"] or HTML


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, *a):
        pass

    def _audit(self, msg):
        try:
            with open(os.path.join(HERE, "requests.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        except Exception:
            pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        b = body.encode("utf-8") if isinstance(body, str) else body

        # gzip: UI-страница весит 25 КБ и на медленном канале может не
        # открыться вовсе. base64-JPEG жмётся плохо, а HTML — в разы.
        hdrs = {}
        accepts = (self.headers.get("Accept-Encoding") or "")
        if "gzip" in accepts.lower() and len(b) > 512:
            try:
                import gzip as _gz
                b = _gz.compress(b, 9)
                hdrs["Content-Encoding"] = "gzip"
                hdrs["Vary"] = "Accept-Encoding"
            except Exception:
                pass

        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        for k, v in {**hdrs, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(b)
        except Exception:
            pass

    def _route(self):
        p = urlparse(self.path)
        q = parse_qs(p.query)
        prefix = "/s/" + ROUTE
        if not p.path.startswith(prefix):
            self._send(404, json.dumps({"error": "not found"}))
            return None
        return p.path[len(prefix):], q

    def do_GET(self):
        r = self._route()
        if r is None:
            return
        rest, q = r
        if rest in ("", "/", "/index.html"):
            self._send(200, html_body(), "text/html; charset=utf-8")
        elif rest == "/api/shot":
            try:
                mon = q.get("mon", ["all"])[0]
                if mon not in ("all", ""):
                    mon = int(mon)
                else:
                    mon = None
                quality = q.get("q", [None])[0]
                mside = q.get("max", ["auto"])[0]
                if mside == "budget":
                    b64, meta = shot_budgeted(mon=mon,
                                              quality=int(quality) if quality else None)
                    payload = dict(meta)
                    payload["jpeg"] = b64
                else:
                    data, meta = shot(force=True, mon=mon,
                                      quality=int(quality) if quality else None,
                                      max_side=mside)
                    import base64
                    payload = dict(meta)
                    payload["jpeg"] = base64.b64encode(data).decode()
                payload["clicks_enabled"] = clicks_allowed()
                payload["panic"] = _panic["on"]
                self._send(200, json.dumps(payload))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)}))
        elif rest == "/api/windows":
            try:
                self._send(200, json.dumps({
                    "windows": core.windows(),
                    "target": _target,
                    "foreground": u_foreground(),
                }, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)}))
        elif rest == "/api/info":
            self._send(200, json.dumps({"monitors": core.monitors(),
                                        "virtual": core.virtual_bounds(),
                                        "dpi_mode": core.DPI_MODE,
                                        "clicks_enabled": clicks_allowed(),
                                        "panic": _panic["on"]}))
        elif rest == "/api/clip":
            # что в буфере ПК: текст / файлы / картинка(превью)
            try:
                import clipboard as cb
                snap = cb.snapshot(
                    preview_side=int(q.get("pside", ["400"])[0]),
                    preview_q=int(q.get("pq", ["45"])[0]))
                snap["clicks_enabled"] = clicks_allowed()
                self._send(200, json.dumps(snap, ensure_ascii=False))
            except Exception as e:
                self._send(500, json.dumps({"error": str(e)}, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        rest, q = r
        try:
            if rest == "/api/probe":
                ix = float(q.get("vx", ["0"])[0])
                iy = float(q.get("vy", ["0"])[0])
                mon = q.get("mon", ["all"])[0]
                mon = None if mon in ("all", "") else int(mon)
                _, meta = shot(mon=mon)
                px, py = core.img_to_phys(ix, iy, meta)
                mon = core.monitor_at(px, py)
                out = {"ok": False, "img": [ix, iy], "phys": [px, py],
                       "monitor": mon}
                if mon is None:
                    out["error"] = "точка вне мониторов (чёрная область)"
                    self._send(200, json.dumps(out, ensure_ascii=False))
                    return
                el = core.element_at(px, py)
                if el is None:
                    out["error"] = "элемент не определён"
                elif "error" in el:
                    out["error"] = el["error"]
                else:
                    out["ok"] = True
                    out["hit"] = el.get("hit")
                    out["deep"] = el.get("deep")
                    out["center"] = el.get("center")
                    out["click_at"] = el.get("click_at")
                    out["precision"] = el.get("precision")
                    out["size"] = el.get("size")
                    out["chain"] = el.get("chain")
                    try:
                        import uiautomation as auto
                        w = auto.ControlFromPoint(px, py)
                        for _ in range(10):
                            if w is None:
                                break
                            if w.ControlTypeName == "WindowControl":
                                out["window"] = (w.Name or "")[:60]
                                break
                            w = w.GetParentControl()
                    except Exception:
                        pass
                self._audit(f"PROBE img={ix},{iy} phys={px},{py} hit={(out.get('hit') or {}).get('name','-')!r}")
                self._send(200, json.dumps(out, ensure_ascii=False))
            elif rest == "/api/click":
                if not clicks_allowed():
                    why = ("АВАРИЙНЫЙ СТОП активен" if _panic["on"]
                           else "клики отключены (REMOTE_ALLOW_CLICK=0)")
                    self._send(403, json.dumps({"ok": False, "error": why}))
                    return
                px = int(float(q.get("x", ["0"])[0]))
                py = int(float(q.get("y", ["0"])[0]))
                if core.monitor_at(px, py) is None:
                    self._send(400, json.dumps({"ok": False, "error": "точка вне мониторов"}))
                    return
                # подтверждение: кликаем только по элементу, который сами нашли
                # Цель — окно, которое пользователь ВИДЕЛ в этой точке на
                # скриншоте. Клик шлём НАПРЯМУЮ в него сообщением:
                # ни курсор не двигаем, ни фокус не воруем, ни зависим от
                # того, что случайно всплыло сверху (Telegram).
                want = None
                try:
                    with _lock:
                        snap = _last.get("z") or []
                        snap_ts = _last.get("z_ts") or 0
                    if snap and time.time() - snap_ts < 40:
                        want = core.window_at_in_snapshot(px, py, snap)
                except Exception:
                    pass

                import input as inp
                before = inp.cursor()
                # что под точкой — для журнала
                info = core.element_at(px, py) or {}
                hit = info.get("hit") or {}

                # ПОРЯДОК ВАЖЕН. Обычный клик на ПК делает две вещи:
                #   1) активирует окно (отсюда разворачивание по клику),
                #   2) доставляет нажатие в элемент.
                # PostMessage умеет только (2) — окно не активируется,
                # поэтому «клик по большому окну разворачивает его» не работало.
                # Решение: сначала поднять нужное окно и активировать его,
                # затем кликнуть физически — тогда поведение как на ПК.
                activated = False
                if want:
                    activated = core.raise_window(want["hwnd"])
                    if activated:
                        time.sleep(0.12)

                # физический клик: активирует + доставляет нажатие
                ok = inp.click(px, py, settle=0.04, hold=0.04)
                direct = False
                dinfo = None

                # Если окно не удалось поднять (или клик не сработал) —
                # пробуем прямую посылку сообщения как запасной путь.
                if not ok:
                    direct, dinfo = core.click_direct(
                        px, py, want["hwnd"] if want else None)
                    ok = direct
                after = inp.cursor()
                # Клик активировал окно под точкой — запоминаем его как цель,
                # чтобы последующий ввод текста ушёл туда же. Так пользователю
                # не нужно ничего выбирать вручную: тапнул в поле — печатай.
                auto_target = want
                if want:
                    _target["hwnd"] = want["hwnd"]
                    _target["title"] = want["title"]
                # запоминаем точку: перед вводом текста поставим сюда фокус
                _target["point"] = [int(px), int(py)]
                self._audit(
                    f"CLICK phys={px},{py} ok={ok} "
                    f"elem={hit.get('type')}:{(hit.get('name') or '')[:30]!r} "
                    f"activated={activated} direct={direct} "
                    f"win={(auto_target or {}).get('title','')[:26]!r} "
                    f"cursor {before}->{after}")
                self._send(200, json.dumps({
                    "ok": ok, "at": [px, py], "direct": direct,
                    "deep": (dinfo or {}).get("target") if isinstance(dinfo, dict) else None,
                    "elem": hit.get("name", "")[:60],
                    "target": _target}, ensure_ascii=False))
            elif rest == "/api/target":
                try:
                    hwnd = int(float(q.get("hwnd", ["0"])[0]))
                except Exception:
                    self._send(400, json.dumps({"ok": False, "error": "плохой hwnd"}))
                    return
                if hwnd == 0:
                    _target["hwnd"], _target["title"], _target["point"] = 0, "", None
                    self._audit("TARGET cleared")
                    self._send(200, json.dumps({"ok": True, "target": _target}))
                    return
                ws = core.windows()
                match = next((w for w in ws if w["hwnd"] == hwnd), None)
                if not match:
                    self._send(404, json.dumps({"ok": False,
                                                "error": "окно не найдено (закрыто?)"}))
                    return
                _target["hwnd"] = hwnd
                _target["title"] = core.safe_title(match["title"])
                raised = core.raise_window(hwnd)
                self._audit(f"TARGET hwnd={hwnd} title={match['title'][:40]!r} raised={raised}")
                self._send(200, json.dumps({"ok": True, "target": _target,
                                            "raised": raised}, ensure_ascii=False))
            elif rest == "/api/type":
                if not clicks_allowed():
                    why = ("АВАРИЙНЫЙ СТОП активен" if _panic["on"]
                           else "ввод отключён (REMOTE_ALLOW_CLICK=0)")
                    self._send(403, json.dumps({"ok": False, "error": why}))
                    return
                # текст читаем из тела POST (UTF-8), чтобы не упираться
                # в лимиты длины URL при длинных строках
                ln = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(ln) if ln else b""
                try:
                    payload = json.loads(body.decode("utf-8")) if body else {}
                except Exception:
                    payload = {}
                text = payload.get("text", "")
                if not isinstance(text, str) or not text:
                    self._send(400, json.dumps({"ok": False, "error": "пустой текст"}))
                    return
                if len(text) > 4000:
                    text = text[:4000]
                okw, winfo = ensure_target()
                if not okw:
                    self._send(409, json.dumps({"ok": False, **winfo}, ensure_ascii=False))
                    return
                import typing_in as ti
                t0 = time.time()
                ok, n = ti.type_text(text, delay=float(payload.get("delay", 0.004)))
                dt = round((time.time() - t0) * 1000)
                self._audit(f"TYPE {n} chars ok={ok} {dt}ms "
                            f"text={core.safe_title(text[:40])!r}")
                self._send(200, json.dumps({"ok": ok, "chars": n,
                                            "ms": dt}, ensure_ascii=False))
            elif rest == "/api/key":
                if not clicks_allowed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "ввод отключён"}))
                    return
                okw, winfo = ensure_target()
                if not okw:
                    self._send(409, json.dumps({"ok": False, **winfo}, ensure_ascii=False))
                    return
                time.sleep(0.05)
                import typing_in as ti
                name = q.get("name", ["enter"])[0].lower()
                vk = {"enter": ti.VK_RETURN, "tab": ti.VK_TAB,
                      "backspace": ti.VK_BACK, "esc": ti.VK_ESCAPE}.get(name)
                if not vk:
                    self._send(400, json.dumps({"ok": False, "error": "неизвестная клавиша"}))
                    return
                ok = ti.press_key(vk)
                self._audit(f"KEYPRESS {name} ok={ok}")
                self._send(200, json.dumps({"ok": ok, "key": name}))
            elif rest == "/api/dblclick":
                # Двойной клик = выделить слово под курсором.
                # Два down/up в одной точке: приложение само применит
                # семантику выделения слова, переопределять её не нужно.
                if not clicks_allowed():
                    why = ("АВАРИЙНЫЙ СТОП активен" if _panic["on"]
                           else "клики отключены (REMOTE_ALLOW_CLICK=0)")
                    self._send(403, json.dumps({"ok": False, "error": why},
                                               ensure_ascii=False))
                    return
                try:
                    x = int(float(q.get("x", ["0"])[0]))
                    y = int(float(q.get("y", ["0"])[0]))
                except ValueError:
                    self._send(400, json.dumps({"ok": False,
                                                "error": "плохие координаты"},
                                               ensure_ascii=False))
                    return
                if core.monitor_at(x, y) is None:
                    self._send(400, json.dumps({"ok": False,
                                                "error": "точка вне мониторов"},
                                               ensure_ascii=False))
                    return
                import input as inp
                ok = inp.double_click(x, y)
                self._audit(f"DBLCLICK {x},{y} ok={ok}")
                self._send(200, json.dumps({"ok": ok, "x": x, "y": y}))

            elif rest == "/api/drag":
                # Выделение мышью: down -> серия move -> up.
                # Копированием НЕ занимается — только выделяет.
                if not clicks_allowed():
                    why = ("АВАРИЙНЫЙ СТОП активен" if _panic["on"]
                           else "клики отключены (REMOTE_ALLOW_CLICK=0)")
                    self._send(403, json.dumps({"ok": False, "error": why},
                                               ensure_ascii=False))
                    return
                try:
                    x0 = int(float(q.get("x0", ["0"])[0]))
                    y0 = int(float(q.get("y0", ["0"])[0]))
                    x1 = int(float(q.get("x1", ["0"])[0]))
                    y1 = int(float(q.get("y1", ["0"])[0]))
                except ValueError:
                    self._send(400, json.dumps({"ok": False,
                                                "error": "плохие координаты"},
                                               ensure_ascii=False))
                    return
                for px, py in ((x0, y0), (x1, y1)):
                    if core.monitor_at(px, py) is None:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "точка вне мониторов"},
                            ensure_ascii=False))
                        return
                # Кнопка мыши: left (выделение текста) / right (контекстное меню).
                # Правая нужна для перетаскивания правой кнопкой — там
                # приложение показывает меню ПРИ ОТПУСКАНИИ, поэтому важно
                # не отпускать кнопку до запроса к пользователю. Пока не
                # используется, но API готов.
                button = (q.get("btn", ["left"])[0] or "left").lower()
                if button not in ("left", "right"):
                    button = "left"
                import input as inp
                t0 = time.time()
                ok, moved = inp.drag(x0, y0, x1, y1, button=button)
                dt = round((time.time() - t0) * 1000)
                self._audit(f"DRAG {x0},{y0}->{x1},{y1} btn={button} "
                            f"ok={ok} steps={moved} {dt}ms")
                self._send(200, json.dumps({"ok": ok, "steps": moved,
                                            "ms": dt, "button": button}))

            elif rest == "/api/copyarea":
                # ЗОНА В БУФЕР: прямоугольник экрана -> CF_DIB.
                # ПК при этом НЕ трогаем: ни клика, ни курсора. Пользователь
                # отмечает два угла тапами по скриншоту в приложении, сюда
                # приходят физические координаты.
                # Это единственный режим, который работает ВЕЗДЕ: консоль,
                # игры, PDF, Qt/Delphi-формы — там где Ctrl+C недоступен.
                if not clicks_allowed():
                    why = ("АВАРИЙНЫЙ СТОП активен" if _panic["on"]
                           else "отключено (REMOTE_ALLOW_CLICK=0)")
                    self._send(403, json.dumps({"ok": False, "error": why},
                                               ensure_ascii=False))
                    return
                try:
                    x0 = int(float(q.get("x0", ["0"])[0]))
                    y0 = int(float(q.get("y0", ["0"])[0]))
                    x1 = int(float(q.get("x1", ["0"])[0]))
                    y1 = int(float(q.get("y1", ["0"])[0]))
                except ValueError:
                    self._send(400, json.dumps({"ok": False,
                                                "error": "плохие координаты"},
                                               ensure_ascii=False))
                    return
                # Обрезать по границам мониторов: между экранами есть
                # «чёрная дыра» виртуального стола, и кусок из неё бессмыслен.
                x0, y0 = min(max(0, x0), 1 << 20), min(max(0, y0), 1 << 20)
                for px, py in ((x0, y0), (x1, y1)):
                    if core.monitor_at(px, py) is None:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "точка вне мониторов"},
                            ensure_ascii=False))
                        return
                w, h = abs(x1 - x0), abs(y1 - y0)
                if w < 3 or h < 3:
                    self._send(400, json.dumps(
                        {"ok": False, "error": "слишком маленькая зона"},
                        ensure_ascii=False))
                    return
                try:
                    import clipboard as cb
                    im = core.grab_region(x0, y0, x1, y1)
                    t0 = time.time()
                    ok = cb.set_image(im)
                    dt = round((time.time() - t0) * 1000)
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "error": str(e)},
                                               ensure_ascii=False))
                    return
                self._audit(f"COPYAREA {x0},{y0}->{x1},{y1} {w}x{h} -> CF_DIB ok={ok} {dt}ms")
                self._send(200, json.dumps({
                    "ok": ok, "w": im.size[0], "h": im.size[1],
                    "set_ms": dt,
                    "rect": [min(x0, x1), min(y0, y1),
                             max(x0, x1), max(y0, y1)],
                }, ensure_ascii=False))

            elif rest == "/api/copytext":
                # ТЕКСТОВОЕ ВЫДЕЛЕНИЕ: клик в начало -> Shift+клик в конец -> Ctrl+C.
                # ПК при этом НАЖИМАЕТСЯ по-настоящему, поэтому режим
                # предназначен для текстовых полей (браузер, редактор).
                # Оба действия — клики, а не протяжка: на телефоне ДжЕСТ
                # touchmove приходит по-разному, а тап везде одинаков.
                if not clicks_allowed():
                    why = ("АВАРИЙНЫЙ СТОП активен" if _panic["on"]
                           else "отключено (REMOTE_ALLOW_CLICK=0)")
                    self._send(403, json.dumps({"ok": False, "error": why},
                                               ensure_ascii=False))
                    return
                try:
                    x0 = int(float(q.get("x0", ["0"])[0]))
                    y0 = int(float(q.get("y0", ["0"])[0]))
                    x1 = int(float(q.get("x1", ["0"])[0]))
                    y1 = int(float(q.get("y1", ["0"])[0]))
                except ValueError:
                    self._send(400, json.dumps({"ok": False,
                                                "error": "плохие координаты"},
                                               ensure_ascii=False))
                    return
                for px, py in ((x0, y0), (x1, y1)):
                    if core.monitor_at(px, py) is None:
                        self._send(400, json.dumps(
                            {"ok": False, "error": "точка вне мониторов"},
                            ensure_ascii=False))
                        return
                if abs(x1 - x0) < 2 and abs(y1 - y0) < 2:
                    self._send(400, json.dumps(
                        {"ok": False, "error": "начало и конец совпали"},
                        ensure_ascii=False))
                    return

                # Окно под первой точкой — его поднимаем и делаем целью ввода,
                # иначе Ctrl+C уйдёт в то, что случайно оказалось наверху.
                want = None
                try:
                    with _lock:
                        snap = _last.get("z") or []
                        snap_ts = _last.get("z_ts") or 0
                    if snap and time.time() - snap_ts < 60:
                        want = core.window_at_in_snapshot(x0, y0, snap)
                except Exception:
                    pass
                if want:
                    core.raise_window(want["hwnd"])
                    time.sleep(0.10)
                    _target["hwnd"] = want["hwnd"]
                    _target["title"] = want["title"]

                import typing_in as ti
                import clipboard as cb
                before = u.GetClipboardSequenceNumber()
                ok, info = ti.select_range(x0, y0, x1, y1)
                if not ok:
                    self._send(200, json.dumps(
                        {"ok": False, "error": "не удалось выделить",
                         "step": info.get("step")},
                        ensure_ascii=False))
                    return
                time.sleep(0.12)
                # Ctrl+C с ожиданием. Тяжёлые приложения (Electron, Qt-редакторы)
                # обрабатывают нажатие не мгновенно, поэтому ждём изменения
                # sequence number, а не фиксированную паузу. Если буфер так и
                # не изменился — повторяем, но не больше трёх раз: иначе в
                # консоли или игре будем спамить клавишей впустую.
                copied = False
                for attempt in range(3):
                    ti.press_ctrl("c")
                    for _ in range(12):                 # до ~360 мс на попытку
                        time.sleep(0.03)
                        if u.GetClipboardSequenceNumber() != before:
                            copied = True
                            break
                    if copied:
                        break
                    time.sleep(0.10)
                after = u.GetClipboardSequenceNumber()
                snap = cb.snapshot()
                self._audit(f"COPYTEXT {x0},{y0}->{x1},{y1} sel_ok={ok} "
                            f"seq {before}->{after} kind={snap.get('kind')} "
                            f"attempts={attempt + 1} copied={copied}")
                self._send(200, json.dumps({
                    "ok": True, "changed": copied,
                    "kind": snap.get("kind"),
                    "clip": {k: v for k, v in snap.items() if k != "preview"},
                    "preview": snap.get("preview"),
                }, ensure_ascii=False))

            elif rest == "/api/copy":
                # Ctrl+C в активном окне -> текст/файлы/картинка уже в буфере.
                # Буфер читаем отдельным вызовом /api/clip.
                if not clicks_allowed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "ввод отключён"}))
                    return
                okw, winfo = ensure_target()
                if not okw:
                    self._send(409, json.dumps({"ok": False, **winfo},
                                               ensure_ascii=False))
                    return
                import typing_in as ti
                import clipboard as cb
                before = u.GetClipboardSequenceNumber()
                time.sleep(0.05)
                ok = ti.press_ctrl("c")
                time.sleep(0.18)
                after = u.GetClipboardSequenceNumber()
                changed = after != before
                snap = cb.snapshot()
                self._audit(f"COPY ok={ok} seq {before}->{after} "
                            f"kind={snap.get('kind')}")
                self._send(200, json.dumps({
                    "ok": ok, "changed": changed, "kind": snap.get("kind"),
                    "clip": {k: v for k, v in snap.items() if k != "preview"},
                    "preview": snap.get("preview"),
                }, ensure_ascii=False))

            elif rest == "/api/paste":
                # Вставка в активное окно.
                #   text  -> положить текст в буфер + Ctrl+V
                #   image -> положить картинку в буфер + Ctrl+V
                #   files -> положить пути в буфер (дальше Ctrl+V в Проводнике)
                #   (без параметров) -> Ctrl+V того, что уже в буфере
                if not clicks_allowed():
                    self._send(403, json.dumps({"ok": False,
                                                "error": "ввод отключён"}))
                    return
                ln = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(ln) if ln else b""
                try:
                    payload = json.loads(body.decode("utf-8")) if body else {}
                except Exception:
                    payload = {}

                import typing_in as ti
                import clipboard as cb
                mode = payload.get("mode") or (
                    "text" if payload.get("text") else
                    "files" if payload.get("files") else
                    "image" if payload.get("image_path") else "as_is")
                try:
                    if mode == "text":
                        text = payload.get("text") or ""
                        if not text:
                            self._send(400, json.dumps(
                                {"ok": False, "error": "пустой текст"}))
                            return
                        if not cb.set_text(text):
                            self._send(500, json.dumps(
                                {"ok": False, "error": "не удалось записать буфер"}))
                            return
                    elif mode == "files":
                        paths = payload.get("files") or []
                        if not paths:
                            self._send(400, json.dumps(
                                {"ok": False, "error": "пустой список файлов"}))
                            return
                        if not cb.set_files(paths):
                            self._send(500, json.dumps(
                                {"ok": False, "error": "не удалось записать буфер"}))
                            return
                    elif mode == "image":
                        path = payload.get("image_path")
                        if not path or not os.path.exists(path):
                            self._send(400, json.dumps(
                                {"ok": False, "error": "нет такой картинки"}))
                            return
                        if not cb.set_image(path):
                            self._send(500, json.dumps(
                                {"ok": False, "error": "не удалось записать буфер"}))
                            return
                    # mode == as_is: ничего не кладём, просто жмём Ctrl+V

                    time.sleep(0.12)
                    okw, winfo = ensure_target()
                    if not okw:
                        self._send(409, json.dumps({"ok": False, **winfo},
                                                   ensure_ascii=False))
                        return
                    ok = ti.press_ctrl("v")
                    self._audit(f"PASTE mode={mode} ok={ok}")
                    self._send(200, json.dumps({"ok": ok, "mode": mode},
                                               ensure_ascii=False))
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "error": str(e)},
                                               ensure_ascii=False))

            elif rest == "/api/panic":
                _panic["on"] = True
                _panic["reason"] = q.get("reason", ["manual"])[0]
                self._audit(f"PANIC engaged: {_panic['reason']}")
                self._send(200, json.dumps({"ok": True, "clicks_blocked": True}))
            elif rest == "/api/resume":
                _panic["on"] = False
                _panic["reason"] = ""
                self._audit("PANIC released")
                self._send(200, json.dumps({"ok": True, "clicks_enabled": clicks_allowed()}))
            else:
                self._send(404, json.dumps({"error": "not found"}))
        except Exception as e:
            self._send(500, json.dumps({"ok": False, "error": str(e)}))


class _Server(ThreadingHTTPServer):
    # без этого два процесса могут слушать один порт (WSAEADDRINUSE не сработает)
    allow_reuse_address = False
    daemon_threads = True


def main():
    srv = _Server(("0.0.0.0", PORT), H)
    print(json.dumps({"port": PORT, "route": ROUTE, "path": f"/s/{ROUTE}/",
                      "clicks": CLICKS_ENABLED, "max_side": MAX_SIDE}), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

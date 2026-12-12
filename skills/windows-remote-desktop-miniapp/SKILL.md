---
name: windows-remote-desktop-miniapp
description: Удалённое управление экраном Windows из Telegram — скриншот экрана в Mini App, тап по картинке передаёт клик в ту же точку ПК. Выбор монитора, зум, UI Automation для поиска элементов, аварийный стоп. Использовать, когда просят «покажи экран компа в телеге», «управлять ПК с телефона», «клик по скриншоту», «VNC-lite в боте», «нажми кнопку на компе с телефона».
---

# Пульт управления экраном Windows из Telegram

> ⚠️ **Этот скилл перекрывается двумя более актуальными:**
> • `telegram-miniapp-pc-control` — класс-уровень: транспорт (webview, туннель, key-гард, UI, ритм сдачи этапами).
> • `windows-desktop-automation` — исполнительский слой: DPI, координаты, UIA, **прямой клик `PostMessage`**, ввод `KEYEVENTF_UNICODE`, safety-gate.
>
> Загружать те два. Здесь остаётся история решений и ранние замеры; раздел
> «Клик» ниже устарел — финальная реализация шлёт `PostMessage` в окно из
> Z-снимка, а не `SendInput` по координате (см. `windows-desktop-automation`).

## Что это

Полноценный «VNC-lite» внутри Telegram: скриншот экрана → тап пальцем по картинке → клик мыши в ту же точку ПК.

НЕ путать с `telegram-volume-miniapp` (тот же каркас: сервер + туннель + Mini App) — здесь добавляется захват экрана, инъекция мыши и DPI-математика.

```
Telegram Mini App (webview)
    ↓ HTTPS
HTTPS-туннель (Cloudflare Tunnel)
    ↓
Python ThreadingHTTPServer :8898   (+ key-guard в пути)
    ↓
core.py   — ImageGrab + UIA (что под точкой)
input.py  — SendInput (клик)
```

## ГЛАВНОЕ: DPI — от этого зависит всё

**Симптом:** тап по кнопке в браузере промахивается на 25%, клики уезжают.

**Причина:** Windows 10 с масштабом 125% отдаёт РАЗНЫЕ координаты разным API:
- `GetSystemMetrics` → логические (1536×864)
- `ImageGrab` → физические (1920×1080)
- `SetCursorPos` → тоже логические в DPI-unaware процессе

**Решение — одна строка ДО любых вызовов GDI/user32:**

```python
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)                      # per-monitor
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()                            # system
```

После этого **все три источника сходятся** в физических пикселях:
```
метрики:    3200×1080
скриншот:   3200×1080   ← совпало
UIA rect:   кнопка Пуск = 399..440, 1020..1080  ← точное физ. положение
SetCursorPos: 11/11 тестовых точек — ТОЧНО
```

⚠️ Вызывать **до** `import tkinter`, `ImageGrab`, любых оконных вызовов. Позже — не подействует.

## Файлы

| Файл | Назначение |
|---|---|
| `scripts/core.py` | DPI-awareness, захват экрана (весь стол / один монитор), маппинг координат, UIA-проба элемента |
| `scripts/input.py` | `SendInput` — атомарный клик (move + down + up) |
| `scripts/typing_in.py` | Ввод Unicode-текста (`KEYEVENTF_UNICODE`), служебные клавиши, вставка через буфер |
| `scripts/server.py` | HTTP + HTML Mini App: экран, тап, зум, выбор монитора, ввод текста, СТОП |
| `scripts/start_remote.py` | Оркестратор: сервер → туннель → кнопка в ТГ → `state.json` |
| `scripts/test_point_click.py` | Безопасный тест клика: своё Tkinter-окно, сверка координат |
| `scripts/test_type_api.py` | Сквозной тест ввода: HTTP API → реальный Win32 Edit |
| `scripts/test_typing_win32.py` | Тест ввода в голый Win32 Edit (без фреймворков) |
| `scripts/test_chain.py` | **Цепочка «клик → ввод»**: клик сам выбирает окно, текст уходит туда |
| `scripts/test_dump.py`, `test_flaky.py` | Диагностика чтения из контрола и стабильности ввода при разных задержках |
| `scripts/dpi_probe.py`, `probe_map.py` | Диагностика DPI и маппинга координат |

## Установка

```bash
mkdir -p ~/AppData/Local/hermes/remoteapp && cd ~/AppData/Local/hermes/remoteapp
# скопировать 4 файла из scripts/

pip install pillow uiautomation comtypes
# Pillow — захват/сжатие; uiautomation+comtypes — дерево элементов

python start_remote.py --clicks      # с кликами
python start_remote.py               # только просмотр
```

## API

Все пути под `/s/<KEY>/`:

| Метод | Endpoint | Ответ |
|---|---|---|
| GET | `/` | HTML Mini App |
| GET | `/api/info` | мониторы (x,y,w,h,dpi,scale), виртуальные границы, `clicks_enabled`, `panic` |
| GET | `/api/shot?mon=all\|0\|1` | JPEG base64 + `phys` + `img` + `k` + `grab_ms` |
| POST | `/api/probe?vx&vy&mon` | что под точкой: тип, имя, rect, `phys`, `click_at`, цепочка родителей |
| POST | `/api/click?x&y` | клик в физические координаты. **НЕ требует выбранного окна**; попутно запоминает окно под точкой как цель для ввода |
| GET | `/api/windows` | список видимых окон верхнего уровня (hwnd, title, cls, pid, rect) + текущая цель + foreground |
| POST | `/api/target?hwnd=N` | выбрать целевое окно для ввода (N=0 — сбросить); попытка поднять его |
| POST | `/api/type` | JSON `{"text": "..."}` → ввод Unicode-текста в целевое окно |
| POST | `/api/key?name=enter\|tab\|backspace\|esc` | служебная клавиша |
| POST | `/api/panic` | аварийный стоп — блокирует клики до `resume` |
| POST | `/api/resume` | снять стоп |

## Маппинг координат — сердце системы

Каждый ответ `/api/shot` содержит:

```python
meta = {
  "phys": {"x","y","w","h"},   # физический прямоугольник захваченной области
  "img":  {"w","h"},           # размер отданной картинки
  "k":    img_w / phys_w,      # коэффициент сжатия
}
```

Пересчёт в обе стороны:
```python
phys_x = phys.x + img_x / k
img_x  = (phys_x - phys.x) * k
```

`phys` — **абсолютные координаты**, поэтому одна и та же формула работает и для всего стола, и для обрезанного монитора. Это главное архитектурное решение: не считать смещение отдельно.

### Один монитор отдаётся 1:1

```python
# mon=0 (1920×1080 @125%): img 1920×1080, k=1.000, 145 КБ
# mon=1 (1280×1024 @100%): img 1280×1024, k=1.000, 163 КБ
# mon=all:                 img 1400×472,  k=0.438,  82 КБ
```

Для одного монитора `max_side=None` — полное разрешение. Это **в 2.3 раза точнее**, чем сжатый общий вид. Всегда советовать пользователю выбрать конкретный экран.

## uiautomation: найти элемент под точкой

```python
import uiautomation as auto
auto.SetGlobalSearchTimeout(1.0)
el = auto.ControlFromPoint(px, py)     # px,py — ФИЗИЧЕСКИЕ пиксели
rect = el.BoundingRectangle             # тоже физические — совпадает!
```

Обход вверх по `GetParentControl()` до 8 уровней, ищем первый кликабельный тип:
`Button, MenuItem, Hyperlink, TabItem, CheckBox, RadioButton, ListItem, TreeItem, SplitButton, Edit, ComboBox`.

**Пустые имена.** Tkinter-кнопки и часть Win32-элементов отдают `Name = ""`. Fallback по паттернам:

```python
vp = el.GetValuePattern()        # .Value
legacy = el.GetLegacyIAccessiblePattern()  # .Value / .Name / .Description
tp = el.GetTextPattern()         # .DocumentRange.GetText(-1)
```

## Клик: что ушло за день практики

**Финальная логика — клик ровно в точку тапа, без «привязки к элементу»:**

```javascript
const pt = target.phys;   // ← именно phys, не click_at/center
```

Раньше было `target.click_at || target.center` — клик прыгал в центр найденной кнопки. Пользователь попросил убрать: «передавай клик туда, куда кликнул, без проверок». Оставить только подтверждение и отмену.

**Почему привязка к центру была плохой идеей:** у крупного контейнера (`Pane` 586×329) центр совсем не там, где тап. Приходилось вводить эвристику «маленький элемент → центр, крупный → точка тапа», и это всё равно удивляло.

### SendInput

```python
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP   = 0x0004
# структура INPUT + MOUSEINPUT, u.SendInput(1, byref(inp), sizeof(INPUT))
```
`SetCursorPos` двигает, `SendInput` нажимает — атомарно, иначе окно может не получить пару down/up.

## Аварийный стоп — обязателен

Клик по живому компьютеру = риск нажать «Удалить». Двухуровневая защита:

1. **Подтверждение** — кнопка `«Клик в X,Y»` с реальными координатами, рядом «Отмена».
2. **СТОП** — красная кнопка, шлёт `/api/panic`, сервер ставит `_panic = True` и `clicks_allowed()` возвращает False → HTTP 403. Двойной тап по «ЗАБЛОКИРОВАНО» снимает (без перезапуска).

```python
def clicks_allowed():
    return CLICKS_ENABLED and not _panic["on"]
```

Проверка, что стоп реально работает:
```
POST /api/panic  → panic: True, clicks_enabled: False
POST /api/click  → 403 «АВАРИЙНЫЙ СТОП активен»
```

## Зум и точность

- `+`/`−` — ×1.6 за шаг, до ×6
- пинч двумя пальцами
- `⤢` — вписать целиком
- маппинг при зуме считается от `getBoundingClientRect()` **каждый раз**, иначе съезжает

Практика: на телефоне 3 px экрана = 1 точка пальца. При зуме ×3 промах падает с ~3 px до ~1.5 px, а отдача 1:1 даёт ещё ×2.3.

⚠️ Округление при зуме даёт **±1 пиксель** погрешности. Нормально, но знать.

## Клик vs ввод: РАЗНАЯ механика (не путать!)

Самая дорогая ошибка этой сессии — я добавил ввод текста и заодно навесил на **клик** требование выбирать целевое окно. Пользователь поймал сразу: «Погоди! но с мышкой же у тебя всё работало!»

| | Механика | Нужно активное окно? |
|---|---|---|
| **Клик** | `SetCursorPos(x,y)` + `SendInput` по координате экрана | ❌ **НЕТ** — Windows сам активирует окно под курсором |
| **Текст/клавиша** | `SendInput` с `KEYEVENTF_UNICODE` | ✅ Да — уходит в окно, которое владеет фокусом |

**Правило: никогда не ставить клику предусловие «выбрано окно».** Клик по своей природе не зависит от фокуса. Любая проверка `ensure_target()` перед кликом — регрессия, которая ломает работавшую функцию.

## Куда уходит ввод: фокус, а не координаты

**Симптом от пользователя:** «ввожу текст, но он попадает в строку бота, а не в экран компьютера».

**Причина:** текст идёт в **окно с фокусом**. Удалённый сервер живёт в фоне, а на ПК пользователь смотрит в Telegram — фокус там, туда и печатается. Проверка:

```python
hwnd = u.GetForegroundWindow()
# 'erv_HA_HOME_bot – (301205)'  ← вот куда уходил текст
```

**Решение — клик сам объявляет цель.** Тап по экрану попадает в окно под точкой, и это окно запоминается как цель для последующего ввода:

```python
def root_window_at(px, py):
    """Окно верхнего уровня под точкой: WindowFromPoint + GetAncestor(GA_ROOT)."""
    h = u.WindowFromPoint(POINT(px, py))
    for _ in range(24):
        parent = u.GetAncestor(h, 2)      # GA_ROOT
        if not parent or parent == h:
            break
        h = parent
    return hwnd_info(h)
```

В обработчике клика: `_target.update(root_window_at(px, py))`. Дальше ввод без ручного выбора — тапнул в поле, печатай.

Плюс ручной выбор: `GET /api/windows` (список) + `POST /api/target?hwnd=N`.

📎 Полный код (`safe_title`, `windows`, `root_window_at`, `raise_window`, `ensure_target`) и диагностическая таблица «симптом → причина» — в `references/window-targeting.md`.

### ⚠️ raise_window на УЖЕ активном окне убивает фокус поля

`SetForegroundWindow` на окне, которое уже на переднем плане, **сбрасывает фокус с конкретного поля ввода на само окно** — и текст проваливается «в никуда». Симптом: цель определена верно, `type_text` отчитывается `ok=True, chars=26`, а в поле пусто.

```python
def ensure_target():
    fg = u_foreground() or {}
    if fg.get("hwnd") == _target["hwnd"]:
        return True, {...}        # уже активно — НЕ трогать фокус
    core.raise_window(_target["hwnd"])
```

**Всегда поднимать окно только если оно не активно.**

### raise_window: Foreground lock и ALT-финт

`SetForegroundWindow` блокируется Windows, если вызывающий процесс сам не в фокусе (а фоновый сервер — не в фокусе никогда). Рабочая последовательность в несколько попыток:

```python
u.ShowWindow(hwnd, 5)                 # SW_SHOW / 9 = SW_RESTORE если minimized
u.AttachThreadInput(fg_tid, cur_tid, True)
u.BringWindowToTop(hwnd); u.SetForegroundWindow(hwnd); u.SetFocus(hwnd)
# при неудаче — нажатие Alt снимает foreground-lock:
u.keybd_event(0x12, 0, 0, 0); u.keybd_event(0x12, 0, 2, 0)
u.SetForegroundWindow(hwnd)
u.AttachThreadInput(fg_tid, cur_tid, False)
```
Проверять результат через `GetForegroundWindow() == hwnd`, а не по коду возврата.

## Ввод текста (кириллица, эмодзи, спецсимволы)

**Проблема:** `keybd_event` / `VkKeyScan` привязаны к текущей раскладке. Для русской буквы нужен либо VK под русскую раскладку, либо переключение языка — для удалённого ввода это нерабоче.

**Решение — `KEYEVENTF_UNICODE`:** символ передаётся как UTF-16 код в `wScan`, раскладка полностью игнорируется.

```python
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_KEYUP   = 0x0002

def type_char(ch):
    raw = ch.encode("utf-16-le")      # эмодзи вне BMP даст 4 байта = 2 слова
    for i in range(0, len(raw), 2):
        unit = int.from_bytes(raw[i:i+2], "little")
        _send_key(0, unit, KEYEVENTF_UNICODE)
        _send_key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
```

Проверено на живом Win32 Edit — **6 из 6 наборов точно**:

| Набор | Результат |
|---|---|
| `Hello World 123` | OK |
| `Привет, мир! Ёж и ёлка` | OK |
| `!@#$%^&*()_+-=[]{}|;:',.<>/?~\`` | OK |
| `½ ¼ ¾ × ÷ ° § ± №` | OK |
| `Заказ №42: 3×5 = 15, 50% скидка` | OK |
| `тест 🎯✅🔥` | OK |

Скорость: 15 символов ≈ 213 мс, 31 символ ≈ 662 мс (≈14 мс/символ).

**Служебные клавиши** — обычный VK, без UNICODE: `VK_RETURN 0x0D`, `VK_TAB 0x09`, `VK_BACK 0x08`, `VK_ESCAPE 0x1B`.

**Для больших объёмов** — буфер обмена + Ctrl+V (`type_text_clipboard`). Быстро, но затирает клипборд пользователя; сохранять/восстанавливать предыдущее содержимое.

### API

| Метод | Endpoint | Тело/параметры |
|---|---|---|
| POST | `/api/type` | JSON `{"text": "..."}`, опц. `{"delay": 0.004}` → `{"ok","chars","ms"}` |
| POST | `/api/key?name=enter\|tab\|backspace\|esc` | служебная клавиша |

Текст передаётся **в теле POST**, не в query — иначе длинные строки упрутся в лимит URL. Оба эндпоинта подчиняются аварийному стопу (`clicks_allowed()` → 403).

### UI

Кнопка «⌨ Ввод» рядом со СТОП открывает панель: поле, кнопка «Ввод», и ряды быстрых клавиш (Enter / Tab / Backspace / Esc). Enter в поле отправляет текст.

## Клики «не доходят» — главная причина: гонка за передний план

**Симптом:** пользователь тапает по скриншоту браузера, но клик уходит в Telegram (или другое окно). Выглядит как «клик не работает», хотя `ok=True`.

**Причина:** `SendInput` бьёт в точку экрана, но попадает в то окно, что **физически сверху в этот момент**. Скриншот снимается в момент T1 (сверху браузер), а клик приходит в T2 — за это время Telegram активировался от нового сообщения и накрыл всё.

Диагностика — в журнале видно виновника:
```
CLICK phys=2040,84 ok=True target='erv_HA_HOME_bot – (301212)'
```

**Решение — Z-снимок вместе со скриншотом:**

```python
def z_snapshot():
    """Видимые окна в Z-порядке (сверху вниз) + их прямоугольники."""
    out = []
    def _cb(hwnd, lparam):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd): return True
        ...
        out.append({"hwnd": int(hwnd), "title": ..., "rect": [l,t,r,b]})
        return True
    u.EnumWindows(WNDENUMPROC(_cb), 0)   # порядок EnumWindows = Z-порядок
    return out
```

`EnumWindows` обходит окна **сверху вниз**, поэтому первое покрывающее точку окно — то, что пользователь видел. Сохранять снимок рядом с JPEG (`_last["z"]`, `_last["z_ts"]`), при клике:

```python
want = core.window_at_in_snapshot(px, py, snap)
if want and core.raise_window(want["hwnd"]):
    time.sleep(0.12)      # дать окну реально выйти наверх
# только теперь кликаем
```

Снимок годен ~25 секунд — после этого окна могли перестроиться.

**Проверено:** окно-помеха перекрывает точку → клик всё равно уходит в окно из снимка, текст доходит. См. `scripts/test_zorder.py`.

## raise_window: почему SetForegroundWindow не работает

Сервер живёт в фоне, поэтому `SetForegroundWindow` блокируется foreground-lock. Рабочая последовательность:

1. `ShowWindow(hwnd, 5)` или `9` (SW_RESTORE, если свёрнуто)
2. `AttachThreadInput(fg_tid, cur_tid, True)` — к потоку активного окна
3. `BringWindowToTop` + `SetForegroundWindow` + `SetFocus`
4. Если не вышло — **финт с Alt**: `keybd_event(VK_MENU, 0, 0, 0)` + `keybd_event(VK_MENU, 0, 2, 0)` снимает блокировку на миг
5. Повторить 3–4 раза с нарастающей паузой

⚠️ **Не поднимать окно, если оно УЖЕ активно.** `SetForegroundWindow` на активном окне **сбрасывает фокус с конкретного поля ввода на само окно** — и текст уходит «в никуда». Проверять `GetForegroundWindow() == hwnd` и в этом случае ничего не трогать.

## Клик vs текст: разные требования

| | Как работает | Нужно активное окно |
|---|---|---|
| **Клик** | `SetCursorPos` + `SendInput` в точку экрана | ❌ Нет (Windows сам активирует окно под курсором) — но нужен Z-снимок, чтобы поднять то, что видел пользователь |
| **Текст** | `SendInput` Unicode | ✅ Да — идёт в окно с фокусом |

⚠️ **Не требовать выбранного окна для клика.** Это была реальная регрессия: клик работал без всяких условий, а «улучшение» с обязательным выбором цели его сломало. Пользователь это заметил сразу: «Погоди! но с мышкой же у тебя всё работало!»

**Правильный паттерн:** клик не требует цели, но сам делает окно под точкой целью для последующего ввода. Тапнул в поле — печатай, ничего выбирать не надо.

## Суррогаты в заголовках окон ломают JSON

Заголовок `erv_HA_HOME_bot – (301198)` содержит `\u200e` (LRM), а Telegram-заголовки — непарные суррогаты от обрезки эмодзи. `json.dumps` такое пропускает, но `.encode("utf-8")` падает:

```
'utf-8' codec can't encode characters: surrogates not allowed   → HTTP 500
```

Санитайзер на входе (в `core.safe_title`): выкинуть `0xD800..0xDFFF`, управляющие `< 0x20`, bidi-маркеры `0x200E/0x200F/0x202A..0x202E`. Применять ко ВСЕМ заголовкам, уходящим в JSON.

## Pitfalls

- ⚠️ **Заголовки окон ломают JSON-ответ (HTTP 500 `surrogates not allowed`).** Заголовок вида `erv_HA_HOME_bot – (301198)` содержит `\u200e` (LRM), а Telegram-заголовки с обрезанными эмодзи дают **непарные суррогаты**. `json.dumps` их пропускает, но `.encode("utf-8")` падает. Итог: `/api/windows` отдаёт 500 без внятного тела, и это выглядит как «сервер сломался», хотя данные в порядке. Чистить на входе:
  ```python
  def safe_title(s):
      out = []
      for ch in s or "":
          cp = ord(ch)
          if 0xD800 <= cp <= 0xDFFF: continue      # суррогат
          if cp < 0x20 or cp == 0x7F: continue     # управляющие
          if cp in (0x200E,0x200F,0x202A,0x202B,0x202C,0x202D,0x202E): continue
          out.append(ch)
      return "".join(out).strip()
  ```
  Применять к **любому** заголовку окна до сериализации: в `/api/windows`, в `/api/info`, в журнале.
- ⚠️ **`allow_reuse_address = False` в классе СЕРВЕРА, не хендлера.** Иначе два процесса слушают один порт (Windows `SO_REUSEADDR`), запросы идут то в один, то в другой — кэши расходятся, UI врёт. Проверка: `netstat -ano | grep ":8898.*LISTENING"` → должен быть один PID. В хендлере этот атрибут **не работает**.
- ⚠️ **`/api/windows` и `/api/target` — GET vs POST.** Список окон это GET, а выбор цели — POST (`do_GET` / `do_POST` в `BaseHTTPRequestHandler` разведены). Вставить GET-эндпоинт в `do_POST` → 404 при обращении браузера.
- ⚠️ **Тестовое окно перекрыто другим окном — клик по координате уйдёт в перекрывающее.** В тестах создавать окно с `WS_EX_TOPMOST` (`0x00000008` в `CreateWindowExW`), иначе тап по «своей» координате попадёт в чужое окно, и тест покажет ложный провал цели.
- ⚠️ **`GetMessageW` отдаёт сообщения только для окон СВОЕГО потока.** Если окно создано в главном потоке, а цикл сообщений крутится в другом — очередь никто не разбирает, `WM_CHAR` от SendInput теряется, поле остаётся пустым. Окно и pump должны жить в **одном** потоке.
- ⚠️ **`SendMessageW` без объявленных `argtypes` обрезает указатели на x64.** ctypes конвертирует Python-int в `c_int` (32 бита), и в буфер попадает мусор из соседней памяти. Обязательно:
  ```python
  u.SendMessageW.argtypes = [wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
  u.SendMessageW.restype = ctypes.c_ssize_t
  ```
- ⚠️ **НИКОГДА не брать адрес у временного `c_wchar_p()`.** Классическая ловушка:
  ```python
  # ПЛОХО — объект уничтожается сразу после .value:
  ptr = ctypes.cast(ctypes.c_wchar_p(s), ctypes.c_void_p).value
  u.SendMessageW(h, WM_SETTEXT, 0, ctypes.c_ssize_t(ptr))   # мусор!

  # ПРАВИЛЬНО — живой буфер держится до вызова:
  buf = ctypes.create_unicode_buffer(s)
  u.SendMessageW(h, WM_SETTEXT, 0, ctypes.c_ssize_t(ctypes.addressof(buf)))
  ```
  **Симптом, который сбивает с толку:** после `set_edit(edit, "")` контроль содержит 3 битых символа, `WM_GETTEXTLENGTH` возвращает **3** вместо **0**, и все последующие проверки падают с ложным «+3 символа ввода». Ввод при этом был корректен — врал только код очистки. Проверка: `print(repr(ctypes.wstring_at(ptr)))` на таком указателе даёт случайные иероглифы вместо строки.
- ⚠️ **`WM_GETTEXT` может писать больше, чем вернул `WM_GETTEXTLENGTH`.** Читать буфер с запасом (`n + 2`, минимум 1024), `ctypes.memset` обнулять память и обрезать по первому `\x00` через `wstring_at`.
- ⚠️ **`SetForegroundWindow` блокируется Windows**, если процесс не в фокусе. Обход — `AttachThreadInput` к потоку текущего foreground-окна, затем `SetForegroundWindow` + `SetFocus`, затем `Detach`.
- ⚠️ **Win11 Notepad одноэкземплярный**: `notepad.exe file.txt` открывает файл в **уже работающем** процессе. Тест «запустить блокнот и найти окно» попадёт в чужое окно с чьим-то файлом. Привязываться к PID или сравнивать список окон до/после.
- ⚠️ **Tkinter — плохой полигон для проверки Unicode.** Он искажает `½→Ѕ`, `¼→ј`, `×→Ч` при отображении, хотя ввод корректен. Проверять на голом Win32 `Edit` или читать текст из контрола, а не глазами.
- ⚠️ **`mon=all` ломает координаты в тестах.** Сжатая картинка k=0.44: пиксель 669 → физ. 1529. Если передаёшь в `/api/probe` координаты как 1:1, получишь «точка вне мониторов». Всегда указывай `mon=<индекс>` когда работаешь с 1:1.
- ⚠️ **`ImageGrab.grab(all_screens=True)` включает разрыв между мониторами.** У мониторов `0..1536` и `1920..3200` картинка 3200 px шириной — с чёрной дырой 384 px. Не склеивать линейно, маппить через `phys` из метаданных.
- ⚠️ **Монитор ниже по высоте даёт чёрную полосу снизу.** Проверять `monitor_at()` — клик в пустоту бессмыслен.
- **`ControlFromPoint` возвращает контейнер, а не кнопку.** Всегда идти вверх по дереву до кликабельного типа.
- **Имя элемента часто пустое.** Fallback через Value/Legacy/Text паттерны.
- **`RECT` из колбэка `EnumDisplayMonitors` инвалидируется** — копировать поля в питон-объект **внутри** колбэка.
- **`browser_click` в тестах промахивается**, если элемент перекрыт панелью — использовать программный `el.click()` через `browser_console`.
- **UIA не видит свежесозданное окно сразу** — `time.sleep(1.5)` + `SetForegroundWindow` перед пробой.
- **DpiAwareness вызывать до `import tkinter`.**
- Сервер на `127.0.0.1`, наружу только туннель. Приватность: скриншот всего экрана уходит в Telegram — предупреждать пользователя.
- **Ввод текста опаснее клика**: можно напечатать что угодно в любое поле. Держать под тем же аварийным стопом, что и клики.

## Тестирование (безопасно, на своём окне)

**НИКОГДА не тестировать клик на рабочем столе пользователя.** Создавать своё Tkinter-окно:

```python
root = tk.Tk(); root.title("TEST"); root.geometry("560x360+420+280")
root.attributes("-topmost", True)
cv = tk.Canvas(root, bg="#1d2733"); cv.place(x=20,y=130,width=520,height=210)
root.bind("<Button-1>", lambda e: hits.append((e.x_root, e.y_root)))
# поднять: FindWindowW(None,"TEST") + SetForegroundWindow, sleep(1.5)
```

Затем кликать через API и сверять: попала ли координата в `e.x_root/e.y_root` (**точность ±1 px**).

Финальный тест, который всё доказал:
```
тап (509,518) -> phys=[509,518] | событие в (509,518) | ТОЧНО
тап (679,618) -> phys=[679,618] | событие в (679,618) | ТОЧНО
тап (859,558) -> phys=[859,558] | событие в (859,558) | ТОЧНО
```

## Права и ограничения

- Консольная сессия (session 1) — инъекция работает.
- **Высокий уровень целостности** у обычного процесса → клики доходят и в админские окна (без UAC-elevation).
- **Заблокированный экран / Winlogon desktop** — `OpenInputDesktop` вернёт 0, инъекция невозможна. Проверять:

```python
h = u.OpenInputDesktop(0, False, 0x0001)   # 0 = недоступен
sid = ProcessIdToSessionId(...)             # 1 = консоль
```
- Не работает поверх UAC-подтверждений (secure desktop) — это by design.

## Производительность (замерено)

| Операция | Время |
|---|---|
| `ImageGrab.grab(all_screens)` | 139–200 мс |
| resize + JPEG q70 | ~97 мс |
| весь цикл «снять → отдать по HTTP» | 200–260 мс |
| запрос через туннель (keep-alive) | 0.7–2 с |
| UIA `ControlFromPoint` | 50–150 мс |

## Обобщение

Каркас (туннель + key-guard + Mini App) переиспользуется для любого локального контрола. Меняется только средний слой: громкость (`telegram-volume-miniapp`), яркость (WMI/DDC-CI), медиа (`keybd_event`).

## Окружение автора

- Windows 10, 2 монитора: 1920×1080 @125% (primary) + 1280×1024 @100%.
- Виртуальный стол 3200×1080, между мониторами разрыв 384 px.
- Python 3.11, Pillow 12.2.0, comtypes 1.5.0, uiautomation.
- Проект: `~/AppData/Local/hermes/remoteapp/`, порт 8898.
- Бот `erv_hermes_home_bot`, chat_id `304442889`, токен в `~/AppData/Local/hermes/.env`.
- Туннельный клиент: `~/AppData/Local/hermes/bin/` (имя бинарника — см. start_remote.py).

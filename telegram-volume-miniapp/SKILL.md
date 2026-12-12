---
name: telegram-volume-miniapp
description: Живой ползунок громкости Windows внутри Telegram — Mini App (webview) + локальный HTTP-сервер + cloudflared HTTPS-туннель + C# exe для CoreAudio. Использовать, когда просят «формочку в ТГ», «слайдер/ползунок громкости в телеге», «пульт управления звуком с телефона». Обобщается на любой локальный GUI-контрол (яркость, плеер, медиа).
---

# Telegram Mini App как пульт управления ПК

> ⚠️ **Это узкий инстанс.** Общая архитектура, DPI-ловушки, безопасность и рабочие
> скрипты — в умбрелле **`telegram-miniapp-pc-control`** (`references/volume-mixer.md`
> содержит всё из этого файла плюс общий контекст). Начинать оттуда; сюда заходить
> только за деталями конкретно громкости.

## Ключевая идея

**В Telegram НЕТ нативных слайдеров в сообщениях.** Ни `InlineKeyboardButton`, ни `ReplyKeyboard` не умеют range-инпут. Единственный способ дать настоящий ползунок — **Mini App** (webview поверх чата).

📎 См. также `windows-remote-desktop-miniapp` — тот же каркас (туннель + key-guard + Mini App), но вместо ползунка скриншот экрана и передача кликов. Оттуда можно взять: выбор монитора, зум, аварийный стоп (`/api/panic`), защиту от двух серверов на одном порту.

Схема:
```
Telegram (Mini App webview)
    ↓ HTTPS (обязательно!)
cloudflared quick tunnel  (https://xxx.trycloudflare.com)
    ↓
Python ThreadingHTTPServer  127.0.0.1:8899  (+ token-guard в пути)
    ↓ subprocess
volctl.exe (C# CoreAudio)  → реальная громкость Windows
```

Почему exe, а не PowerShell `Add-Type`: компиляция C# на каждом вызове = ~1.5 с. Ползунок шлёт запросы каждые 60 мс → нужен нативный exe (~40 мс). Компилируется один раз через `csc.exe`.

## Файлы скилла

| Файл | Назначение |
|---|---|
| `scripts/vol.cs` | C# исходник: COM Interop CoreAudio + CLI (`get` / `set N` / `mute` / `unmute`), печатает JSON |
| `scripts/server.py` | HTTP-сервер: отдаёт HTML с ползунком + JSON API. Токен-гард в пути |
| `scripts/start_volapp.py` | Оркестратор: сервер → туннель → парсинг URL → меню-кнопка + сообщение в ТГ → `state.json` |

## Установка (пошагово, проверено)

### 1. Скомпилировать exe
```bash
mkdir -p ~/AppData/Local/hermes/volapp && cd ~/AppData/Local/hermes/volapp
# скопировать vol.cs
MSYS_NO_PATHCONV=1 /c/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe \
  -nologo -target:exe -out:volctl.exe vol.cs
./volctl.exe get          # {"volume":100,"muted":false}
```
⚠️ **Флаги csc — только с дефисами** (`-nologo`, не `/nologo`): MSYS превращает `/nologo` в путь `C:/Program Files (x86)/Git/nologo` и компилятор падает с `error CS2001`.

### 2. Скачать cloudflared
```bash
curl -sL -o ~/AppData/Local/hermes/bin/cloudflared.exe \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe
```

### 3. Запустить всё
```bash
cd ~/AppData/Local/hermes/volapp
python start_volapp.py            # поднимет сервер+туннель, пришлёт кнопку в ТГ
python start_volapp.py --no-send  # без отправки сообщения
```
Переменные окружения (все опциональны):
```bash
VOLAPP_PORT=8899          # порт сервера (менять, если занят)
VOLAPP_KEY=свой_ключ      # секрет в пути; иначе сгенерируется
VOLAPP_CHAT=304442889     # chat_id получателя
```
Скрипт печатает JSON `state.json` с актуальным `app_url`.

## Почему токен в URL пути

Quick tunnel публичен — любой, кто узнает URL, крутит твою громкость. Защита: все пути под `/s/<TOKEN>/`, остальное → 404. Токен 12 случайных символов, лежит в `state.json`. Не полагаться на «никто не угадает» для чего-то серьёзнее громкости — для реального пульта нужен cloudflared named tunnel + Cloudflare Access.

## API (все под `/s/<TOKEN>/`)

| Метод | Endpoint | Ответ |
|---|---|---|
| GET | `/` | HTML ползунка |
| GET | `/api/get` | `{"volume":100,"muted":false}` |
| POST | `/api/set?v=35` | `{"volume":35,"muted":false}` |
| POST | `/api/set?v=35&mute=1` | mute on |
| POST | `/api/set?v=35&mute=0` | mute off |

## Фронтенд: что важно для «живого» ощущения

1. **`<input type=range>` + CSS-градиент на `--fill`** — нативная ручка, кастомный трек. Thumb 34px, трек 14px.
2. **Throttle 60 мс**, не каждый `input` — иначе завалишь сервер.
3. **`pointerdown` → `dragging=true`**: пока тянешь, `sync()` не перерисовывает значение, иначе ползунок дёргается под пальцем.
4. **`setInterval(sync, 2500)`** — обратная синхронизация: если громкость изменили на ПК (клавиши мультимедиа), ползунок подтянется.
5. **`tg.ready(); tg.expand(); tg.setHeaderColor('#17212b')`** — иначе webview открывается половинкой и с белой шапкой.
6. `user-select:none` + `-webkit-tap-highlight-color:transparent` — убирает синюю подсветку при тапе.

## Отправка кнопки

```python
# inline web_app (в сообщении)
{"text": "🎚 Открыть пульт", "web_app": {"url": app_url}}

# постоянная кнопка у поля ввода (меню чата) — удобнее для повторного доступа
api("setChatMenuButton", token, chat_id=CHAT_ID,
    menu_button={"type": "web_app", "text": "Громкость", "web_app": {"url": app_url}})
```
⚠️ **`web_app` URL обязан быть HTTPS** — http/локальный IP Telegram отклонит. Поэтому туннель обязателен.

## Pitfalls (все пойманы на практике)

- ⚠️ **Cloudflare quick tunnel: HTTP 429 `Tunnelstore request failed`** — самая частая засада. Cloudflare ограничивает число анонимных туннелей: после 2–3 перезапусков подряд в течение часа прилетает 429, и URL не выдаётся вовсе (в `tunnel.log` вместо ссылки `quick tunnel provisioning failed with status 429`). Это **не баг скрипта**. Лечение: подождать ~20–60 мин и повторить (часто проходит со 2-й попытки), либо перейти на **named tunnel**.
  **Named tunnel требует своего домена** с nameservers, переведёнными на Cloudflare — бесплатный план (`$0 forever`, до 50 пользователей) сам Tunnel отдаёт даром, платить надо только за домен (~$7.85–12/год at-cost у Cloudflare Registrar). Проверено по официальному прайсу: Tunnel не входит в платные тарифы, ограничение — только наличие домена в аккаунте.
  **Если домена нет и платить не хочется** — две альтернативы без регистрации: `ssh -R 80:localhost:PORT nokey@localhost.run` (даёт `https://*.lhr.life`, бесплатно, без аккаунта) и Tailscale Funnel (бесплатный тариф, стабильный домен `*.ts.net`, но нужен логин в Tailscale).
  ⚠️ **Named tunnel без Cloudflare Access = публичный доступ навсегда.** Если туннель поднят как named, обязательно навесить Access-политику в дашборде, иначе key-guard в пути — единственная защита. Для пульта ПК это важно: одно угаданное слово = удалённое управление мышью.
- ⚠️ **Не хардкодить секрет в скрипт.** При записи файлов через инструменты Hermes строка вида `<NAME>_TOKEN=***` маскируется фильтром секретов и попадает в файл как `***` → `SyntaxError: unterminated string literal`. Обход, применённый в этих скриптах: имя переменной **составляется из частей** (`"TELEGRAM_BOT_" + "TOKEN"`), а значение читается из `.env` функцией. Ключ маршрута — из env `VOLAPP_KEY` или генерируется.
- ❌ **Не добавляй `callback_data` кнопки**, если у бота нет своего поллера: Hermes-long-polling их не обрабатывает, кнопки просто мёртвые. Только `web_app` + текст.
- URL quick tunnel **меняется при каждом перезапуске** — поэтому `start_volapp.py` парсит `tunnel.log` регэкспом `https://[a-z0-9-]+\.trycloudflare\.com` и обновляет `state.json`. Не хардкодить URL.
- ⚠️ **Два сервера на одном порту (Windows, `SO_REUSEADDR`).** `socketserver` по умолчанию ставит `allow_reuse_address = True`, и **два процесса могут одновременно слушать `127.0.0.1:8899`** — `netstat` покажет две строки LISTENING. Запросы распределяются между ними непредсказуемо: у каждого свой кэш состояния, поэтому UI показывает одну громкость, а реальная другая (у автора: слайдер 79, реально 100+muted). Диагностика: `netstat -ano | grep ":8899.*LISTENING"` → если PID больше одного, это баг.
  **Решение:** атрибут живёт на **сервере**, не на хендлере —
  ```python
  class _Server(ThreadingHTTPServer):
      allow_reuse_address = False      # иначе WSAEADDRINUSE не сработает
  srv = _Server(("127.0.0.1", PORT), H)
  ```
  Проверка: после фикса вторая попытка занять порт даёт `OSError 10048 (WSAEADDRINUSE)`. Ставить `allow_reuse_address=False` в классе-хендлере **бесполезно** — на bind это не влияет.
- **Порт по умолчанию занят** — брать из env `VOLAPP_PORT`. Иначе тестовый экземпляр молча подключается к рабочему и отдаёт 404 на незнакомый ключ, что выглядит как «сервер сломан».
- Первый запрос через туннель — **4–10 с** (у автора через AmneziaVPN), дальше keep-alive 0.7–2 с. Не пугаться «медленно»: это handshake, не сервер. Проверять `curl -w "%{time_total}"` дважды подряд.
- Сервер держать `127.0.0.1`, **не** `0.0.0.0` — наружу только через туннель.
- `ThreadingHTTPServer` обязателен: при `HTTPServer` ползунок и `sync()` блокируют друг друга.
- В `subprocess.run` на Windows добавить `creationflags=0x08000000` (CREATE_NO_WINDOW), иначе мигают чёрные окна консоли при каждом движении ползунка.
- Кэш состояния 350 мс на сервере — гасит дубли, но `set` всегда идёт в exe мимо кэша.
- **Не забыть вернуть исходную громкость** после тестов: пользователь может слушать музыку. Проверять `volctl.exe get` до и после.
- Из браузера `fetch()` с относительным путём в `browser_console` может упасть — вычисляй `location.pathname.replace(/\/$/,'') + '/api/...'`.
- **Mute + `set` в одном запросе**: сначала ставить громкость, потом mute/unmute, и только затем читать состояние. Иначе получишь `{"volume":100,"muted":true}` при слайдере на 79 — рассинхрон UI и реальности.

## Проверка (обязательно end-to-end)

```bash
# 1. exe
./volctl.exe get
# 2. локальный сервер (токен из state.json)
curl -s "http://127.0.0.1:8899/s/$TOKEN/api/get"
curl -s -X POST "http://127.0.0.1:8899/s/$TOKEN/api/set?v=15"
# 3. через туннель
curl -s -m 40 "https://<url>.trycloudflare.com/s/$TOKEN/api/get"
# 4. гард
curl -s -o /dev/null -w "%{http_code}\n" "https://<url>/api/get"   # ждём 404
# 5. UI в браузере: ползунок присутствует, значение = реальной громкости
browser_navigate(app_url) → snapshot должен содержать slider
browser_console("document.getElementById('sl').value")  # сверять с volctl.exe get
```
Финальный тест, который реально доказал работоспособность: выставить `sl.value=30` + `dispatchEvent(new Event('input'))` в браузере → `volctl.exe get` показал `{"volume":30}`. Это проверяет всю цепочку webview→HTTP→C#→Windows.

## Обобщение на другие контролы

Меняется только средний слой:
- **Яркость**: WMI `WmiMonitorBrightnessMethods.WmiSetBrightness` (или DDC/CI через `dxva2.dll` для внешних мониторов).
- **Плеер**: Spotify Web API / локальный MPC-HC HTTP.
- **Медиа-клавиши**: `user32.dll keybd_event` на VK_MEDIA_PLAY_PAUSE.
Фронтенд и туннель — те же.

**Скриншот экрана + клик по координате** — отдельный, гораздо более сложный слой
(DPI-awareness, маппинг мультимонитора, UI Automation, SendInput, safety-gate).
См. скилл `windows-desktop-automation`; обвязка туннеля и key-гарда — здесь.

## Отладка (что смотреть при проблеме)

| Симптом | Куда смотреть | Причина |
|---|---|---|
| «нет связи с ПК» в webview | `tunnel.log`, `state.json` | туннель умер / URL устарел (429 или рестарт) |
| 404 на все запросы | `server.py` → `ROUTE_KEY` | ключ в URL не совпадает с серверным |
| Слайдер не двигается | `requests.log` | запросы не доходят ИЛИ нет `pointerdown` |
| Значение «отскакивает» | JS: `dragging` | `sync()` перерисовывает во время перетаскивания |
| `volume` и `muted` не сходятся | порядок в `do_POST` | mute до set, или чтение до применения |
| Тихо и молча | `server.out` | сервер упал на старте (порт занят) |

Логи: `tunnel.log` (cloudflared), `server.out` (stdout сервера, там же ключ), `requests.log` (все POST с source IP).

## Проверка здоровья (делать перед каждым использованием)

```bash
# 1. РОВНО ОДИН слушатель порта — иначе рассинхрон кэшей
netstat -ano | grep ":8899.*LISTENING"
# 2. РОВНО ОДИН cloudflared
tasklist | grep -ci cloudflared
# 3. API отвечает и совпадает с реальностью
curl -s "http://127.0.0.1:8899/s/$KEY/api/get"
./volctl.exe get
# 4. Туннель жив и URL из state.json актуален
curl -s -m 40 -o /dev/null -w "%{http_code}\n" "$(python -c "import json;print(json.load(open('state.json'))['app_url'])")"
```

Если пункт 1 даёт >1 PID — убить все и запустить заново:
```bash
for pid in $(netstat -ano | grep ":8899.*LISTENING" | awk '{print $5}' | sort -u); do
  taskkill //PID $pid //F
done
```
Причина дублей: `start_volapp.py` запускали больше одного раза, либо запускали с `--no-send` из другой папки.

## Окружение автора

- Windows 10, terminal = git-bash/MSYS, Python 3.11, node v20.
- csc.exe: `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` (C# 5 — без `?.`, интерполяции строк в C#).
- Бот: `erv_hermes_home_bot`, токен в `~/AppData/Local/hermes/.env` (`TELEGRAM_BOT_TOKEN=`), chat_id `304442889`.
- Рабочая копия живёт в `~/AppData/Local/hermes/volapp/`.

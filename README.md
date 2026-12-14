# hermes-skills-pc-control

Скиллы Hermes для удалённого управления Windows из Telegram.

## Что внутри

| Скилл | Что делает |
|---|---|
| `windows-remote-desktop-miniapp` | Экран ПК в Telegram: скриншот, тап → мгновенный клик в точку, выбор монитора, зум, ввод текста (кириллица/эмодзи), аварийный стоп |
| `telegram-volume-miniapp` | Живой ползунок громкости Windows в Telegram (Mini App) |
| `windows-volume-control` | Громкость Windows из CLI/PowerShell (CoreAudio, без зависимостей) |

## Установка на новом компьютере

### Шаг 1. Поставить скилл

```bash
hermes skills tap add danmas/hermes-skills-pc-control
hermes skills install danmas/hermes-skills-pc-control/skills/windows-remote-desktop-miniapp --category devops
```

Без tap, напрямую по URL:

```bash
hermes skills install https://raw.githubusercontent.com/danmas/hermes-skills-pc-control/main/skills/windows-remote-desktop-miniapp/SKILL.md
```

### Шаг 2. Скопировать скрипты в рабочую папку и запустить установщик

```bash
cp -r ~/AppData/Local/hermes/skills/devops/windows-remote-desktop-miniapp/scripts \
      ~/AppData/Local/hermes/remoteapp

cd ~/AppData/Local/hermes/remoteapp
python setup_pc_control.py
```

Установщик сам:
1. проверит и поставит `pillow`, `uiautomation`, `comtypes`;
2. скачает туннельный клиент в `~/AppData/Local/hermes/bin/` (~55 МБ);
3. создаст `config.json` (порт, ключ маршрута, chat_id);
4. проверит DPI-awareness и найдёт мониторы;
5. поднимет сервер и убедится, что API отвечает.

Только проверить, ничего не меняя:

```bash
python setup_pc_control.py --check
```

### Шаг 3. Запустить

```bash
python start_remote.py --clicks
```

Скрипт поднимет сервер и отправит в Telegram кнопку с адресом. В боевом
режиме (`"tunnel": "nginx"`) туннель не запускается — адрес берётся из
`public_url`, а запросы идут через nginx на `.12`.
Без `--clicks` — только просмотр экрана, без кликов и ввода.

## Архитектура

```
телефон (Telegram webview)
   │ HTTPS, LE-сертификат
   ▼
erv-pc.carlinkmail.ru
   │
   ▼
nginx на 192.168.1.12 (Ubuntu)      proxy_pass, proxy_buffering off
   │ LAN
   ▼
server.py на 192.168.1.65:8899      слушает 0.0.0.0
   │
   ▼
core.py / input.py / clipboard.py   Win32: захват, клики, буфер
```

Публичные free-туннели для Mini App непригодны: pinggy отдаёт браузеру
заглушку ~15.4 КБ (curl её не видит, поэтому замеры через curl показывают
«всё летает»), cloudflared quick рвётся по PMTU, localhost.run душит канал.
Рабочее решение — проксировать через уже существующий nginx.

**Ключевое решение — направление соединения.** Обычно делают reverse-SSH
(«наш ПК стучится наружу»). Здесь наоборот: `.12` сам ходит к нам по LAN,
а наружу у него уже есть публичный вход с валидным сертификатом. Обратный
туннель не нужен — и вместе с ним уходят MTU, троттлинг, заглушки
и 60-минутные лимиты.

Два обязательных условия:

1. **Сервер слушает `0.0.0.0`, не `127.0.0.1`** — иначе `.12` получает
   `Connection refused`. Доступ всё равно закрыт маршрутом `/s/<route>/`
   и файрволом периметра.
2. **`proxy_buffering off` + `proxy_read_timeout 300s`** в nginx — иначе
   крупные скриншоты приходят рывком или обрываются.

Конфиг vhost:

```nginx
server {
    include sites-available/lets.inc;
    listen 80;  listen [::]:80;
    server_name erv-pc.carlinkmail.ru;
    location / {
        proxy_pass http://192.168.1.65:8899;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_buffering off;
        proxy_read_timeout 300s;
        client_max_body_size 32m;
    }
}
```

Затем `certbot --nginx -d erv-pc.carlinkmail.ru --redirect` — допишет
443-блок и редирект сам. Wildcard-DNS `*.carlinkmail.ru` уже указывает
на шлюз, так что новое имя работает без правки DNS.

Замер: скриншот 124 КБ — **0.21–0.25 с** (для сравнения, pinggy: обрыв
на 30 с). HTML 43 652 Б, JSON скриншота 165 823 Б — оба целиком.

Режим включается в `config.json` без туннеля вообще:

```json
{"tunnel": "nginx", "public_url": "https://erv-pc.carlinkmail.ru"}
```

`start_remote.py` в этом режиме не запускает процесс, а берёт URL из
`public_url` и держит демон, следя только за живостью сервера.

## Требования

- Windows 10/11
- Python 3.11+
- Свой Telegram-бот: токен в `~/AppData/Local/hermes/.env`
  (имя переменной смотри в своём `.env`)

⚠️ **У каждого компьютера — свой бот.** Если два компа используют один токен,
сообщения и кнопки придут в один чат и перепутаются.

## Настройки

Всё в `scripts/config.json` рядом со скриптами (создаётся установщиком):

```json
{
  "port": 8898,
  "route": "секретный-ключ-в-пути",
  "chat_id": 123456789,
  "max_side": 1400,
  "jpeg_quality": 70,
  "allow_click": true
}
```

`route` — секрет в URL (`/s/<route>/`). Без него все запросы дают 404.

## Как пользоваться

| Действие | Что происходит |
|---|---|
| Тап по скриншоту | **Сразу клик** на ПК в эту точку (окно активируется, как при обычном клике) |
| «⌨ Ввод» → текст | Текст уходит в то поле, куда тапал |
| «Все / Экран 1 / Экран 2» | Выбор монитора; один монитор отдаётся 1:1, без сжатия |
| `+` / `−` / пинч | Зум |
| «СТОП» | Мгновенная блокировка кликов и ввода |

## Безопасность

- Сервер слушает `0.0.0.0:8899` (нужно для прокси с `.12`) — в LAN, не в интернете.
  Наружу единственный вход — nginx с HTTPS; порт 8899 извне закрыт файрволом
- Все пути под секретным ключом `/s/<route>/`, остальное → 404
- Аварийный стоп: `POST /api/panic` блокирует клики и ввод
- Скриншоты уходят в Telegram — **не держи на экране секреты**

## Частые проблемы

| Симптом | Причина / решение |
|---|---|
| `429 Tunnelstore request failed` | Лимит бесплатных туннелей Cloudflare. Подождать 1–3 часа. Для постоянной работы — named tunnel со своим доменом |
| Ссылка в чате не открывается | Туннель перезапускался, адрес сменился. Открывай **последнюю** кнопку или меню-кнопку «Экран ПК» |
| Тап не попадает в нужное окно | Убедись, что выбрал конкретный экран, а не «Все» |
| Текст уходит не туда | Сначала тапни в поле на скриншоте, потом печатай |
| Клик не работает в игре | Игры на DirectInput игнорируют обычную инъекцию; это ограничение метода |

## Лицензия

MIT

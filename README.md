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

Скрипт поднимет сервер, туннель и отправит в Telegram кнопку с адресом.
Без `--clicks` — только просмотр экрана, без кликов и ввода.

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

- Сервер слушает только `127.0.0.1`, наружу — через HTTPS-туннель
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

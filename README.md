# hermes-skills-pc-control

Скиллы Hermes для удалённого управления Windows из Telegram.

## Что внутри

| Скилл | Что делает |
|---|---|
| `windows-remote-desktop-miniapp` | Экран ПК в Telegram: скриншот, тап → клик в точку, выбор монитора, зум, ввод текста, аварийный стоп |
| `telegram-volume-miniapp` | Живой ползунок громкости Windows в Telegram (Mini App) |
| `windows-volume-control` | Громкость Windows из CLI/PowerShell (CoreAudio, без зависимостей) |

## Установка

```bash
# добавить репозиторий как источник скиллов
hermes skills tap add danmas/hermes-skills-pc-control

# посмотреть, что доступно
hermes skills browse

# поставить нужное
hermes skills install danmas/hermes-skills-pc-control/skills/windows-remote-desktop-miniapp --category devops
hermes skills install danmas/hermes-skills-pc-control/skills/telegram-volume-miniapp --category devops
hermes skills install danmas/hermes-skills-pc-control/skills/windows-volume-control --category devops
```

Или напрямую по URL, без tap:

```bash
hermes skills install https://raw.githubusercontent.com/danmas/hermes-skills-pc-control/main/skills/windows-remote-desktop-miniapp/SKILL.md
```

## Требования

- Windows 10/11
- Python 3.11+ с `pillow`, `uiautomation`, `comtypes`
- `cloudflared.exe` (скачивается отдельно, см. SKILL.md)
- Telegram-бот с токеном в `~/.hermes/.env` (или `HERMES_HOME/.env`)

## Быстрый старт

```bash
pip install pillow uiautomation comtypes

# скачать cloudflared
curl -sL -o ~/.hermes/bin/cloudflared.exe \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe

# скопировать скрипты скилла в рабочую папку и запустить
python start_remote.py            # только просмотр экрана
python start_remote.py --clicks   # с кликами и вводом текста
```

## Безопасность

- Сервер слушает только `127.0.0.1`, наружу — через HTTPS-туннель
- Все пути под секретным ключом `/s/<KEY>/`, остальное → 404
- Аварийный стоп: `POST /api/panic` блокирует клики и ввод
- Скриншоты уходят в Telegram — не держите на экране секреты

## Лицензия

MIT

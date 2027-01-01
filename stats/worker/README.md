# DeckDeck Stats Worker

Анонимная статистика DeckDeck на Cloudflare Workers + D1. **URL:** `https://deckdeck-stats.funnyrain-deckdeck.workers.dev`

| Маршрут | Назначение |
| --- | --- |
| `POST /hit` (или `GET /hit?...`) | JSON `{install_id, version, language, os, event}` (тело до 2048 байт; `install_id` — 16–64 символа `[0-9a-fA-F-]`). `install_id` сразу заменяется на `HMAC-SHA256(STATS_SALT, install_id)`; сырой ID и IP не сохраняются. В D1 — одна строка на установку в день (`ON CONFLICT(day, uid)` обновляет версию/язык/ОС/событие/страну) + страна из Cloudflare geo. |
| `GET /summary` | Агрегаты для окна «Статистика» и дашборда `docs/index.html`: `total_users`, `dau`, `mau`, `versions`, `os`, `languages`, `countries`, `daily`, `generated_at`. |
| `GET /` | Служебный ответ `{ok, service, endpoints}`. |

## Файлы

| Файл | Назначение |
| --- | --- |
| `index.js` | Код Worker (ES-модуль, биндинг D1 `DB`, секрет `STATS_SALT`) |
| `schema.sql` | Схема D1 (таблица `hits`) |
| `wrangler.toml` | Конфиг Wrangler (имя, биндинг `DB`; `database_id` уже указан) |

## Развёртывание

```powershell
npm install -g wrangler
wrangler login
wrangler d1 create deckdeck-stats          # id → database_id в wrangler.toml (для новой БД)
wrangler d1 execute deckdeck-stats --remote --file=schema.sql
wrangler secret put STATS_SALT             # случайная строка 32+ символов
wrangler deploy
```

Проверка:

```powershell
curl.exe "https://deckdeck-stats.funnyrain-deckdeck.workers.dev/summary"
Invoke-RestMethod -Method Post -Uri "https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit" `
  -ContentType "application/json" `
  -Body '{"install_id":"0123456789abcdef0123456789abcdef","version":"4.6.1","language":"ru","os":"Windows 11","event":"start"}'
```

## Приватность

Приложение отправляет только случайный ID установки, версию, ОС, язык и событие `start` — не чаще раза в сутки (UTC). Сбор нужен только для статистики скачиваний и установок; включён по умолчанию и отключается галочкой «Отправлять анонимную статистику» в окне «Статистика» (`anonymous_stats: false`). См. `SECURITY.md` в корне репозитория.

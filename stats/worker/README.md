# DeckDeck Stats Worker

Анонимная статистика DeckDeck на Cloudflare Workers + D1.

- **URL:** `https://deckdeck-stats.funnyrain-deckdeck.workers.dev`
- `POST /hit` (или `GET /hit?...`) — принимает `install_id`, `version`, `language`, `os`, `event`; `install_id` сразу превращается в `HMAC-SHA256(STATS_SALT, install_id)`, сырой ID и IP не сохраняются; в D1 пишется одна строка на установку в день (+ страна из Cloudflare geo).
- `GET /summary` — публичные агрегаты для окна «Статистика» и дашборда `docs/index.html`: `total_users`, `dau`, `mau`, `versions`, `os`, `languages`, `countries`, `daily`.

## Файлы

| Файл | Назначение |
| --- | --- |
| `index.js` | Код Worker (модуль ES, привязка D1 `DB`, секрет `STATS_SALT`) |
| `schema.sql` | Схема D1 (`hits`) |
| `wrangler.toml` | Конфиг Wrangler (имя, биндинг `DB`) |

## Развёртывание

```powershell
npm install -g wrangler
wrangler login
wrangler d1 create deckdeck-stats          # id → в wrangler.toml
wrangler d1 execute deckdeck-stats --remote --file=schema.sql
wrangler secret put STATS_SALT             # случайная строка 32+ символов
wrangler deploy
```

Проверка:

```powershell
curl.exe "https://deckdeck-stats.funnyrain-deckdeck.workers.dev/summary"
curl.exe -X POST "https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit" `
  -H "Content-Type: application/json" `
  -d '{\"install_id\":\"0123456789abcdef0123456789abcdef\",\"version\":\"4.4.0\",\"language\":\"ru\",\"os\":\"Windows 11\",\"event\":\"start\"}'
```

## Приватность

Приложение отправляет только случайный ID установки, версию, ОС, язык и событие — раз в сутки. Сбор нужен только для статистики скачиваний и установок; включён по умолчанию и отключается галочкой «Отправлять анонимную статистику» в окне «Статистика». См. `SECURITY.md`.

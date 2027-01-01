# Политика безопасности / Security Policy

## Поддерживаемые версии

| Версия | Поддерживается |
| ------ | -------------- |
| 4.6.x  | Да             |
| < 4.6  | Нет (рекомендуется обновиться до 4.6.x) |

Обновления безопасности выпускаются только для актуальной ветки 4.6.x.

## Как сообщить об уязвимости

**Не открывайте публичный issue для уязвимостей.** Пожалуйста, используйте приватный
GitHub Security Advisory:

<https://github.com/FunnyRain/DeckDeck/security/advisories/new>

В отчёте желательно указать:

- версию DeckDeck и версию SteamOS;
- окружение (Windows 10/11, режим Steam Deck — Gaming или Desktop);
- подробные шаги воспроизведения и описание влияния;
- по возможности — минимальный PoC или фрагмент кода/логов (без ваших реальных
  паролей, ключей и IP-адресов).

Ответ будет дан по мере возможности; исправление и раскрытие информации
согласовываются через тот же приватный advisory.

## Модель безопасности

- **Пароли профилей** шифруются средствами Windows DPAPI (`CryptProtectData`) и
  расшифровываются только из-под той же учётной записи Windows. В репозитории
  пароли не хранятся; локальные данные лежат в `%APPDATA%\SteamDeckManager\`
  (`profiles.json`, `settings.json`, `mods_installed.json`, `fps_history.json`).
- **SSH-ключи**, создаваемые средствами приложения, сохраняются локально в
  `%APPDATA%\SteamDeckManager\keys\` и никуда не отправляются. Не публикуйте
  `profiles.json`, приватные ключи и логи с паролями/IP в issues и PR.
- **Сетевое подключение.** DeckDeck подключается к вашему Steam Deck напрямую по
  SSH и не использует промежуточных серверов. **Не пробрасывайте SSH-порт 22
  Steam Deck в интернет** (port forwarding на роутере): используйте локальную
  сеть или VPN (например, WireGuard/Tailscale), надёжный пароль или ключи
  Ed25519 и, по возможности, отключите вход по паролю на Deck.
- **Анонимная статистика (включена по умолчанию).** Сбор нужен **только для
  статистики скачиваний и установок** (сколько раз скачали/обновили и сколько
  установок активно) и отключается галочкой «Отправлять анонимную статистику»
  в окне «Статистика» (ключ `anonymous_stats` в `settings.json`). Раз в сутки
  приложение отправляет на `https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit`
  случайный ID установки (UUID, не связан с железом), версию DeckDeck, ОС, язык
  интерфейса и событие `start`. Сервер сразу заменяет ID на HMAC-SHA256 с
  секретом и хранит только псевдоним, версию, язык, ОС, событие и страну
  (геолокация Cloudflare); IP-адреса, имена, пути, список игр, данные Steam и
  пароли не сохраняются. Локальный счётчик использования
  (`%APPDATA%\SteamDeckManager\usage_stats.json`: запуски, время, подключения,
  открытые разделы) никуда не отправляется.
- **Остальные сетевые запросы** идут только к вашему Steam Deck и к сервисам,
  которые вы открываете сами: GitHub API (обновления, релизы, статистика
  скачиваний, GE-Proton), SteamGridDB (обложки, с вашим API-ключом), Nexus Mods,
  Thunderstore, Deck Verified/ShareDeck и магазин Steam.
- **Плагины выполняются без песочницы.** Действия `deck_command` идут на Deck
  от пользователя `deck`, `pc_command` — на ПК от вашей учётной записи; плагин
  не получает пароли и ключи DeckDeck. Новые и импортированные плагины выключены
  до включения, при включении показываются их команды. Импорт `.deckplugin` /
  `plugin.json` проверяет манифест, пути и лимиты до записи (без вложенных
  архивов, символических ссылок и обхода путей), но не делает чужой плагин
  безопасным — включайте только те, которым доверяете.
- Внешние сервисы (SteamGridDB, Thunderstore, Nexus Mods, Cloudflare, GitHub и
  др.) и сама SteamOS не входят в область действия этой политики.

---

## English (summary)

**Supported versions:** 4.6.x only; older versions are unsupported — please update.

**Reporting a vulnerability:** do **not** open a public issue. Use the private
GitHub Security Advisory form:
<https://github.com/FunnyRain/DeckDeck/security/advisories/new>. Include the
DeckDeck and SteamOS versions, environment, reproduction steps, impact and,
if possible, a minimal PoC without real passwords, keys or IP addresses.

**Security model:** profile passwords are encrypted with Windows DPAPI and kept
locally in `%APPDATA%\SteamDeckManager\`; nothing sensitive is stored in the
repository. App-generated SSH keys stay local in `%APPDATA%\SteamDeckManager\keys\`.
DeckDeck talks to your Steam Deck directly over SSH — **never expose the Deck's
SSH port 22 to the internet**; use a LAN or a VPN, strong credentials/keys and
disable password authentication on the Deck where possible.

**Plugins run without a sandbox:** `deck_command` runs on the Deck as `deck`,
`pc_command` on the PC as your user; a plugin never receives DeckDeck passwords
or keys. New and imported plugins stay disabled until enabled, and enabling shows
their commands. `.deckplugin` / `plugin.json` import validates the manifest, paths
and limits before writing (no nested archives, symlinks or path traversal), but it
does not make a third-party plugin safe — enable only plugins you trust.

**Anonymous statistics (enabled by default):** used **only for download and
install statistics**; can be disabled with the "Send anonymous statistics"
checkbox in the Statistics window. Once a day the app sends a random install ID,
DeckDeck version, OS, UI language and the `start` event to
`https://deckdeck-stats.funnyrain-deckdeck.workers.dev/hit`. The server replaces
the ID with an HMAC-SHA256 pseudonym and stores only that pseudonym, version,
language, OS, event and country (Cloudflare geolocation); IP addresses, names,
paths, game libraries, Steam data and passwords are never stored. The local
usage counter (`usage_stats.json`) stays on your PC and is never uploaded.

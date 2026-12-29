# Политика безопасности / Security Policy

## Поддерживаемые версии

| Версия | Поддерживается |
| ------ | -------------- |
| 4.3.x  | Да             |
| < 4.3  | Нет (рекомендуется обновиться до 4.3.x) |

Обновления безопасности выпускаются только для актуальной ветки 4.3.x.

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
- **Телеметрия отсутствует.** Приложение не собирает и не отправляет телеметрию,
  аналитику или статистику использования. Сетевые запросы выполняются только к
  вашему Steam Deck и к внешним каталогам, которые вы открываете сами
  (SteamGridDB, Thunderstore и т. п.).
- Внешние сервисы (SteamGridDB, Thunderstore, Nexus Mods и др.) и сама SteamOS
  не входят в область действия этой политики.

---

## English (summary)

**Supported versions:** 4.3.x only; older versions are unsupported — please update.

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
disable password authentication on the Deck where possible. The app collects
**no telemetry** and sends no analytics.

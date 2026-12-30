**<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский** | [<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English](README_EN.md)

<div align="center">
  <img src="docs/assets/banner.png" alt="DeckDeck — Steam Deck Manager" width="100%">
</div>

<div align="center">

# DeckDeck — Steam Deck Manager

**Управление Steam Deck по SSH с Windows: живой экран и геймпад, файлы, игры и обложки, моды, сохранения, FPS-метр и пресеты настроек — в одном тёмном приложении.**

[![Release](https://img.shields.io/github/v/release/FunnyRain/DeckDeck?style=for-the-badge&label=release&color=3B82F6)](https://github.com/FunnyRain/DeckDeck/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/FunnyRain/DeckDeck/total?style=for-the-badge&color=22D3EE)](https://github.com/FunnyRain/DeckDeck/releases)
[![License](https://img.shields.io/badge/license-MIT-8B5CF6?style=for-the-badge)](LICENSE)
[![Users](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FFunnyRain%2FDeckDeck%2Fmain%2Fdocs%2Fstats.json&query=%24.stats.total_users&label=users&style=for-the-badge&color=8B5CF6&logo=cloudflare&logoColor=white)](https://funnyrain.github.io/DeckDeck/)
[![Website](https://img.shields.io/badge/website-GitHub%20Pages-22D3EE?style=for-the-badge&logo=githubpages&logoColor=white)](https://funnyrain.github.io/DeckDeck/)

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-3B82F6?style=for-the-badge&logo=windows11&logoColor=white)](#)
[![Python](https://img.shields.io/badge/python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-6.7%2B-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://pypi.org/project/PySide6-Essentials/)

[Возможности](#возможности) · [Установка](#установка-за-минуту) · [Руководство](docs/ru/guide.md) · [Скриншоты](docs/ru/screenshots.md) · [FAQ](docs/ru/faq.md) · [Разработка](docs/ru/development.md) · [История версий](docs/ru/changelog.md) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)

</div>

---

## Что такое DeckDeck?

**DeckDeck (Steam Deck Manager)** — открытое Windows-приложение для управления Steam Deck по SSH. Оно закрывает всю рутину владельца Deck: передача файлов, живой экран и управление с ПК, установка игр и модов, обложки Non-Steam, бэкап сохранений, перенос игр на microSD, GE-Proton, FPS-метр и пресеты настроек. Тёмный интерфейс на PySide6, сеть и передачи — на Paramiko.

- 🖥️ **Живой экран Deck на ПК** — поток кадров, мышь и клавиатура в Desktop Mode, виртуальный геймпад в Gaming Mode.
- 🎮 **Игры и обложки** — установленные игры Steam и Non-Steam, установка на Deck, обложки Steam CDN и SteamGridDB.
- 🧩 **Моды без лишних движений** — Nexus Mods и Thunderstore, автоопределение папки, предпросмотр, бэкап и откат.
- 💾 **Сохранения и накопители** — zip-бэкапы сохранений, microSD, перенос игр, GE-Proton с проверкой SHA-512.
- 📈 **FPS и настройки** — FPS-метр из gamescope, отчёты Deck Verified и ShareDeck, пресеты настроек UE.
- 🔒 **Приватность** — всё локально и по SSH: пароли профилей под Windows DPAPI; анонимная статистика (случайный ID, версия, ОС, язык — раз в день) нужна только для подсчёта скачиваний и установок и отключается одной галочкой.

> **Что нового в 4.6.0:** **хаб «Инструменты»** (13-я страница, 19 инструментов) — **Доктор Deck**, **журнал системы**, **системные настройки Deck**, **родительский контроль** (PIN, лимиты, время тишины), **автоматизации «триггер → действие»**, **трекер прохождения**, **игровая статистика** и **профили Steam**, **калькулятор автономности**, **пульт и медиа**, **общий буфер обмена**, **Bluetooth**, **данные зарядки**, **тест скорости интернета и Steam CDN**, **синхронизация папок ПК ↔ Deck**, **диагностика контроллера и экрана**, **дерево процессов**, **плагины**, **макросы геймпада**, **справочник**, **отчёт о проблеме**, **настройки интерфейса**, **виджет на рабочий стол** и **Discord Rich Presence**; в деталях игры — **HowLongToBeat**, **прогноз места при удалении** и **гостевой PIN для Web UI**. Подробнее — в [истории версий](docs/ru/changelog.md#460) и [возможностях](docs/ru/features.md).

---

## Возможности

<table>
<tr>
<td width="50%" valign="top">
<b>🖥️ <a href="docs/ru/features.md#экран-и-удалённое-управление">Экран и управление</a></b><br>
Живой экран Deck на ПК, мышь и клавиатура в Desktop Mode, виртуальный геймпад (uinput) в Gaming Mode.
</td>
<td width="50%" valign="top">
<b>🎮 <a href="docs/ru/features.md#игры-установка-на-deck-и-обложки-non-steam">Игры и обложки</a></b><br>
Игры Steam и Non-Steam, установка на Deck по AppID или ссылке, обложки Steam CDN и SteamGridDB.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🧩 <a href="docs/ru/features.md#моды-nexus-mods-и-thunderstore">Моды (Nexus + Thunderstore)</a></b><br>
Каталоги без API-ключа, авто-выбор источника и папки, безопасная установка с бэкапом и откатом, BepInEx.
</td>
<td width="50%" valign="top">
<b>💾 <a href="docs/ru/features.md#сохранения">Сохранения, microSD, Proton</a></b><br>
Бэкап и восстановление сохранений, съёмные носители и перенос игр, официальный Proton и GE-Proton.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>📈 <a href="docs/ru/features.md#fps-метр-и-настройки-fps">FPS-метр и пресеты</a></b><br>
FPS из gamescope, отчёты Deck Verified и ShareDeck, пресеты настроек Unreal Engine с окном «Что изменится».
</td>
<td width="50%" valign="top">
<b>🛠️ <a href="docs/ru/features.md#обслуживание-health-check">Диагностика и обслуживание</a></b><br>
Мониторинг, карта диска, процессы, сеть, health-check 0–100 и быстрые действия обслуживания.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🌐 <a href="docs/ru/features.md#веб-интерфейс-управление-deck-с-телефона">Веб-интерфейс с телефона</a></b><br>
Встроенный сервер с PIN и QR-кодом: экран Deck, файлы, команды и питание прямо с телефона в домашней сети.
</td>
<td width="50%" valign="top">
<b>🌍 <a href="docs/ru/features.md#интерфейс-русский-и-английский">Русский и английский</a></b><br>
Полная локализация интерфейса RU/EN, переключатель языка EN/RU в футере и перезапуск приложения.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🚀 <a href="docs/ru/features.md#автообновление">Автообновление</a></b><br>
Проверка нового релиза при запуске, кнопка «Обновление X.Y.Z», загрузка установщика с проверкой SHA-256.
</td>
<td width="50%" valign="top">
<b>🧭 <a href="docs/ru/features.md#мастер-первого-запуска">Мастер первого запуска</a></b><br>
4 шага настройки: знакомство, SSH на Deck, подключение с проверкой и готовность к работе.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>📊 <a href="docs/ru/features.md#статистика-deckdeck">Статистика DeckDeck</a></b><br>
Окно «Статистика» с локальной активностью и галочкой анонимного сбора; сбор нужен только для подсчёта скачиваний и установок.
</td>
<td width="50%" valign="top">
<b>🌐 <a href="https://funnyrain.github.io/DeckDeck/">Сайт и дашборд</a></b><br>
Живой дашборд на GitHub Pages (график по дням, страны, версии, ОС, языки) и <a href="https://funnyrain.github.io/DeckDeck/releases.html">страница релизов</a> с changelog.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<b>🧰 <a href="docs/ru/features.md#центр-инструменты-460">Хаб «Инструменты»</a></b><br>
19 инструментов: Доктор Deck, журнал, настройки Deck, родительский контроль, автоматизации, трекер, пульт, синхронизация папок, диагностика контроллера, дерево процессов, плагины, макросы, справочник.
</td>
<td width="50%" valign="top">
<b>🔌 <a href="docs/ru/features.md#интеграции-и-интерфейс-460">Интеграции и интерфейс</a></b><br>
Настройки интерфейса, виджет на рабочий стол, Discord Rich Presence, HowLongToBeat и прогноз удаления в деталях игры, гостевой PIN в Web UI.
</td>
</tr>
</table>

Полный обзор всех модулей — на странице **[Возможности](docs/ru/features.md)**.

---

## Установка за минуту

1. Скачайте на странице **[Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)** установщик **`DeckDeck-Setup-4.6.0.exe`** или portable-файл **`SteamDeckManager.exe`** (работает без установки).
2. Запустите файл — **Python на ПК не нужен**. Установщик предложит папку и ярлык; portable готов к работе сразу.
3. При первом запуске **мастер настройки** за 4 шага поможет включить SSH на Deck и проверить подключение. Дальше приложение само проверит наличие новых версий (кнопка **«Обновление X.Y.Z»** в футере) и предложит установить обновление с проверкой SHA-256.
4. Включите SSH на Deck ([инструкция](docs/ru/installation.md#включение-ssh-на-steam-deck)), введите пароль `deck` в DeckDeck и нажмите «Подключиться».

> ⚠️ **SmartScreen:** exe не подписан цифровым сертификатом — при первом запуске нажмите **«Подробнее» → «Выполнить в любом случае»**. Скачивайте файлы только со страницы [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest).

Подробнее: [Установка](docs/ru/installation.md) · [Первый запуск](docs/ru/installation.md#первый-запуск-и-подключение) · [Обновление](docs/ru/installation.md#обновление) · [Сборка из исходников](docs/ru/installation.md#способ-3--из-исходников).

---

## Скриншоты

![Превью DeckDeck: игры, FPS-метр и «FPS и настройки»](docs/assets/preview.png)

<table>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/22-screen-gamepad.png" alt="Экран и виртуальный геймпад" width="100%"><br><sub><b>Экран</b> — живой экран Deck и виртуальный геймпад</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/25-mods-catalog.png" alt="Каталог модов Nexus Mods" width="100%"><br><sub><b>Моды</b> — каталог Nexus Mods без API-ключа</sub></td>
</tr>
</table>

Все **53 скриншота** — в [галерее](docs/ru/screenshots.md).

---

## Быстрый старт

При первом запуске **мастер настройки** сам подскажет шаги: включение SSH, параметры подключения и проверку связи с Deck (повторно открыть его можно кнопкой «Мастер настройки» на странице «Подключение»).

1. **SSH на Deck:** режим рабочего стола → Konsole → `passwd` (если пароль ещё не задан) → `sudo systemctl enable --now sshd` (в актуальных версиях SteamOS SSH уже включён).
2. **Адрес:** узнайте IP Deck (`ip -4 addr show` или Настройки Steam → Интернет) и укажите его в поле «Хост» — `steamdeck.local` на Windows может резолвиться около 14 секунд.
3. **Подключение:** введите пароль `deck`, при желании включите «Сохранить пароль» (шифрование Windows DPAPI) и нажмите «Подключиться».
4. **Дальше:** «Экран» — живой экран и управление, «Игры» — библиотека, обложки и установка на Deck, «Моды» и «Сохранения» — в деталях игры, «Мониторинг» — FPS-метр.

Пошаговые сценарии — в **[Руководстве пользователя](docs/ru/guide.md)**.

---

## Документация

| Раздел | О чём |
| --- | --- |
| **[Возможности](docs/ru/features.md)** | Подробно все модули: подключение, экран, файлы, команды, игры, моды, сохранения, Proton, FPS, пресеты, диск, мониторинг, обслуживание |
| **[Установка](docs/ru/installation.md)** | Требования, установщик, portable, исходники, включение SSH на Deck, первый запуск, обновление |
| **[Руководство пользователя](docs/ru/guide.md)** | 12 страниц приложения, моды, сохранения, microSD, GE-Proton, FPS-метр, пресеты, горячие советы |
| **[Галерея скриншотов](docs/ru/screenshots.md)** | Все 53 скриншота по темам |
| **[FAQ и решение проблем](docs/ru/faq.md)** | Частые вопросы, ошибки подключения, ограничения |
| **[Разработка](docs/ru/development.md)** | Стек, структура проекта, тесты, сборка exe и установщика, CI/CD, архитектура |
| **[История версий](docs/ru/changelog.md)** | Что нового в 4.6.0 и предыдущих версиях |
| **[Сайт и дашборд](https://funnyrain.github.io/DeckDeck/)** | Живая статистика проекта: пользователи, DAU/MAU, скачивания, график активности, страны, версии и ОС |
| **[Релизы и changelog](https://funnyrain.github.io/DeckDeck/releases.html)** | История скачиваний по релизам и ассетам, changelog (EN/RU) |

Дополнительно: [CONTRIBUTORS.md](CONTRIBUTORS.md) · [CHANGELOG.md](CHANGELOG.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) · [LICENSE](LICENSE).

---

## Безопасность и приватность

- **Пароли профилей** шифруются средствами Windows DPAPI и расшифровываются только под вашей учётной записью Windows; открытым текстом не хранятся.
- **Весь трафик** (команды, SFTP, экран, скриншоты) идёт по SSH. **Анонимная статистика** (включена по умолчанию) нужна **только для статистики скачиваний и установок**: раз в сутки приложение отправляет случайный ID установки (не связан с железом), версию DeckDeck, ОС, язык интерфейса и событие `start`; сервер сразу заменяет ID на HMAC-SHA256-псевдоним и не хранит IP, имена, пути, список игр, данные Steam и пароли. Отключается галочкой «Отправлять анонимную статистику» в окне «Статистика»; локальная статистика (`usage_stats.json`) никуда не отправляется. Подробности — в [SECURITY.md](SECURITY.md) и [stats/worker/README.md](stats/worker/README.md). Профили, настройки, история FPS и бэкапы сохранений хранятся локально.
- **Веб-интерфейс для телефона** — доступ по 6-значному PIN и сессионной cookie (`HttpOnly; SameSite=Strict`), POST-запросы защищены CSRF-заголовком, есть ограничение попыток входа, а файловые операции разрешены только внутри `/home/deck`. Сервер работает по HTTP без TLS и рассчитан на доверенную домашнюю сеть: не пробрасывайте его порт в интернет (для удалённого доступа — только VPN/туннель).
- **Только доверенная сеть:** приложение использует `paramiko.AutoAddPolicy` (ключ хоста принимается при первом подключении) — не пробрасывайте SSH-порт Deck в интернет.
- Подробнее — в [SECURITY.md](SECURITY.md); где лежат данные — в [руководстве](docs/ru/guide.md#где-хранятся-данные).

---

## Разработка и вклад

DeckDeck написан на **Python 3.11** (+ Paramiko, PySide6-Essentials): ядро `steamdeck_manager/core/` не зависит от GUI и покрыто **1914 unit-тестами** без сети, интерфейс — `steamdeck_manager/gui/`, локализация — `assets/locales/` и `steamdeck_manager/i18n.py`, облачная статистика — воркер `stats/worker/`, сайт и дашборд — в `docs/` (GitHub Pages), сборка — `build_exe.bat` и `build_installer.bat`, CI/CD — GitHub Actions.

- [Разработка](docs/ru/development.md) — структура, тесты, сборка, релизы, архитектура
- [CONTRIBUTING.md](CONTRIBUTING.md) — правила и стиль кода
- [Issues](https://github.com/FunnyRain/DeckDeck/issues) — сообщения об ошибках и идеи (шаблоны уже готовы)

---

## Авторы

- **[FunnyRain](https://github.com/FunnyRain)** — автор идеи, разработка, тестирование на реальном Steam Deck, релизы и поддержка.
- **🤖 DeepSeek V4.1 Flash ([OpenCode](https://opencode.ai))** — ИИ-ассистент и соавтор разработки: код ядра и интерфейса, тесты, установщик, документация RU/EN и релиз-инженерия.

Полный список — в [CONTRIBUTORS.md](CONTRIBUTORS.md).

---

<div align="center">

**DeckDeck** — Steam Deck Manager · © [FunnyRain](https://github.com/FunnyRain) · лицензия [MIT](LICENSE)

[Репозиторий](https://github.com/FunnyRain/DeckDeck) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) · [Issues](https://github.com/FunnyRain/DeckDeck/issues) · [<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English](README_EN.md)

Если проект полезен — поставьте ⭐ репозиторию!

</div>

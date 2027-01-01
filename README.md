**<img src="docs/assets/flag-ru.png" width="20" height="20" alt="Русский" align="absmiddle"> Русский** | [<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English](README_EN.md)

<div align="center">
  <img src="docs/assets/banner.png" alt="DeckDeck — Steam Deck Manager" width="100%">
</div>

<div align="center">

# DeckDeck — Steam Deck Manager

**Управление Steam Deck по SSH с Windows: живой экран и геймпад, файлы, игры и обложки, моды, сохранения, FPS-метр и пресеты настроек — в одном приложении с шестью темами оформления.**

[![Release](https://img.shields.io/github/v/release/FunnyRain/DeckDeck?style=for-the-badge&label=release&color=3B82F6)](https://github.com/FunnyRain/DeckDeck/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/FunnyRain/DeckDeck/total?style=for-the-badge&color=22D3EE)](https://github.com/FunnyRain/DeckDeck/releases)
[![License](https://img.shields.io/badge/license-MIT-8B5CF6?style=for-the-badge)](LICENSE)
[![Users](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FFunnyRain%2FDeckDeck%2Fmain%2Fdocs%2Fstats.json&query=%24.stats.total_users&label=users&style=for-the-badge&color=8B5CF6&logo=cloudflare&logoColor=white)](https://funnyrain.github.io/DeckDeck/)
[![Website](https://img.shields.io/badge/website-GitHub%20Pages-22D3EE?style=for-the-badge&logo=githubpages&logoColor=white)](https://funnyrain.github.io/DeckDeck/)

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011-3B82F6?style=for-the-badge&logo=windows11&logoColor=white)](#)
[![Python](https://img.shields.io/badge/python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-6.7%2B-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://pypi.org/project/PySide6-Essentials/)

[Возможности](#возможности) · [Что нового](#что-нового-в-461) · [Установка](#установка-за-минуту) · [Скриншоты](#скриншоты) · [Документация](#документация) · [Руководство](docs/ru/guide.md) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest)

</div>

## Что такое DeckDeck?

**DeckDeck (Steam Deck Manager)** — открытое Windows-приложение для управления Steam Deck по SSH из одного окна: 13 страниц — от живого экрана и файлов до модов, сохранений, FPS-метра и плагинов. Python на ПК не нужен.

- 🖥️ **Живой экран** Deck и управление с ПК
- 🎮 **Игры:** библиотека, установка на Deck, обложки и статистика Steam
- 🧩 **Моды:** Nexus Mods и Thunderstore с бэкапом и откатом
- 💾 **Сохранения и накопители:** бэкапы, microSD, перенос игр, GE-Proton
- 📈 **FPS-метр**, отчёты сообщества и пресеты настроек
- 🎨 **Шесть тем** и акценты, живой предпросмотр и масштаб интерфейса
- 🧰 **Плагины:** конструктор без кода, обмен файлом `.deckplugin`, импорт и удаление
- 🌐 **Web UI** с телефона, Discord Rich Presence и RU/EN

## Что нового в 4.6.1

- **Редизайн интерфейса.** «Инструменты» стали компактным хабом: плитки «Расширения» (Плагины DeckDeck, Макросы геймпада) и «Справка» (Справочник по Deck, Сообщить о проблеме), карточка «Где что теперь» и панель «Интеграции». Остальные инструменты переехали на страницы своей категории: «Автономность…», «Настройки Deck…», «Контроллер и экран» и Bluetooth — в **«Устройство»**; «Доктор Deck…», «Журнал…», «Родительский контроль…» и «Инструменты Deck…» — в шапку **«Обслуживания»**; трекер и «Профили Steam…» — в **«Игры»**; «Пары папок…» — в **«Файлы»**; «Скорость интернета…» — в **«Сеть»**; «Автоматизации…» — в **«Команды»**. Детали игры стали компактнее, а перенос, трекер и удаление собраны в меню **«Ещё ▾»**.
- **Оформление:** 6 тем — «Тёмная неоновая», «AMOLED», «Графит · Полночь», «Светлая», «Ретро-терминал» и «Высокая контрастность» — и 4 акцента у основных тем; все сочетания проходят WCAG AA. Переключение — в меню футера **«⋯ → Тема»** или в окне **«Оформление и интерфейс…»** (`Ctrl+,`) с живым предпросмотром.
- **Плагины:** конструктор без кода (блоки действий, готовые шаблоны, предпросмотр карточки и JSON, проверки), обмен файлом **`.deckplugin`**, импорт с проверкой до записи и выбором «Заменить / Установить как …», удаление с подтверждением. Новые и импортированные плагины выключены до включения; «Пустой шаблон для разработчиков…» остался в меню «⋯».
- **«Игры → Статистика»:** карточка профиля Steam (аватар-инициалы, ник, `@логин · AccountID`, SteamID64 с копированием), плитки метрик и топ-50 игр с полосами; «Профили Steam…» — в шапке панели.
- **«Процессы»:** дерево процессов по умолчанию, числа в заголовке выровнены вправо, мягкие цвета для опасных процессов, индикатор «скрыто N потоков ядра» и кнопки **«Завершить»** / **«Завершить принудительно»**.
- **Discord Rich Presence включён по умолчанию:** DeckDeck использует встроенное приложение Discord, его Application ID скрыт — в «Интеграциях» только галочка. Запустите DeckDeck при открытом Discord: статус покажет **«Играет в &lt;игра&gt;»** с обложкой игры и кнопкой **«Установить DeckDeck»**.
- **FPS-метр:** проверка `stats.pipe` занимает ~0,2 с вместо ~18 с — метр работает прямо во время игры.
- **Из 4.6.0:** хаб «Инструменты» (13-я страница), подробнее — в [истории версий](docs/ru/changelog.md#460).

## Возможности

<table>
<tr>
<td width="50%" valign="top"><b>🖥️ <a href="docs/ru/features.md#экран-и-удалённое-управление">Экран и управление</a></b><br>Живой экран Deck на ПК, мышь и клавиатура в Desktop Mode, виртуальный геймпад в Gaming Mode, «Пульт Deck…».</td>
<td width="50%" valign="top"><b>🎮 <a href="docs/ru/features.md#игры-установка-на-deck-и-обложки-non-steam">Игры, обложки и статистика</a></b><br>Игры Steam и Non-Steam, установка на Deck, вкладка «Статистика» с профилем Steam, обложки Steam CDN и SteamGridDB.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>🧩 <a href="docs/ru/features.md#моды-nexus-mods-и-thunderstore">Моды: Nexus и Thunderstore</a></b><br>Каталоги без API-ключа, авто-выбор источника и папки, предпросмотр, бэкап и откат.</td>
<td width="50%" valign="top"><b>💾 <a href="docs/ru/features.md#сохранения">Сохранения и накопители</a></b><br>Zip-бэкапы сохранений, microSD, перенос игр, Proton и GE-Proton с проверкой SHA-512.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>📈 <a href="docs/ru/features.md#fps-метр-и-настройки-fps">FPS-метр и пресеты</a></b><br>FPS из gamescope, отчёты Deck Verified, ShareDeck, SteamDeckHQ и SteamFPS, пресеты настроек с окном «Что изменится».</td>
<td width="50%" valign="top"><b>🩺 <a href="docs/ru/features.md#обслуживание-health-check">Диагностика и обслуживание</a></b><br>Мониторинг, карта диска, процессы, сеть, health-check 0–100, «Доктор Deck» и быстрые действия.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>🧰 <a href="docs/ru/features.md#центр-инструменты-461">Хаб «Инструменты»</a></b><br>Плагины с конструктором и обменом <code>.deckplugin</code>, макросы геймпада, справочник по Deck и «Сообщить о проблеме»; остальные инструменты — на своих страницах.</td>
<td width="50%" valign="top"><b>🌐 <a href="docs/ru/features.md#веб-интерфейс-управление-deck-с-телефона">Веб-интерфейс с телефона</a></b><br>PIN и гостевой PIN (только просмотр), QR-код: экран Deck, файлы, команды и питание с телефона в домашней сети.</td>
</tr>
<tr>
<td width="50%" valign="top"><b>🎨 <a href="docs/ru/features.md#интеграции-и-интерфейс-461">Оформление, интеграции и интерфейс</a></b><br>6 тем и акценты, живой предпросмотр, Discord Rich Presence, виджет на рабочий стол, HowLongToBeat и прогноз удаления, RU/EN.</td>
<td width="50%" valign="top"><b>🚀 <a href="docs/ru/features.md#автообновление">Автообновление</a></b><br>Проверка нового релиза при запуске и в фоне, кнопка «Обновление X.Y.Z», установка с проверкой SHA-256.</td>
</tr>
</table>

Полный обзор модулей — на странице **[Возможности](docs/ru/features.md)**.

## Установка за минуту

1. Скачайте **`DeckDeck-Setup-4.6.1.exe`** или portable **`SteamDeckManager.exe`** со страницы [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest).
2. Запустите файл — **Python на ПК не нужен**: установщик создаст ярлык, portable работает без установки.
3. Пройдите **мастер настройки** (4 шага): включение SSH на Deck, адрес, проверка подключения.
4. Введите пароль `deck` и нажмите «Подключиться». Новые версии приложение находит само — кнопка «Обновление X.Y.Z» появится в футере.

⚠️ **SmartScreen:** установщик не подписан — при первом запуске нажмите **«Подробнее» → «Выполнить в любом случае»**. Скачивайте файлы только со страницы [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest).

Подробнее: [Установка](docs/ru/installation.md) · [Включение SSH на Deck](docs/ru/installation.md#включение-ssh-на-steam-deck) · [Первый запуск](docs/ru/installation.md#первый-запуск-и-подключение) · [Сборка из исходников](docs/ru/installation.md#способ-3--из-исходников).

## Скриншоты

![DeckDeck — обзор интерфейса](docs/assets/preview.png)

<table>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/04-games.png" alt="Игры: библиотека с обложками, компактные детали и меню «Ещё»" width="100%"><br><sub><b>Игры</b> — библиотека с обложками, компактные детали и меню «Ещё ▾»</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/13-tools.png" alt="Инструменты: компактный хаб расширений, справки и интеграций" width="100%"><br><sub><b>Инструменты</b> — компактный хаб: расширения, справка, «Где что теперь» и интеграции</sub></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/23-preferences.png" alt="Оформление и интерфейс: 6 тем, акценты, масштаб и живой предпросмотр" width="100%"><br><sub><b>Оформление и интерфейс</b> — 6 тем, акценты, масштаб и живой предпросмотр</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/26-theme-light.png" alt="Светлая тема на странице «Игры»" width="100%"><br><sub><b>Светлая тема</b> — тот же интерфейс днём, без перезапуска</sub></td>
</tr>
<tr>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/22-plugins.png" alt="Плагины DeckDeck: карточки, создание, импорт и шаринг" width="100%"><br><sub><b>Плагины DeckDeck</b> — карточки, «Создать плагин», «Импортировать…» и «Поделиться…»</sub></td>
<td width="50%" align="center" valign="top"><img src="docs/screenshots/29-constructor-filled.png" alt="Конструктор плагинов: блоки действий, предпросмотр карточки и проверки" width="100%"><br><sub><b>Конструктор плагинов</b> — блоки действий, предпросмотр и проверки без кода и JSON</sub></td>
</tr>
</table>

Все 34 снимка — в [галерее](docs/ru/screenshots.md).

## Документация

| Раздел | О чём |
| --- | --- |
| **[Возможности](docs/ru/features.md)** | Все модули и 13 страниц приложения |
| **[Плагины](docs/ru/plugins.md)** | `plugin.json`, три типа действий, конструктор, `.deckplugin`, импорт и удаление, примеры из `examples/plugins` |
| **[Установка](docs/ru/installation.md)** | Установщик, portable, сборка из исходников, SSH на Deck, обновление |
| **[Руководство пользователя](docs/ru/guide.md)** | Пошаговые сценарии: подключение, моды, сохранения, microSD, FPS-метр, пресеты, темы, плагины |
| **[Галерея скриншотов](docs/ru/screenshots.md)** | Все экраны, диалоги, темы и плагины DeckDeck |
| **[FAQ](docs/ru/faq.md)** | Частые вопросы, ошибки подключения, ограничения |
| **[Разработка](docs/ru/development.md)** | Стек, структура, тесты, сборка exe и установщика, CI/CD |
| **[История версий](docs/ru/changelog.md)** | Что нового в 4.6.1 и прошлых версиях |
| **[Сайт и дашборд](https://funnyrain.github.io/DeckDeck/)** | Живая статистика проекта и [релизы с changelog](https://funnyrain.github.io/DeckDeck/releases.html) |

## Безопасность и приватность

- **Пароли и данные.** Пароли профилей шифруются Windows DPAPI и расшифровываются только под вашей учётной записью; профили, настройки, история FPS и бэкапы сохранений хранятся локально.
- **Анонимная статистика** (включена по умолчанию) нужна **только для подсчёта скачиваний и установок**: раз в сутки уходят случайный ID установки, версия, ОС, язык и событие `start` — без имён, путей, списка игр, данных Steam и IP. Отключается галочкой в окне [«Статистика»](docs/ru/features.md#статистика-deckdeck).
- **Плагины — без песочницы:** на Deck команды выполняются по SSH от пользователя `deck`, на ПК — в `cmd.exe` от вашей учётной записи. Новые и импортированные плагины выключены до подтверждения, команды и ссылки видны в окне до установки и запуска — включайте только те, которые понимаете.
- **Web UI** — вход по 6-значному PIN (гостевой PIN — только просмотр), cookie `HttpOnly; SameSite=Strict`, CSRF-заголовок и лимит попыток; файлы — только в `/home/deck`. Сервер работает по HTTP в домашней сети: не пробрасывайте его порт в интернет.
- **Только доверенная сеть:** весь трафик идёт по SSH, а ключ хоста принимается при первом подключении (`AutoAddPolicy`) — не открывайте SSH-порт Deck в интернет. Подробнее — в [SECURITY.md](SECURITY.md); где хранятся данные — в [руководстве](docs/ru/guide.md#где-хранятся-данные).

## Разработка

**Python 3.11** (+ Paramiko, PySide6-Essentials). Ядро `steamdeck_manager/core/` не зависит от GUI и покрыто **2069 unit-тестами** (1 пропущен); интерфейс — в `steamdeck_manager/gui/`, сборка — `build_exe.bat` и `build_installer.bat`, CI/CD — GitHub Actions.

[Разработка](docs/ru/development.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [Issues](https://github.com/FunnyRain/DeckDeck/issues)

## Авторы

- **[FunnyRain](https://github.com/FunnyRain)** — автор идеи, разработка, тестирование на реальном Steam Deck, релизы и поддержка.
- **🤖 DeepSeek V4.1 Flash ([OpenCode](https://opencode.ai))** — ИИ-ассистент и соавтор: код ядра и интерфейса, тесты, установщик, документация RU/EN, релиз-инженерия.

Полный список — в [CONTRIBUTORS.md](CONTRIBUTORS.md).

<div align="center">

**DeckDeck** — Steam Deck Manager · © [FunnyRain](https://github.com/FunnyRain) · лицензия [MIT](LICENSE)

[Репозиторий](https://github.com/FunnyRain/DeckDeck) · [Releases](https://github.com/FunnyRain/DeckDeck/releases/latest) · [Issues](https://github.com/FunnyRain/DeckDeck/issues) · [<img src="docs/assets/flag-gb.png" width="20" height="20" alt="English" align="absmiddle"> English](README_EN.md)

Если проект полезен — поставьте ⭐ репозиторию!

</div>

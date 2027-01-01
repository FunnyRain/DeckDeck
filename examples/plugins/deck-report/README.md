# deck-report — справка о Steam Deck

Пример полезного плагина с командами на Deck и ссылкой:

- **Сводка о Deck** — `uname`, `uptime`, заряд батареи (`/sys/class/power_supply/BAT1`) и свободное место в `/home`;
- **Температуры и вентилятор** — обходит `/sys/class/hwmon/hwmon*` и печатает температуры и обороты вентилятора;
- **Открыть страницу Steam Deck** — ссылка `https://store.steampowered.com/steamdeck` (работает и без Deck).

Команды на Deck идут по SSH от пользователя `deck` без интерактивного `sudo` и TTY (таймаут 30 с) — только штатные `sh`-утилиты и `sysfs`.

## Как проверить

1. Скопируйте папку `deck-report` в `%APPDATA%\SteamDeckManager\plugins\`.
2. Откройте **Инструменты → Плагины DeckDeck** и нажмите **«Обновить»**.
3. Включите чекбокс «Включён» (для команд нужно подключение к Deck) и нажмите «Сводка о Deck» — вывод появится в «Результате выполнения».

Подробнее — [docs/ru/plugins.md](../../../docs/ru/plugins.md) (EN: [docs/en/plugins.md](../../../docs/en/plugins.md)).

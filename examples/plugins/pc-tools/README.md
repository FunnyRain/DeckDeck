# pc-tools — команды на стороне ПК

Пример плагина, которому не нужен Deck (`needs_connection: false` у всех действий):

- **Открыть папку сохранений** — `cmd /c start "" "%USERPROFILE%\Documents\SteamDeckManager\Saves"`;
- **Открыть папку плагинов** — `cmd /c start "" "%APPDATA%\SteamDeckManager\plugins"`;
- **Показать пути Windows** — печатает `USERPROFILE`, `APPDATA` и `TEMP` в «Результате выполнения».

Команды идут через `cmd.exe` (`shell=True`) без окна консоли, таймаут 30 с. Графические программы запускайте через `cmd /c start "" "путь_или_программа"`, иначе команда завершится по таймауту.

## Как проверить

1. Скопируйте папку `pc-tools` в `%APPDATA%\SteamDeckManager\plugins\`.
2. Откройте **Инструменты → Плагины DeckDeck** и нажмите **«Обновить»**.
3. Включите чекбокс «Включён» и нажмите «Показать пути Windows» — вывод появится в «Результате выполнения». Кнопки работают и без подключения к Deck.

Подробнее — [docs/ru/plugins.md](../../../docs/ru/plugins.md) (EN: [docs/en/plugins.md](../../../docs/en/plugins.md)).

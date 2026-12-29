"""Запуск Steam Deck Manager из исходников (``python run.py``).

Используется также как точка входа PyInstaller при сборке ``SteamDeckManager.exe``.
"""

if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()

    from steamdeck_manager.gui.app import main

    main()

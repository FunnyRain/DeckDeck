"""Автоматический перевод текста на уровне Qt-виджетов (RU → EN).

Идея: исходный код интерфейса написан по-русски и хранит строки как обычные
литералы. Вместо оборачивания тысяч строк вручную мы перехватываем методы
Qt, через которые текст попадает на экран (``QLabel.setText``,
``QAbstractButton.setText``, ``setToolTip``, ``QComboBox.addItem``,
``QTreeWidgetItem.setText`` и т.п.), и пропускаем текст через
:func:`steamdeck_manager.i18n.tr`. При русском языке ``tr`` возвращает строку
без изменений, при английском — берёт перевод из каталога.

Хуки ставятся один раз при старте приложения (``install_qt_hooks()``) после
создания ``QApplication``. Собственные виджеты с отрисовкой текста через
``QPainter`` (``StatusChip``, ``SidebarButton``, ``SegmentedControl`` и др.)
переводят подписи в ``gui/widgets.py`` явными вызовами ``tr(...)``.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from ..i18n import tr

_installed = False


def _t(value: Any) -> Any:
    return tr(value) if isinstance(value, str) else value


def _t_list(values: Any) -> Any:
    if isinstance(values, (list, tuple)):
        return [_t(v) for v in values]
    return values


def _wrap_method(cls: type, name: str, transform: Callable[[tuple, dict], tuple]) -> None:
    original = getattr(cls, name)

    def wrapper(self, *args, **kwargs):
        args, kwargs = transform(args, kwargs)
        return original(self, *args, **kwargs)

    try:
        wrapper.__name__ = getattr(original, "__name__", name)
        wrapper.__doc__ = getattr(original, "__doc__", None)
        wrapper._deckdeck_original = original  # type: ignore[attr-defined]
        setattr(cls, name, wrapper)
    except Exception:
        # Если конкретный метод заменить не удалось — приложение продолжит
        # работать (строка просто останется на русском).
        pass


def _arg0_text(args: tuple, kwargs: dict) -> tuple:
    if args:
        args = (_t(args[0]),) + tuple(args[1:])
    return args, kwargs


def _arg_index_text(index: int) -> Callable[[tuple, dict], tuple]:
    def transform(args: tuple, kwargs: dict) -> tuple:
        if len(args) > index:
            items = list(args)
            items[index] = _t(items[index])
            return tuple(items), kwargs
        return args, kwargs

    return transform


def _list_text(args: tuple, kwargs: dict) -> tuple:
    if args:
        items = list(args)
        items[0] = _t_list(items[0])
        return tuple(items), kwargs
    return args, kwargs


def _combo_add_item(args: tuple, kwargs: dict) -> tuple:
    # addItem(text), addItem(text, userData), addItem(icon, text[, userData])
    if not args:
        return args, kwargs
    items = list(args)
    if isinstance(items[0], str):
        items[0] = _t(items[0])
    elif len(items) > 1 and isinstance(items[1], str):
        items[1] = _t(items[1])
    return tuple(items), kwargs


def _combo_insert_item(args: tuple, kwargs: dict) -> tuple:
    # insertItem(row, text[, userData]) / insertItem(row, icon, text[, userData])
    items = list(args)
    if len(items) > 1 and isinstance(items[1], str):
        items[1] = _t(items[1])
    elif len(items) > 2 and isinstance(items[2], str):
        items[2] = _t(items[2])
    return tuple(items), kwargs


def _list_add_item(args: tuple, kwargs: dict) -> tuple:
    # addItem(str) / addItem(QListWidgetItem); insertItem(row, str|item)
    items = list(args)
    for i, value in enumerate(items):
        if isinstance(value, str):
            items[i] = _t(value)
            break
    return tuple(items), kwargs


def _menu_add_action(args: tuple, kwargs: dict) -> tuple:
    # addAction(text), addAction(icon, text), addAction(text, ...)
    items = list(args)
    if items and isinstance(items[0], str):
        items[0] = _t(items[0])
    elif len(items) > 1 and isinstance(items[1], str):
        items[1] = _t(items[1])
    if isinstance(kwargs.get("text"), str):
        kwargs = dict(kwargs)
        kwargs["text"] = _t(kwargs["text"])
    return tuple(items), kwargs


def _tab_add(args: tuple, kwargs: dict) -> tuple:
    # addTab(widget, label) / addTab(widget, icon, label)
    items = list(args)
    if len(items) > 2 and isinstance(items[2], str):
        items[2] = _t(items[2])
    elif len(items) > 1 and isinstance(items[1], str):
        items[1] = _t(items[1])
    return tuple(items), kwargs


def _tab_insert(args: tuple, kwargs: dict) -> tuple:
    # insertTab(index, widget, label) / insertTab(index, widget, icon, label)
    items = list(args)
    if len(items) > 3 and isinstance(items[3], str):
        items[3] = _t(items[3])
    elif len(items) > 2 and isinstance(items[2], str):
        items[2] = _t(items[2])
    return tuple(items), kwargs


def _tree_item_text(args: tuple, kwargs: dict) -> tuple:
    # setText(column, text) / setToolTip(column, toolTip)
    items = list(args)
    if len(items) > 1 and isinstance(items[1], str):
        items[1] = _t(items[1])
    return tuple(items), kwargs


def _wrap_file_dialog(name: str, caption_index: int, filter_index: int | None = None) -> None:
    original = getattr(QFileDialog, name)

    def wrapper(*args, **kwargs):
        items = list(args)
        if len(items) > caption_index and isinstance(items[caption_index], str):
            items[caption_index] = _t(items[caption_index])
        if filter_index is not None and len(items) > filter_index and isinstance(items[filter_index], str):
            items[filter_index] = _t(items[filter_index])
        if isinstance(kwargs.get("caption"), str):
            kwargs = dict(kwargs)
            kwargs["caption"] = _t(kwargs["caption"])
        if filter_index is not None and isinstance(kwargs.get("filter"), str):
            kwargs = dict(kwargs)
            kwargs["filter"] = _t(kwargs["filter"])
        return original(*items, **kwargs)

    try:
        setattr(QFileDialog, name, staticmethod(wrapper))
    except Exception:
        pass


def install_qt_hooks() -> None:
    """Установить хуки перевода на методы Qt (идемпотентно)."""
    global _installed
    if _installed:
        return
    _installed = True

    # Текст надписей и кнопок
    _wrap_method(QLabel, "setText", _arg0_text)
    _wrap_method(QAbstractButton, "setText", _arg0_text)
    _wrap_method(QLineEdit, "setPlaceholderText", _arg0_text)
    _wrap_method(QGroupBox, "setTitle", _arg0_text)

    # Подсказки, заголовки окон, accessibility
    for meth in ("setToolTip", "setWindowTitle", "setAccessibleName", "setStatusTip", "setWhatsThis"):
        _wrap_method(QWidget, meth, _arg0_text)

    # Выпадающие списки
    _wrap_method(QComboBox, "addItem", _combo_add_item)
    _wrap_method(QComboBox, "insertItem", _combo_insert_item)
    _wrap_method(QComboBox, "addItems", _list_text)
    _wrap_method(QComboBox, "insertItems", _arg0_text)
    _wrap_method(QComboBox, "setItemText", _tree_item_text)

    # Списки и деревья (таблицы)
    _wrap_method(QListWidget, "addItem", _list_add_item)
    _wrap_method(QListWidget, "insertItem", _list_add_item)
    _wrap_method(QListWidget, "addItems", _list_text)
    _wrap_method(QListWidgetItem, "setText", _arg0_text)
    _wrap_method(QListWidgetItem, "setToolTip", _arg0_text)
    _wrap_method(QTreeWidgetItem, "setText", _tree_item_text)
    _wrap_method(QTreeWidgetItem, "setToolTip", _tree_item_text)
    _wrap_method(QTreeWidget, "setHeaderLabels", _list_text)
    _wrap_method(QTreeWidget, "setHeaderLabel", _arg0_text)

    # Вкладки
    _wrap_method(QTabWidget, "addTab", _tab_add)
    _wrap_method(QTabWidget, "insertTab", _tab_insert)
    _wrap_method(QTabWidget, "setTabText", _tree_item_text)

    # Меню и действия
    _wrap_method(QMenu, "addAction", _menu_add_action)
    _wrap_method(QMenu, "addMenu", _arg0_text)
    _wrap_method(QAction, "setText", _arg0_text)
    _wrap_method(QAction, "setToolTip", _arg0_text)
    _wrap_method(QAction, "setStatusTip", _arg0_text)
    _wrap_method(QAction, "setWhatsThis", _arg0_text)
    _wrap_method(QAction, "setIconText", _arg0_text)

    # Диалоги выбора файлов (подписи и фильтры)
    _wrap_file_dialog("getOpenFileName", 1, 3)
    _wrap_file_dialog("getOpenFileNames", 1, 3)
    _wrap_file_dialog("getSaveFileName", 1, 3)
    _wrap_file_dialog("getExistingDirectory", 1)


def hooks_installed() -> bool:
    """Установлены ли хуки (для тестов/диагностики)."""
    return _installed


__all__ = ["install_qt_hooks", "hooks_installed"]

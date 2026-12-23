# -*- coding: utf-8 -*-
# Режим запуска (legacy-исходники или pip-установка rex.vdl) и стандартные пути.
#
# Два режима работы пакета:
#   legacy - запуск "python vdl.py" из папки исходников: vdllib лежит рядом с
#     vdl.py, технические файлы (last_dir.txt, debug.log, settings.json) и
#     куки - рядом со скриптом, зависимости устанавливает сам vdllib.deps
#     (import_or_update);
#   pip - пакет установлен командой "pip install rex.vdl": зависимости и
#     обновления обеспечивает pip (ветка автоустановки deps не запускается),
#     технические файлы - в папке настроек (писать в site-packages нельзя).
#   Настройки с версии 1.1.0 едины для обоих режимов: значения по умолчанию -
#     vdllib/config.py, пользовательские правки - settings.json поверх них
#     (ключ --settings, редактор vdllib/settings.py).
#
# Определение режима: если рядом с ПАКЕТОМ (на уровень выше vdllib) лежит
# vdl.py - это запуск из исходников (legacy); иначе пакет загружен из
# site-packages (pip). Переменная окружения VDL_MODE (legacy|pip) разрешает
# задать режим принудительно - используется в тестах и при нестандартных
# раскладках (например, pip install -e).
#
# Этот модуль не импортирует другие модули vdllib (только стандартную
# библиотеку), чтобы config.py мог читать настройки до инициализации
# зависимостей. Поддержка: Windows, MacOS, Linux.

import importlib.metadata
import os
import sys
from pathlib import Path

APP_NAME = 'rex.vdl'          # Имя дистрибутива на PyPI
APP_FOLDER = 'rex.vdl'        # Папка настроек внутри APPDATA/~/.config

# --- Определение режима запуска ---
def _detect_run_mode() -> str:
    """legacy, если рядом с пакетом лежит vdl.py (запуск из исходников),
    иначе pip. VDL_MODE в окружении перекрывает определение."""
    env = (os.environ.get('VDL_MODE') or '').strip().lower()
    if env in ('legacy', 'pip'):
        return env
    # vdllib/modes.py -> vdllib/ -> папка исходников
    src_dir = Path(__file__).resolve().parent.parent
    if (src_dir / 'vdl.py').is_file():
        return 'legacy'
    return 'pip'

RUN_MODE = _detect_run_mode()
IS_PIP = RUN_MODE == 'pip'

# --- Папка исходников (только legacy) ---
def _script_dir():
    """Папка, где лежит vdl.py (на уровень выше vdllib), или None в pip-режиме."""
    if IS_PIP:
        return None
    return Path(__file__).resolve().parent.parent

SCRIPT_DIR = _script_dir()

# --- Папка настроек и данных пользователя (pip-режим) ---
def _app_dir() -> Path:
    """Постоянная папка данных rex.vdl: %APPDATA%\\rex.vdl на Windows,
    ~/.config/rex.vdl на Linux/MacOS. Создаётся при первом обращении."""
    if sys.platform == 'win32':
        base = os.environ.get('APPDATA') or str(Path.home() / 'AppData' / 'Roaming')
        root = Path(base) / APP_FOLDER
    else:
        root = Path.home() / '.config' / APP_FOLDER
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root

APP_DIR = _app_dir()

# --- Технические файлы (last_dir.txt, settings.json) ---
# legacy: рядом со скриптом (как раньше); pip: в папке настроек пользователя.
TECH_DIR = SCRIPT_DIR if not IS_PIP else APP_DIR

# --- Файл пользовательских настроек (settings.json) ---
# Единое поведение в обоих режимах (унификация 1.1.0): значения по умолчанию
# живут в vdllib/config.py, пользовательские правки - в settings.json и
# применяются поверх них при импорте config. Редактор - ключ "vdl --settings"
# (vdllib/settings.py). Расположение файла следует за остальными техническими
# файлами: legacy - рядом со vdl.py, pip - в папке настроек rex.vdl.
SETTINGS_FILE = TECH_DIR / 'settings.json'

# --- Папка куков по умолчанию (pip-режим: сюда сохраняются куки из браузера) ---
COOKIES_DIR = (APP_DIR / 'cookies') if IS_PIP else None

# --- Версия пакета ---
def app_version() -> str:
    """Версия rex.vdl: из метаданных pip-установки, из исходников - из
    vdllib.__version__. Неизвестно - 'unknown' (не должно происходить)."""
    if not IS_PIP:
        try:
            from . import __version__
            return __version__
        except Exception:
            pass
    try:
        return importlib.metadata.version(APP_NAME)
    except importlib.metadata.PackageNotFoundError:
        try:
            from . import __version__
            return __version__
        except Exception:
            return 'unknown'

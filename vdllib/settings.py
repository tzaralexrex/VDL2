# -*- coding: utf-8 -*-
# Интерактивный редактор настроек: ключ "vdl --settings" (любой режим).
#
# Унификация с 1.1.0: поведение одинаково в pip и legacy. Значения по
# умолчанию живут в vdllib/config.py (в legacy их можно править и вручную),
# пользовательские изменения пишутся в settings.json и применяются поверх
# них при следующем импорте config (см. config.apply_settings_file).
# Расположение файла - modes.SETTINGS_FILE: в pip-режиме это папка настроек
# rex.vdl (%APPDATA%\rex.vdl / ~/.config/rex.vdl), в legacy - рядом с
# vdl.py (settings.json в .gitignore).
#
# Файл содержит только разрешённые ключи (config.EDITABLE_SETTINGS).
# Поддержка: Windows, MacOS, Linux.

import json
from pathlib import Path

from . import config as cfg
from .deps import Fore, Style
from .modes import APP_NAME, RUN_MODE, SETTINGS_FILE

# Человекочитаемые описания редактируемых настроек
SETTING_DESCRIPTIONS = {
    'DEBUG': 'Отладочный журнал debug.log (1 - включён, 0 - выключен)',
    'DEBUG_APPEND': 'Дописывать журнал к существующему (1) или перезаписывать (0)',
    'DEBUG_FILE': 'Имя файла журнала (по умолчанию debug.log)',
    'LOG_DIR': 'Папка журнала (пусто - по умолчанию: pip - папка настроек rex.vdl, legacy - рядом со скриптом)',
    'InitialDir': 'Подпапка по умолчанию для сохранения видео',
    'PAGE_SIZE': 'Сколько видео плейлиста выводить на одной странице',
    'PAGE_TIMEOUT': 'Пауза (секунд) между страницами плейлиста',
    'MAX_RETRIES': 'Максимум попыток повторной загрузки при обрывах',
    'YOUTUBE_LANG': 'Язык названий в списках плейлистов YouTube (код hl: ru/en/...; только меню и файл-список, файлы качаются с оригинальными метаданными; default или пусто - язык выбирает YouTube)',
    'MIN_DISPLAY_MS': 'Нормализация субтитров: минимальная длительность блока, ms',
    'INTER_CAPTION_GAP_MS': 'Нормализация субтитров: межтитровый интервал, ms',
    'CHECK_VER': 'Проверять обновления (1) / отключить (0). legacy: проверка и автообновление зависимостей; pip: уведомление о rex.vdl и yt-dlp раз в сутки',
}

_INT_KEYS = {
    'DEBUG', 'DEBUG_APPEND', 'PAGE_SIZE', 'PAGE_TIMEOUT',
    'MAX_RETRIES', 'MIN_DISPLAY_MS', 'INTER_CAPTION_GAP_MS', 'CHECK_VER',
}


def read_settings_file(path=SETTINGS_FILE):
    """Читает settings.json (dict) или None, если файла/разбора нет."""
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def _prompt_value(key, current):
    """Спрашивает новое значение одной настройки; None - оставить как есть."""
    desc = SETTING_DESCRIPTIONS.get(key, key)
    is_int = key in _INT_KEYS
    type_hint = 'целое число' if is_int else 'строка'
    print(f"\n{key} - {desc}")
    print(f"  Текущее значение: {current!r} ({type_hint})")
    try:
        raw = input("  Новое значение (Enter - оставить, '-' - удалить из файла настроек): ").strip()
    except (EOFError, KeyboardInterrupt):
        # Ctrl-D/Ctrl-C: заканчиваем опрос, сохраняем уже введённое
        print()
        return None, 'eof'
    if raw == '':
        return None, 'keep'
    if raw == '-':
        return None, 'remove'
    if is_int:
        try:
            value = int(raw, 10)
        except ValueError:
            print("  [!] Нужно целое число - значение не изменено.")
            return None, 'invalid'
        return value, 'set'
    return raw, 'set'


def interactive_edit(path=SETTINGS_FILE):
    """
    Интерактивный редактор настроек: показывает каждую разрешённую настройку,
    принимает новое значение (Enter - оставить), пишет settings.json.
    Работает в обоих режимах (унификация 1.1.0); значения по умолчанию
    остаются в vdllib/config.py, файл перекрывает их поверх.
    Поддержка: Windows, MacOS, Linux.
    """
    mode_hint = ''
    if RUN_MODE != 'pip':
        mode_hint = (Fore.YELLOW
                     + "\nLegacy-режим: значения по умолчанию - vdllib/config.py,"
                     + "\n  ваши изменения поверх них - в settings.json рядом с vdl.py."
                     + Style.RESET_ALL)

    data = read_settings_file(path)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        print(f"[!] Файл {path} повреждён (не объект JSON) - будет перезаписан заново.")
        data = {}

    if mode_hint:
        print(mode_hint)

    print(f"\n=== Настройки {APP_NAME} ({path}) ===")
    print("Enter - оставить значение, '-' - убрать настройку из файла (вернуть значение по умолчанию).")
    changes = {}
    for key in cfg.EDITABLE_SETTINGS:
        current = data[key] if key in data else getattr(cfg, key, None)
        value, action = _prompt_value(key, current)
        if action == 'set':
            changes[key] = value
        elif action == 'remove':
            pass  # ключ просто не попадает в файл
        elif action == 'eof':
            print("[!] Ввод прерван - сохраняются уже заданные значения.")
            break
        else:
            if key in data:
                changes[key] = data[key]  # сохраняем ранее заданное

    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(changes, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    except OSError as e:
        print(f"[!] Не удалось сохранить {path}: {e}")
        return
    print(f"\nСохранено: {path} ({len(changes)} настроек).")
    applied = cfg.apply_settings_file(path)
    print(f"Применены сейчас: {', '.join(applied) if applied else 'ничего (файл пуст - работают значения по умолчанию)'}.")

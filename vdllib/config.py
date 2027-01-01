# -*- coding: utf-8 -*-
# Константы и настройки (перенос без изменений)
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 35-60)
#
# Настройки (унификация с 1.1.0 - поведение одинаково в обоих режимах):
#   значения по умолчанию - прямо в этом файле ниже (их можно править вручную,
#     в legacy это по-прежнему удобно);
#   пользовательские правки - файл settings.json, применяется ПОВЕРХ значений
#     по умолчанию при импорте config (см. apply_settings_file): legacy - файл
#     лежит рядом с vdl.py, pip - в папке настроек rex.vdl (%APPDATA%\rex.vdl
#     на Windows, ~/.config/rex.vdl на Linux/Mac). Редактируется ключом
#     "vdl --settings" (интерактивный редактор vdllib/settings.py).
# LOG_DIR работает в обоих режимах: задаёт папку журнала debug.log
# (пусто = как раньше: legacy - рядом со скриптом/в текущей папке,
# pip - папка настроек rex.vdl).

import json
import os
from pathlib import Path

from .modes import APP_DIR, IS_PIP, SETTINGS_FILE, TECH_DIR



# --- Глобальные настройки и константы ---
DEBUG = 1  # Включение/выключение отладки
DEBUG_APPEND = 1 # 0 = перезаписывать лог, 1 = дописывать к существующему
DEBUG_FILE = 'debug.log' # Имя файла журнала отладки
InitialDir = "Video"  # Папка для автоматического выбора сохранения
LAST_DIR_FILE = 'last_dir.txt'  # Файл-памятка последней папки сохранения (для --terminal)

# --- Настройки вывода плейлистов ---
PAGE_SIZE = 20    # Количество видео на одной странице при выводе плейлиста
PAGE_TIMEOUT = 10 # Таймаут ожидания между страницами плейлиста

# --- Язык метаданных YouTube ---
# Только для flat-извлечения плейлистов (extract_flat): browse-ответ вкладки
# отдаёт названия в языке запроса, без указания yt-dlp шлёт hl=en, и русские
# видео получали в меню и файле-списке англо-автопереведённые и обрезанные
# названия (журнал 2026-12-21 22:28). Полное извлечение видео язык НЕ меняет:
# hl=ru локализует displayName аудиодорожек («Оригинал» вместо 'Original'),
# yt-dlp перестаёт распознавать оригинал и метки «оригинал/перевод» в меню
# форматов сдвигаются. Коды ограничены списком yt-dlp (extractor-arg
# youtube:lang).
YOUTUBE_LANG = 'ru'

# --- Пути к cookie-файлам для разных платформ ---
COOKIES_FB = 'cookies_fb.txt'      # Facebook
COOKIES_YT = 'cookies_yt.txt'      # YouTube
COOKIES_VI = 'cookies_vi.txt'      # Vimeo
COOKIES_RT = 'cookies_rt.txt'      # Rutube
COOKIES_VK = 'cookies_vk.txt'      # VK
COOKIES_GOOGLE = "cookies_google.txt" # Google
COOKIES_TG = 'cookies_tg.txt'       # Telegram

MAX_RETRIES = 15  # Максимум попыток повторной загрузки при обрывах

SUBTITLE_SLEEP = 5  # Пауза (секунд) перед запросом каждого языка субтитров:
                   # YouTube лимитирует подряд идущие запросы к endpoint
                   # автоматических субтитров (HTTP 429, репорт 2026-12-29);
                   # 0 - без паузы

NET_WAIT_LIMIT = 600  # Сеть отвалилась (быстрые ошибки соединения без единого
                   # скачанного байта): сколько секунд максимум ждать её
                   # появления, проверяя каждые 30 с (1.11.5, репорт 2027-01-01:
                   # 15 повторов сгорали за минуту, а при MAX_RETRIES=500
                   # ожидание растянулось бы на часы). Такие попытки НЕ расходуют
                   # MAX_RETRIES (бюджет нестабильного канала). Каждый скачанный
                   # кусок восстанавливает бюджет ожидания. 0 - не ждать сеть,
                   # сразу фатальная ошибка как до 1.11.5

CHECK_VER = 1  # Проверять обновления (1) или отключить проверку (0); поведение
               # по режимам - см. deps.py: legacy - проверка/автообновление
               # зависимостей при запуске, pip - уведомление о доступных
               # обновлениях rex.vdl/yt-dlp (раз в сутки, без автообновления)

# --- Настройки нормализации субтитров ---
MIN_DISPLAY_MS = 200           # Минимальная длительность блока субтитров, ms
INTER_CAPTION_GAP_MS = 0       # Межтитровый интервал, ms

# --- Папка журнала отладки ---
LOG_DIR = ''                   # Пусто = по умолчанию (см. шапку файла)
LOG_MAX_SIZE = 10              # Предельный размер журнала, МБ (0 - не проверять);
                               # при старте файл больше лимита - предупреждение
                               # с выбором (удалить/переименовать), см. logs.py

# --- Ключи, которые разрешено переопределять из settings.json (оба режима) ---
EDITABLE_SETTINGS = (
    'DEBUG', 'DEBUG_APPEND', 'DEBUG_FILE', 'LOG_DIR', 'LOG_MAX_SIZE', 'InitialDir',
    'PAGE_SIZE', 'PAGE_TIMEOUT', 'MAX_RETRIES', 'YOUTUBE_LANG',
    'MIN_DISPLAY_MS', 'INTER_CAPTION_GAP_MS', 'CHECK_VER', 'SUBTITLE_SLEEP',
    'NET_WAIT_LIMIT',
)
_INT_SETTINGS = {
    'DEBUG', 'DEBUG_APPEND', 'PAGE_SIZE', 'PAGE_TIMEOUT',
    'MAX_RETRIES', 'MIN_DISPLAY_MS', 'INTER_CAPTION_GAP_MS', 'LOG_MAX_SIZE',
    'SUBTITLE_SLEEP', 'NET_WAIT_LIMIT',
}


def _log_dir_is_default(value):
    """
    True, если LOG_DIR равен умолчанию: пусто (= «как раньше») или путь
    совпадает с папкой технических файлов (legacy - рядом со скриптом,
    pip - папка настроек rex.vdl; до 1.9.1 сверялся только pip-режим).
    Такое значение незачем хранить в settings.json - оно и так действует
    по умолчанию, а пометка «пользователь» в шапке журнала только путает
    (репорт 2026-12-27: LOG_DIR=<папка настроек> в settings.json давал «1
    пользовательский ключ», ни на что не влияя).
    """
    if not isinstance(value, str) or not value.strip():
        return True
    try:
        return (os.path.normcase(str(Path(value).resolve()))
                == os.path.normcase(str(Path(TECH_DIR).resolve())))
    except OSError:
        return False


# Снимок значений по умолчанию ДО применения settings.json: эталон для
# вычищения избыточных пользовательских значений (просьба 2026-12-28:
# правило LOG_DIR распространено на все ключи - пользовательское
# значение, равное умолчанию, хранить незачем: оно и так действует).
_DEFAULTS = {key: globals().get(key) for key in EDITABLE_SETTINGS}


def _value_is_default(key, value):
    """
    True, если пользовательское значение настройки совпадает с действующим
    умолчанием из config.py (LOG_DIR - динамическое умолчание, см.
    _log_dir_is_default; ключ без известного умолчания - не вычищаем).
    """
    if key == 'LOG_DIR':
        return _log_dir_is_default(value)
    if key not in _DEFAULTS or _DEFAULTS[key] is None:
        return False
    default = _DEFAULTS[key]
    # Строгая сверка типов: в Python True == 1, но bool-ключ не должен
    # вычищаться числом и наоборот
    if isinstance(default, bool) != isinstance(value, bool):
        return False
    return default == value


def apply_settings_file(path=SETTINGS_FILE):
    """
    Читает settings.json и накладывает разрешённые значения на константы
    модуля. Выполняется при первом импорте config в ОБЕИХ режимах (pip и
    legacy - унификация 1.1.0): config.py остаётся значениями по умолчанию,
    settings.json перекрывает их. Возвращает список применённых ключей.
    Значение любого ключа, равное умолчанию, не применяется, не считается
    пользовательским и вычищается из файла (см. _value_is_default).
    Ошибки чтения не роняют запуск - настройки просто не применяются,
    причина пишется в stdout.
    """
    path = Path(path)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        print(f"[!] Не удалось прочитать настройки {path}: {e} - используются значения по умолчанию.")
        return []
    if not isinstance(data, dict):
        print(f"[!] Файл настроек {path} не содержит объект {{...}} - используются значения по умолчанию.")
        return []
    applied = []
    dropped_defaults = []
    for key, value in data.items():
        if key not in EDITABLE_SETTINGS:
            continue  # неизвестные/служебные ключи молча пропускаем
        if key in _INT_SETTINGS:
            if isinstance(value, bool) or not isinstance(value, int):
                print(f"[!] Настройка {key} должна быть целым числом - значение {value!r} пропущено.")
                continue
        elif isinstance(value, (dict, list)):
            print(f"[!] Настройка {key} должна быть строкой или числом - значение {value!r} пропущено.")
            continue
        if _value_is_default(key, value):
            # Пользовательское значение равно умолчанию - не применяем
            # как пользовательское и не храним (правило всех ключей, 1.9.1)
            dropped_defaults.append(key)
            continue
        globals()[key] = value
        applied.append(key)
    if dropped_defaults:
        # Избыточные ключи вычищаем из файла - они ни на что не влияют
        try:
            for key in dropped_defaults:
                data.pop(key, None)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
            for key in dropped_defaults:
                print(f"[i] Настройка {key} в {path.name} совпадает со значением по умолчанию - ключ убран из файла.")
        except OSError:
            pass
    return applied


# --- settings.json применяется сразу при импорте config в обоих режимах
# (унификация 1.1.0): модуль импортируется раньше всех остальных, поэтому
# переопределения видны всем (в том числе модулям, импортирующим константы
# "по значению"). Дефолт LOG_DIR для pip подставляем только ПОСЛЕ применения
# файла: пользователь мог задать свою папку журнала в settings.json. ---
_APPLIED = apply_settings_file()
if IS_PIP and not LOG_DIR:
    LOG_DIR = str(APP_DIR)

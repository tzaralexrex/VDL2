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

import json
from pathlib import Path

from . import config as cfg
from .deps import Fore, Style
from .modes import APP_NAME, RUN_MODE, SETTINGS_FILE

from .ui import ask, stdin_dead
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
    'SUBTITLE_SLEEP': 'Пауза (секунд) перед запросом каждого языка субтитров (анти-лимит YouTube 429)',
    'NET_WAIT_LIMIT': 'Сеть отвалилась: максимум секунд ожидания её появления (проверка каждые 30 с, попытки не расходуют MAX_RETRIES; 0 — не ждать)',
    'YOUTUBE_LANG': 'Язык названий в списках плейлистов YouTube (код hl: ru/en/...; только меню и файл-список, файлы качаются с оригинальными метаданными; default или пусто - язык выбирает YouTube)',
    'MIN_DISPLAY_MS': 'Нормализация субтитров: минимальная длительность блока, ms',
    'INTER_CAPTION_GAP_MS': 'Нормализация субтитров: межтитровый интервал, ms',
    'CHECK_VER': 'Проверять обновления (1) / отключить (0). legacy: проверка и автообновление зависимостей; pip: уведомление о rex.vdl и yt-dlp раз в сутки',
    'LOG_MAX_SIZE': 'Предельный размер журнала, МБ (0 - не проверять); при старте - предупреждение с выбором',
}

_INT_KEYS = {
    'DEBUG', 'DEBUG_APPEND', 'PAGE_SIZE', 'PAGE_TIMEOUT',
    'MAX_RETRIES', 'MIN_DISPLAY_MS', 'INTER_CAPTION_GAP_MS', 'CHECK_VER',
    'LOG_MAX_SIZE', 'SUBTITLE_SLEEP', 'NET_WAIT_LIMIT',
}

# Подробные описания для --verbose --settings (1.4.0, переработано в 1.5.0):
# при --verbose ЗАМЕНЯЮТ краткое описание, поэтому каждое - самодостаточное
# и не должно повторять краткое дословно (на экране без дублей)
SETTING_DETAILS = {
    'DEBUG': (
        'Включение отладочного журнала: 1 - включён, 0 - выключен. В журнал',
        'пишутся технические детали работы (запросы, ответы сайтов, выбор',
        'форматов, решения о куки), версия и режим запуска - включайте,',
        'когда нужно разобрать проблему.',
    ),
    'DEBUG_APPEND': (
        'Режим записи журнала: 1 - каждый запуск дописывает в конец,',
        'история сеансов сохраняется; 0 - файл перезаписывается, в нём',
        'остаётся только последний запуск.',
    ),
    'DEBUG_FILE': (
        'Имя файла журнала (по умолчанию debug.log) - только имя, без',
        'папки. Сменить: vdl --log name set.',
    ),
    'LOG_DIR': (
        'Папка ЖУРНАЛА. Пусто - место по умолчанию: pip - папка настроек',
        'rex.vdl, legacy - рядом со скриптом. Это НЕ папка видео!',
        'Сменить: vdl --log path set.',
    ),
    'LOG_MAX_SIZE': (
        'Предельный размер журнала, МБ (0 - не проверять). При старте,',
        'если файл больше лимита, скрипт спросит: удалить, переименовать',
        '(старый сохранится с датой в имени) или оставить.',
        'Сменить: vdl --log size set.',
    ),
    'InitialDir': (
        'Подпапка по умолчанию для сохранения ВИДЕО (например Video),',
        'относительно базовой папки сохранения. К журналу отношения не',
        'имеет - папка журнала настраивается отдельно (LOG_DIR).',
    ),
    'PAGE_SIZE': (
        'Сколько видео плейлиста показывается на одной странице списка',
        'перед паузой (Enter - следующая страница).',
    ),
    'PAGE_TIMEOUT': (
        'Сколько секунд ждать между страницами списка плейлиста.',
    ),
    'MAX_RETRIES': (
        'Сколько раз повторять запрос при сетевых сбоях и бот-проверках',
        'сайтов, прежде чем сдаться.',
    ),
    'SUBTITLE_SLEEP': (
        'Пауза (секунд) перед запросом каждого языка субтитров.',
        'YouTube ограничивает подряд идущие запросы к автоматическим',
        '(переводным) субтитрам - HTTP 429; пауза разгружает лимит.',
        '0 - без паузы. Субтитры скачиваются отдельным проходом уже после',
        'видео, их отказ не срывает загрузку.',
    ),
    'NET_WAIT_LIMIT': (
        'Сколько секунд максимум ждать появления сети, если она отвалилась:',
        'быстрые ошибки соединения (обрыв/10054/DNS) идут подряд, не качая',
        'ни байта — это не нестабильный канал, а отсутствие сети.',
        'Такие попытки не расходуют MAX_RETRIES: раз в 30 секунд делается',
        'лёгкая проверка сети, пока не появится — или не иссячет лимит.',
        'Каждый скачанный кусок восстанавливает бюджет ожидания,',
        'флакающий канал качается дальше. 0 - не ждать сеть вовсе',
        '(поведение до 1.11.5: повторы сгорают по MAX_RETRIES).',
    ),
    'YOUTUBE_LANG': (
        'Код языка (ru, en, ...) для названий в меню и файлах-списках',
        'плейлистов YouTube. На метаданные скачанных файлов не влияет -',
        'они остаются оригинальными. default или пусто - язык выбирает',
        'сам YouTube.',
    ),
    'MIN_DISPLAY_MS': (
        'Нормализация субтитров (nys): минимальная длительность показа',
        'блока, миллисекунды. Подробнее: vdl --help nys.',
    ),
    'INTER_CAPTION_GAP_MS': (
        'Нормализация субтитров (nys): межтитровый интервал, миллисекунды.',
        'Подробнее: vdl --help nys.',
    ),
    'CHECK_VER': (
        'Проверять обновления: 1 - legacy ставит свежие зависимости при',
        'запуске, pip раз в сутки напоминает о rex.vdl и yt-dlp;',
        '0 - полностью выключить проверки.',
    ),
}


def read_settings_file(path=SETTINGS_FILE):
    """Читает settings.json (dict) или None, если файла/разбора нет."""
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def update_setting(key, value, path=SETTINGS_FILE):
    """
    Пишет один ключ в settings.json поверх существующих значений и сразу
    применяет (config.apply_settings_file). value=None - удалить ключ из
    файла (вернётся значение по умолчанию из config.py).
    Значение, равное умолчанию, не пишется вовсе - ключ удаляется
    (репорт 2026-12-27; с 1.9.1 правило распространено со LOG_DIR на все
    ключи: хранить то, что и так действует по умолчанию, незачем - сбивает
    пометку «пользователь» в шапке журнала).
    Используется командами «vdl --log size set / name set / path set»
    (1.5.0). Возвращает список применённых ключей.
    """
    data = read_settings_file(path)
    if not isinstance(data, dict):
        data = {}
    if value is None:
        data.pop(key, None)
    elif cfg._value_is_default(key, value):
        data.pop(key, None)   # значение умолчания - ключ не храним
    else:
        data[key] = value
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    except OSError as e:
        print(f"[!] Не удалось сохранить {path}: {e}")
        return []
    return cfg.apply_settings_file(path)


def _prompt_value(key, current, verbose=False):
    """Спрашивает новое значение одной настройки; None - оставить как есть."""
    desc = SETTING_DESCRIPTIONS.get(key, key)
    is_int = key in _INT_KEYS
    type_hint = 'целое число' if is_int else 'строка'
    if verbose:
        # --verbose (1.5.0): подробное описание ЗАМЕНЯЕТ краткое - без дублей
        print(f"\n{key}")
        for dline in SETTING_DETAILS.get(key, ()):
            print(f"    {dline}")
    else:
        print(f"\n{key} - {desc}")
    print(f"  Текущее значение: {current!r} ({type_hint})")
    # 1.11.8: ask() — при закрытом stdin (WinRM/перенаправление) вопрос
    # получает Enter-ответ «оставить», а не роняет редактор; Ctrl+C — как
    # раньше: конец опроса с сохранением уже введённого
    try:
        raw = ask("  Новое значение (Enter - оставить, '-' - удалить из файла настроек): ").strip()
    except KeyboardInterrupt:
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


def interactive_edit(path=SETTINGS_FILE, verbose=False):
    """
    Интерактивный редактор настроек: показывает каждую разрешённую настройку,
    принимает новое значение (Enter - оставить), пишет settings.json.
    Работает в обоих режимах (унификация 1.1.0); значения по умолчанию
    остаются в vdllib/config.py, файл перекрывает их поверх.
    verbose (--verbose) - печатать подробные описания опций (1.4.0).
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
    if verbose:
        print(Fore.CYAN + "\nРасширенный режим (--verbose): у каждой настройки - подробное описание." + Style.RESET_ALL)

    print(f"\n=== Настройки {APP_NAME} ({path}) ===")
    print("Enter - оставить значение, '-' - убрать настройку из файла (вернуть значение по умолчанию).")
    changes = {}
    for key in cfg.EDITABLE_SETTINGS:
        current = data[key] if key in data else getattr(cfg, key, None)
        value, action = _prompt_value(key, current, verbose=verbose)
        if action == 'set':
            if cfg._value_is_default(key, value):
                # Равно умолчанию - не храним, ключ не попадает в файл
                # (правило всех ключей, 1.9.1; вычищается и ранее
                # сохранённое избыточное значение ниже)
                pass
            else:
                changes[key] = value
        elif action == 'remove':
            pass  # ключ просто не попадает в файл
        elif action == 'eof':
            print("[!] Ввод прерван - сохраняются уже заданные значения.")
            break
        else:
            if key in data and not cfg._value_is_default(key, data[key]):
                changes[key] = data[key]  # сохраняем ранее заданное

    # 1.11.8: редактор отработал с закрытым stdin (WinRM, перенаправление) —
    # вопросы получили ответы по умолчанию, изменений нет; объясняем,
    # как менять настройки без интерактива
    if stdin_dead():
        print(Fore.YELLOW + "[!] Ввод недоступен (stdin закрыт) — значения не изменены." + Style.RESET_ALL)
        print(f"Правьте файл настроек вручную: {path}")

    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(changes, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    except OSError as e:
        print(f"[!] Не удалось сохранить {path}: {e}")
        return
    print(f"\nСохранено: {path} ({len(changes)} настроек).")
    applied = cfg.apply_settings_file(path)
    print(f"Применены сейчас: {', '.join(applied) if applied else 'ничего (файл пуст - работают значения по умолчанию)'}.")

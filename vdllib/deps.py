# -*- coding: utf-8 -*-
# Автоустановка и импорт сторонних зависимостей, init colorama
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 92-227)
#
# Два пути загрузки зависимостей (vdllib/modes.py):
#   legacy - как раньше: import_or_update сам устанавливает недостающие
#     модули через pip и проверяет актуальность версий по PyPI
#     (CHECK_VER/force_check);
#   pip (pip install rex.vdl) - зависимости поставлены pip вместе с пакетом
#     и обновляются вместе с ним ("pip install -U rex.vdl"), поэтому
#     автоустановка и сетевые проверки версий не выполняются: модуль просто
#     импортируется, а при отсутствии печатается подсказка по переустановке.

import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .config import CHECK_VER
from .logger import log_debug
from .modes import APP_NAME, RUN_MODE, TECH_DIR

# --- Импорт функций для получения версии пакета (совместимость с Python <3.8) ---
try:
    from importlib.metadata import version as get_version, PackageNotFoundError
except ImportError:
    from importlib_metadata import version as get_version, PackageNotFoundError  # type: ignore

# --- Импорт сторонних модулей через универсальную функцию ---
requests = importlib.import_module('requests')
packaging = importlib.import_module('packaging')
from packaging.version import parse as parse_version

## --- Универсальный импорт и автообновление внешних модулей ---
## Используется для автоматической установки и обновления зависимостей
def import_or_update(module_name, pypi_name=None, min_version=None, force_check=False):
    """
    Импортирует модуль, при необходимости устанавливает или обновляет его до актуальной версии с PyPI.
    :param module_name: имя для importlib.import_module
    :param pypi_name: имя пакета на PyPI (если отличается)
    :param min_version: минимальная версия (опционально)
    :param force_check: принудительно проверять версии даже если CHECK_VER=0
    :return: импортированный модуль
    """

    # Определяем имя пакета для PyPI, если оно отличается от имени модуля
    pypi_name = pypi_name or module_name

    # Если не требуется проверка версии — просто импортируем модуль
    if not CHECK_VER and not force_check:
        try:
            # Модуль не найден — выводим инструкцию для пользователя и завершаем работу
            return importlib.import_module(module_name)
        except ImportError:
            # --- Модуль не найден — выводим инструкцию для пользователя и завершаем работу ---
            log_debug(f"import_or_update: ImportError: {module_name} ({pypi_name}) не найден")
            print(f"\n[!] Необходимый модуль {pypi_name} не установлен. Установите его вручную командой:\n    pip install {pypi_name}\nРабота невозможна.")
            sys.exit(1)

    # Полная проверка: наличие, версия, обновление
    print(f"Проверяю наличие и актуальность модуля {pypi_name}", end='', flush=True)
    try:
        # Импортируем модуль
        module = importlib.import_module(module_name)
        # Проверяем актуальность версии через запрос к PyPI
        try:
            resp = requests.get(f"https://pypi.org/pypi/{pypi_name}/json", timeout=5)
            if resp.ok:
                latest = resp.json()['info']['version']
                try:
                    installed = get_version(pypi_name)
                except PackageNotFoundError:
                    # --- Если не удалось получить версию через metadata — пробуем через __version__ ---
                    installed = getattr(module, '__version__', None)
                # Если установленная версия меньше актуальной — обновляем
                if installed and parse_version(installed) < parse_version(latest):
                    print()
                    print(f"[!] Доступна новая версия {pypi_name}: {installed} → {latest}. Обновляем...", end='', flush=True)
                    log_debug(f"import_or_update: обновление {pypi_name}: {installed} → {latest}")
                    subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", pypi_name])
                    module = importlib.reload(module)
            print(" - OK")
        except Exception as e:
            # --- Ошибка при проверке или обновлении — выводим причину, но не прерываем работу ---
            log_debug(f"import_or_update: ошибка проверки/обновления {pypi_name}: {e}")
            print(f"[!] Не удалось проверить или обновить {pypi_name}: {e}")
        # Проверяем минимально требуемую версию, если указана
        if min_version:
            try:
                installed = get_version(pypi_name)
            except PackageNotFoundError:
                installed = getattr(module, '__version__', None)
            if installed and parse_version(installed) < parse_version(min_version):
                print()
                print(f"[!] Требуется версия {min_version} для {pypi_name}, обновляем...")
                log_debug(f"import_or_update: обновление до min_version {min_version}")
                subprocess.check_call([sys.executable, "-m", "pip", "install", f"{pypi_name}>={min_version}"])
                module = importlib.reload(module)
        return module
    except ImportError:
        # --- Модуль не установлен — пробуем установить через pip ---
        log_debug(f"import_or_update: ImportError: {module_name} ({pypi_name}) не установлен, пробуем установить через pip")
        print(f"[!] {pypi_name} не установлен. Устанавливаем...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", pypi_name])
        return importlib.import_module(module_name)

def import_required(module_name, pypi_name=None):
    """
    pip-режим: просто импортирует модуль; при отсутствии печатает подсказку
    по переустановке пакета и завершает работу. Никаких установок и сетевых
    проверок - за состав и свежесть зависимостей отвечает pip.
    """
    pypi_name = pypi_name or module_name
    try:
        return importlib.import_module(module_name)
    except ImportError:
        log_debug(f"import_required: ImportError: {module_name} ({pypi_name}) не найден (pip-режим)")
        print(
            f"\n[!] Необходимый модуль {pypi_name} не найден - установка rex.vdl повреждена.\n"
            f"    Переустановите пакет командой:\n"
            f"    pip install --force-reinstall {APP_NAME}\n"
            f"    (или установите модуль отдельно: pip install {pypi_name})\n"
            f"Работа невозможна."
        )
        sys.exit(1)


# --- Уведомление об обновлениях в pip-режиме (CHECK_VER=1) ---
# Автообновления в pip-режиме СОЗНАТЕЛЬНО нет: файлы site-packages могут быть
# под системными правами (sudo-pip) или в изолированном venv pipx; запуск
# "pip install -U" из работающего процесса небезопасен (Windows держит
# исполняемые файлы открытыми, зависимости меняются под ногами), а движок
# yt-dlp нельзя менять посреди сеанса скачивания. Поэтому - только
# уведомление с готовой командой; обновляет пользователь, когда сам решит.
# Проверка не чаще раза в сутки: результат (и факт отказа сети) кэшируется
# в TECH_DIR/update_check.json, неудачная попытка повторяется через час.
# В кэше хранятся «последняя версия с PyPI» по каждому пакету, а не готовый
# текст уведомления: перед показом каждая запись сверяется с установленной
# СЕЙЧАС версией (репорт 2026-12-29: после обновления 1.8.0 → 1.11.0 сутки
# показывалось устаревшее «Доступно обновление 1.8.0 → 1.10.0» из кэша).
_UPDATE_CHECK_TTL = 24 * 3600      # успешная проверка действует сутки
_UPDATE_CHECK_TTL_FAIL = 3600      # неудачная (сеть/PyPI недоступны) - час
_UPDATE_CHECK_FILE = 'update_check.json'


def _pypi_latest(pypi_name):
    """Версия пакета на PyPI (JSON API) или None при недоступности."""
    resp = requests.get(f"https://pypi.org/pypi/{pypi_name}/json", timeout=4)
    if not resp.ok:
        raise OSError(f"HTTP {resp.status_code}")
    return resp.json()['info']['version']


def notify_pip_updates(force=False):
    """
    pip-режим, CHECK_VER=1: печатает уведомление о доступных обновлениях
    rex.vdl и yt-dlp с готовой командой обновления. Без автообновления
    (см. комментарий над функцией). Сеть опрашивается не чаще раза в сутки
    (кэш TECH_DIR/update_check.json; неудачная попытка - раз в час).
    В кэше хранится «последняя версия с PyPI» по каждому пакету, а не
    готовый текст: перед показом каждая запись сверяется с установленной
    СЕЙЧАС версией, поэтому после обновления пакета (в т.ч. vdl -u)
    напоминание перестаёт показываться сразу, не дожидаясь конца суток.
    legacy-режим и CHECK_VER=0 выходят сразу.
    """
    if RUN_MODE != 'pip' or not CHECK_VER:
        return
    cache_path = Path(TECH_DIR) / _UPDATE_CHECK_FILE
    now = time.time()
    try:
        cache = json.loads(cache_path.read_text(encoding='utf-8'))
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    ttl = _UPDATE_CHECK_TTL if cache.get('ok') else _UPDATE_CHECK_TTL_FAIL
    # Кэш годен, только если он в актуальном формате (ключ updates;
    # messages из версий до 1.11.1 хранил готовый текст с версией на
    # момент проверки — источник ложных напоминаний после обновления)
    updates = cache.get('updates')
    if (not force and (now - cache.get('ts', 0)) < ttl
            and isinstance(updates, dict)):
        cache_ts, cache_ok = cache.get('ts', now), bool(cache.get('ok'))
    else:
        updates = {}
        ok = True
        for dist in (APP_NAME, 'yt-dlp'):
            try:
                installed = get_version(dist)
                latest = _pypi_latest(dist)
                if parse_version(installed) < parse_version(latest):
                    updates[dist] = {'installed': installed, 'latest': latest}
                    log_debug(f"notify_pip_updates: {dist} {installed} < {latest}")
            except Exception as e:
                # Сеть/PyPI недоступны или пакет не виден в metadata - не
                # причина прерывать запуск: молча повторим через час.
                ok = False
                log_debug(f"notify_pip_updates: не удалось проверить {dist}: {e}")
        cache_ts, cache_ok = now, ok
        try:
            cache_path.write_text(
                json.dumps({'ts': cache_ts, 'ok': cache_ok, 'updates': updates}),
                encoding='utf-8')
        except OSError as e:
            log_debug(f"notify_pip_updates: не удалось записать кэш {cache_path}: {e}")
    # Пересчёт по установленным сейчас версиям: с момента проверки пакет
    # могли обновить — устаревшая запись не печатается и вычищается из кэша
    shown = []
    kept = {}
    for dist, update_cmd in ((APP_NAME, f'vdl -u (или pip install -U {APP_NAME})'),
                             ('yt-dlp', 'pip install -U yt-dlp')):
        info = updates.get(dist)
        if not isinstance(info, dict) or not info.get('latest'):
            continue
        latest = info['latest']
        try:
            installed = get_version(dist)
        except Exception as e:
            log_debug(f"notify_pip_updates: не удалось определить версию {dist}: {e}")
            continue
        try:
            applies = parse_version(installed) < parse_version(latest)
        except Exception as e:
            log_debug(f"notify_pip_updates: не разобрать версию в кэше ({dist}: {latest}): {e}")
            continue
        if applies:
            kept[dist] = info
            shown.append(
                f"[i] Доступно обновление {dist}: {installed} → {latest}"
                f"  (обновить: {update_cmd})")
        else:
            log_debug(f"notify_pip_updates: {dist} уже обновлён ({installed}) — "
                      f"напоминание из кэша ({latest}) скрыто")
    if len(kept) != len(updates):
        # Какая-то запись устарела (пакет обновили после проверки):
        # вычищаем её, время проверки оставшихся не трогаем
        try:
            cache_path.write_text(
                json.dumps({'ts': cache_ts, 'ok': cache_ok, 'updates': kept}),
                encoding='utf-8')
        except OSError as e:
            log_debug(f"notify_pip_updates: не удалось переписать кэш {cache_path}: {e}")
    for msg in shown:
        print(Fore.YELLOW + msg + Style.RESET_ALL)


# --- Импорт сторонних модулей: pip-режим - без проверок, legacy - с автоустановкой ---
if RUN_MODE == 'pip':
    yt_dlp = import_required('yt_dlp')
    browser_cookie3 = import_required('browser_cookie3')
    colorama = import_required('colorama')
    psutil = import_required('psutil')
    ffmpeg = import_required('ffmpeg', 'ffmpeg-python')
else:
    yt_dlp = import_or_update('yt_dlp', force_check=True)
    browser_cookie3 = import_or_update('browser_cookie3')
    colorama = import_or_update('colorama')
    psutil = import_or_update('psutil')
    # curl_cffi = import_or_update('curl_cffi')
    # pyppeteer = import_or_update('pyppeteer')
    ffmpeg = import_or_update('ffmpeg', 'ffmpeg-python')

# Реэкспорт для остальных модулей (deps - единый шлюз сторонних импортов:
# pip/legacy-обработка ошибок установки живёт здесь, в import_required/
# import_or_update; прямые импорты yt_dlp/browser_cookie3 в других модулях
# обошли бы её)
from yt_dlp.utils import DownloadError
from browser_cookie3 import BrowserCookieError
__all__ = ['DownloadError', 'BrowserCookieError']
from colorama import init, Fore, Style

init(autoreset=True)  # Инициализация colorama и автоматический сброс цвета после каждого print

# --- Поиск JS-рантайма для yt-dlp (механизм EJS у YouTube) ---
# Свежие версии yt-dlp расшифровывают сигнатуры YouTube внешним JS-рантаймом.
# Поддерживаются (по приоритету): deno, node, quickjs, bun; по умолчанию
# включён только deno, остальные нужно включать явно параметром js_runtimes
# вида {'node': {'path': '<путь к бинарнику>'}}.
# Предупреждение yt-dlp "No supported JavaScript runtime..." означает, что
# рантайм не найден и часть форматов YouTube может отсутствовать.
_JS_HINT_SHOWN = False


def _known_deno_paths(home=None):
    """Стандартные пути установки deno (официальный установщик и winget)."""
    home = home or os.path.expanduser("~")
    paths = [
        os.path.join(home, '.deno', 'bin', 'deno.exe'),
        os.path.join(home, '.deno', 'bin', 'deno'),
    ]
    local = os.environ.get('LOCALAPPDATA')
    if local:
        paths.append(os.path.join(local, 'Microsoft', 'WinGet', 'Links', 'deno.exe'))
    return paths


def find_js_runtime(root=None, home=None):
    """
    Ищет доступный JS-рантайм и возвращает значение параметра yt-dlp
    js_runtimes ({'имя': {'path': путь}}) или None.
    Приоритет: deno рядом со скриптом -> deno в PATH -> node -> bun ->
    стандартные папки установки deno (winget, ~/.deno/bin).
    deno в PATH параметра не требует (дефолт yt-dlp), в этом случае None.
    Если рантаймов нет - один раз за запуск печатает подсказку по установке.
    """
    global _JS_HINT_SHOWN
    if root is None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # deno.exe, положенный в папку скрипта, работает без прописки в PATH
    for exe in ('deno.exe', 'deno'):
        p = os.path.join(root, exe)
        if os.path.isfile(p):
            return {'deno': {'path': p}}
    for name in ('deno', 'node', 'bun'):
        p = shutil.which(name)
        if p:
            if name == 'deno':
                return None  # deno в PATH yt-dlp найдёт сам
            return {name: {'path': p}}
    # deno не найден в PATH: проверяем стандартные папки установки напрямую -
    # PATH уже открытого терминала может быть устаревшим после winget-установки
    for p in _known_deno_paths(home=home):
        if os.path.isfile(p):
            return {'deno': {'path': p}}
    if not _JS_HINT_SHOWN:
        _JS_HINT_SHOWN = True
        print(Fore.YELLOW +
              "\n[!] Не найден JavaScript-рантайм (deno/node/bun) для расшифровки YouTube-сигнатур.\n"
              "    Без него yt-dlp может терять часть форматов YouTube. Рекомендую установить deno:\n"
              "    winget install DenoLand.Deno\n"
              "    после установки откройте НОВОЕ окно терминала (текущее не видит обновлённый PATH);\n"
              "    либо скачайте deno.exe с https://github.com/denoland/deno/releases\n"
              "    и положите его в папку скрипта рядом с vdl.py (прописывать в PATH не нужно).\n"
              "    Стандартные папки установки (winget, ~/.deno/bin) скрипт проверяет сам."
              + Style.RESET_ALL)
    return None


def js_runtime_description(root=None, home=None):
    """
    Человекочитаемое описание найденного JS-рантайма для шапки журнала
    (репорт 2026-12-27: find_js_runtime возвращает None и когда рантаймов
    нет, и когда deno в PATH - там yt-dlp находит его сам, поэтому шапка
    писала «не найден» при работающем deno; здесь отдельный обход).
    Порядок тот же, что у find_js_runtime.
    """
    if root is None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for exe in ('deno.exe', 'deno'):
        p = os.path.join(root, exe)
        if os.path.isfile(p):
            return f"deno ({p}, рядом со скриптом)"
    for name in ('deno', 'node', 'bun'):
        p = shutil.which(name)
        if p:
            if name == 'deno':
                return f"deno (в PATH: {p}; yt-dlp находит его сам)"
            return f"{name} ({p})"
    for p in _known_deno_paths(home=home):
        if os.path.isfile(p):
            return f"deno ({p}, стандартная папка установки)"
    return 'не найден'


def add_js_runtime(opts):
    """Добавляет в словарь опций yt-dlp js_runtimes (если рантайм найден)
    и разрешение на remote-компоненты EJS."""
    js = find_js_runtime()
    if js:
        opts['js_runtimes'] = js
    # Скрипты решения challenge (n-функция) yt-dlp скачивает с GitHub только
    # с явным разрешением: без них «n challenge solving failed» и
    # «Only images are available». Скачиваются один раз, кэшируются yt-dlp.
    opts.setdefault('remote_components', ['ejs:github'])
    return opts

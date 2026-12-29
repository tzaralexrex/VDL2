# -*- coding: utf-8 -*-
# Куки: валидация, сохранение в Netscape, получение из браузеров
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 444-688)

import http.cookiejar
import json
import os
import re
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

from . import state
from .deps import BrowserCookieError, DownloadError, Fore, Style, add_js_runtime, browser_cookie3, yt_dlp
from .logger import log_debug
from .modes import APP_DIR, COOKIES_DIR, IS_PIP, TECH_DIR

# --- Канонические имена куки-файлов по платформам (config.py) и токены для
# распознавания платформы по имени файла. ---
PLATFORM_FILE_KEYS = {
    'youtube': 'yt',
    'facebook': 'fb',
    'vimeo': 'vi',
    'rutube': 'rt',
    'vk': 'vk',
    'telegram': 'tg',
}

# Домены платформ для распознавания по СОДЕРЖИМОМУ netscape-файла:
# проверяем поле «домен» каждой строки куков. google.com относим к YouTube -
# авторизационные куки Google (cookies_google.txt) используются для YouTube.
_PLATFORM_DOMAINS = [
    ('youtube', ('youtube.com', 'youtu.be', 'google.com', 'google.ru')),
    ('vk', ('vk.com', 'vk.ru', 'vkontakte.ru')),
    ('facebook', ('facebook.com', 'fb.com', 'instagram.com')),
    ('vimeo', ('vimeo.com',)),
    ('rutube', ('rutube.ru',)),
    ('telegram', ('t.me', 'telegram.me', 'telegram.org')),
]

# Токены имени файла (cookies_yt.txt -> ['cookies', 'yt']) для
# распознавания платформы, когда внутри файла домены не распознаны.
_PLATFORM_NAME_TOKENS = [
    ('youtube', ('yt', 'youtube', 'google')),
    ('vk', ('vk', 'vkontakte')),
    ('facebook', ('fb', 'facebook', 'instagram')),
    ('vimeo', ('vi', 'vimeo')),
    ('rutube', ('rt', 'rutube')),
    ('telegram', ('tg', 'telegram')),
]


def _detect_platform_by_content(path: Path):
    """Платформа по доменам в netscape-файле куков, или None."""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith('#') or '\t' not in line:
                    continue
                domain = line.split('\t', 1)[0].strip().lstrip('.').lower()
                for platform, domains in _PLATFORM_DOMAINS:
                    if any(domain == d or domain.endswith('.' + d) for d in domains):
                        return platform
    except OSError:
        pass
    return None


def _detect_platform_by_name(path: Path):
    """Платформа по токенам имени файла ('cookies_yt' -> youtube), или None."""
    tokens = {t for t in re.split(r'[^a-z0-9]+', path.stem.lower()) if t}
    for platform, names in _PLATFORM_NAME_TOKENS:
        if tokens & set(names):
            return platform
    return None


def _cookie_search_dirs():
    """Папки универсального поиска кук (в порядке приоритета):
    папка настроек rex.vdl (+ её подпапка cookies в pip-режиме), папка
    скрипта (legacy), Загрузки/Документы/Рабочий стол пользователя и
    каталоги из PATH - файлы из Загрузок и Документов тоже находятся
    (репорт 2026-12-23)."""
    dirs = [Path(APP_DIR)]
    if COOKIES_DIR:
        dirs.append(Path(COOKIES_DIR))
    if not IS_PIP:
        try:
            dirs.append(Path(__file__).resolve().parent.parent)
        except OSError:
            pass
    home = Path.home()
    dirs.extend([home / 'Downloads', home / 'Documents', home / 'Desktop'])
    for part in (os.environ.get('PATH') or '').split(os.pathsep):
        p = Path(part)
        if p.is_dir():
            dirs.append(p)
    seen, result = set(), []
    for d in dirs:
        try:
            key = d.resolve()
        except OSError:
            continue
        if key not in seen:
            seen.add(key)
            result.append(d)
    return result


# Кэш универсального поиска на сеанс (сброс - reset_discovery_cache())
_candidates_cache = {}


def reset_discovery_cache():
    """Сбрасывает кэш универсального поиска кук (для тестов)."""
    _candidates_cache.clear()


# --- Свежесть куки-файла по содержимому, без обращения к сайту (репорт
# 2026-12-27): формат Netscape хранит дату экспирации каждой куки - по ней
# сортируем кандидатов и показываем состояние файла в журнале. Настоящую
# валидность знает только сайт (токены могут быть отозваны) - это оценка. ---
def cookie_file_freshness(path):
    """
    Свежесть куки-файла по содержимому (даты экспирации Netscape):
    (всего кук, с датой, истекших, самая поздняя экспирация, epoch-секунды).
    Сессионные куки (экспирация 0) не считаются истекшими и не имеют даты;
    при ошибке чтения - нули.
    """
    total = dated = expired = 0
    newest = 0
    try:
        now = time.time()
        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith('#') or '\t' not in line:
                    continue
                parts = line.split('\t')
                if len(parts) < 6:
                    continue
                total += 1
                try:
                    exp = int(float(parts[4]))
                except (ValueError, OverflowError):
                    # «inf» и гигантские числа: int(float('inf')) даёт
                    # OverflowError (репорт 2026-12-29) - строка не датирована
                    continue
                if exp <= 0:
                    continue
                dated += 1
                if exp < now:
                    expired += 1
                if exp > newest:
                    newest = exp
    except OSError:
        pass
    return total, dated, expired, newest


# --- Дата по unix-времени без ограничений локальной ОС (репорт
# 2026-12-29): экспирации кук приходят из файлов пользователя и бывают
# сколь угодно большими («куки навсегда» - год 9999 и далее). На Windows
# time.localtime поддерживает примерно 1970..3000 и за пределами
# поднимает OSError 22 - из-за одной такой куки (в файле, извлечённом из
# Firefox) падал весь перебор кандидатов с «Непредвидённая ошибка».
# Значения вне надёжного диапазона localtime считаем вручную, через
# арифметику datetime (она от ОС не зависит). ---
_LOCALTIME_SAFE_MAX = 32535215999   # 3000-12-31 23:59:59 UTC - предел MSVC localtime
_DATETIME_MAX_TS = 253402300799    # 9999-12-31 23:59:59 UTC - предел datetime


def format_unix_date(ts):
    """Дата «ГГГГ-ММ-ДД» по unix-времени; не поднимает исключений ни при
    каких входных значениях (см. комментарий выше)."""
    try:
        ts = int(ts)
    except (TypeError, ValueError, OverflowError):
        return '?'
    if 0 <= ts <= _LOCALTIME_SAFE_MAX:
        try:
            return time.strftime('%Y-%m-%d', time.localtime(ts))
        except (OSError, OverflowError, ValueError):
            pass  # страховка: вдруг локальный libc строже расчётного предела
    if ts > _DATETIME_MAX_TS:
        return '9999-12-31+'           # «куки навсегда» - позже диапазона дат
    try:
        offset = datetime.now().astimezone().utcoffset()
        shift = int(offset.total_seconds()) if offset else 0
    except (OSError, ValueError):
        shift = 0
    try:
        return (datetime(1970, 1, 1) + timedelta(seconds=ts + shift)).strftime('%Y-%m-%d')
    except OverflowError:
        # значение на самой границе диапазона (год 9999) со сдвигом пояса
        return '9999-12-31' if ts > 0 else '?'


def describe_cookie_freshness(path):
    """Короткое описание свежести куки-файла для консоли/журнала.
    Не поднимает исключений ни при каком содержимом файла (репорт
    2026-12-29: дата экспирации за пределами localtime Windows
    выбивала из работы весь перебор кандидатов кук)."""
    try:
        total, dated, expired, newest = cookie_file_freshness(path)
        if not total:
            return 'куки не прочитаны'
        parts = [f'{total} кук']
        if dated:
            parts.append(f'{expired} истекли' if expired else 'все даты живы')
            if newest:
                parts.append('свежесть до ' + format_unix_date(newest))
        else:
            parts.append('только сессионные, без дат')
        return ', '.join(parts)
    except Exception as e:
        log_debug(f'describe_cookie_freshness: не удалось описать {path}: {e!r}')
        return 'свежесть не описана'


# --- Запоминание последнего рабочего куки-файла (репорт 2026-12-27):
# файлов может быть несколько в разных местах - успешный запоминаем в
# TECH_DIR/cookies_last.json и начинаем с него следующий запуск. ---
_LAST_COOKIES_FILE = TECH_DIR / 'cookies_last.json'


def remember_working_cookie(platform, path):
    """Запоминает файл кук, прошедший проверку, для следующих запусков."""
    try:
        data = {}
        if _LAST_COOKIES_FILE.is_file():
            data = json.loads(_LAST_COOKIES_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            data = {}
        if data.get(platform) == str(path):
            return
        data[platform] = str(path)
        _LAST_COOKIES_FILE.parent.mkdir(parents=True, exist_ok=True)
        _LAST_COOKIES_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    except (OSError, ValueError) as e:
        log_debug(f"remember_working_cookie: не удалось записать {path}: {e}")


def forget_working_cookie(platform):
    """Забывает запомненный файл кук платформы (файл отклонён по авторизации)."""
    try:
        if not _LAST_COOKIES_FILE.is_file():
            return
        data = json.loads(_LAST_COOKIES_FILE.read_text(encoding='utf-8'))
        if isinstance(data, dict) and platform in data:
            data.pop(platform, None)
            _LAST_COOKIES_FILE.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding='utf-8')
    except (OSError, ValueError) as e:
        log_debug(f"forget_working_cookie: не удалось обновить cookies_last.json: {e}")


def get_last_working_cookie(platform):
    """Путь к последнему рабочему файлу кук платформы, если он ещё существует."""
    try:
        if _LAST_COOKIES_FILE.is_file():
            data = json.loads(_LAST_COOKIES_FILE.read_text(encoding='utf-8'))
            p = data.get(platform) if isinstance(data, dict) else None
            if p and Path(p).is_file():
                return str(Path(p).resolve())
    except (OSError, ValueError):
        pass
    return None


def _cookie_fresh_sort_key(entry):
    """Ключ сортировки кандидатов: свежие по экспирациям вперёд, затем
    дата изменения файла, приоритет папки и каноничность имени."""
    priority, canonical, path = entry
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0
    return (-cookie_file_freshness(path)[3], -mtime, priority, canonical)


def discover_cookie_candidates():
    """
    Все куки-файлы каждой платформы, найденные универсальным поиском
    (те же папки и правила, что раньше), отсортированные по свежести
    содержимого - самая поздняя экспирация Netscape вперёд (репорт
    2026-12-27: файлов может быть несколько, начинать стоит с самого
    свежего). Возвращает {платформа: [пути]}.
    """
    if _candidates_cache:
        return {k: list(v) for k, v in _candidates_cache.items()}
    found = {}  # платформа -> [(priority, is_canonical, path)]
    for priority, directory in enumerate(_cookie_search_dirs()):
        try:
            entries = list(directory.glob('*.txt'))
        except OSError:
            continue
        for path in entries:
            if 'cookie' not in path.stem.lower():
                continue
            platform = _detect_platform_by_content(path) or _detect_platform_by_name(path)
            if not platform:
                continue
            canonical = 0 if path.stem.lower().startswith('cookies_') else 1
            found.setdefault(platform, []).append((priority, canonical, path))
    result = {}
    for platform, items in found.items():
        items.sort(key=_cookie_fresh_sort_key)
        result[platform] = [str(p) for _, _, p in items]
    _candidates_cache.update({k: list(v) for k, v in result.items()})
    return dict(result)


def _cookie_candidates(platform, cookie_file):
    """
    Кандидаты-файлы кук платформы в порядке проверки: последний рабочий
    (cookies_last.json) -> канонический (как передан вызывающим) ->
    найденные универсальным поиском (свежие вперёд). Дубли исключаются.
    """
    seen, result = [], []

    def add(p):
        if not p:
            return
        try:
            key = str(Path(p).resolve())
        except OSError:
            return
        if key in seen or not Path(p).is_file():
            return
        seen.append(key)
        result.append(key)

    add(get_last_working_cookie(platform))
    add(cookie_file)
    for p in discover_cookie_candidates().get(platform, []):
        add(p)
    return result


def default_cookie_path(platform: str) -> str:
    """Путь, куда сохраняются куки, полученные из браузера:
    legacy - каноническое имя рядом со скриптом (как раньше, задаёт
    вызывающий); pip - папка cookies внутри папки настроек rex.vdl,
    чтобы не писать в текущую папку запуска."""
    if IS_PIP and COOKIES_DIR:
        return str(Path(COOKIES_DIR) / f"cookies_{PLATFORM_FILE_KEYS.get(platform, platform)}.txt")
    return f"cookies_{PLATFORM_FILE_KEYS.get(platform, platform)}.txt"


def _is_appbound_error(msg: str) -> bool:
    """True, если браузер не отдал куки из-за App-Bound Encryption (Chromium 127+)."""
    msg = msg.lower()
    return ('key for cookie decryption' in msg
            or 'dpapi' in msg
            or 'mac check failed' in msg
            or 'app-bound' in msg
            or 'appbound' in msg)


class CookieAuthFatalError(DownloadError):
    """Авторизация обязательна, а рабочие куки автоматически получить не удалось.

    Наследует DownloadError, чтобы существующие обработчики не считали ошибку
    «непредвиденной», но отличается от обычных ошибок загрузки: бот-чек
    YouTube привязан к сессии/IP, поэтому оставшиеся видео пакета упадут так
    же. Получив её, цикл плейлиста должен остановиться с подсказкой, а не
    «пропускать» каждое видео по кругу (репорт пользователя 2026-12-21:
    просроченные куки Firefox давали три одинаковых отказа подряд).
    """


def is_network_error(text: str) -> bool:
    """True, если текст ошибки похож на сетевой сбой (обрыв соединения,
    таймаут, недоступность), а не на отказ кук: при сетевом сбое перекачка
    и проверка кук бессмысленны (репорт 2026-12-27: обрыв 10054 уходил в
    проверку кук, она падала о тот же мёртвый канал - и поднимала
    «фатальную авторизацию» при живых куках)."""
    t = (text or "").lower()
    return any(x in t for x in (
        "connection reset", "connectionreset", "connection aborted",
        "connection refused", "connectionrefused", "timed out", "timeout",
        "transporterror", "10054", "10060", "10061", "no route to host",
        "name resolution", "temporary failure", "network is unreachable",
        "incompleteread", "max retries exceeded",
    ))


def _is_auth_reason(reason: str) -> bool:
    """True, если отказ проверки кук похож на требование авторизации/бот-чек
    (а не на сетевой сбой: тогда куки ни при чём и остановка не нужна).
    ВАЖНО: проверяем точные формулировки возрастного ограничения -
    короткий токен «age» ловил «...API p-age» в сетевых ошибках и
    поднимал ложную «фатальную авторизацию» (репорт 2026-12-27)."""
    t = (reason or "").lower()
    if is_network_error(t):
        return False
    return any(x in t for x in (
        "bot", "sign in", "login", "log in", "unauthorized",
        "403", "private", "members",
        "age-restricted", "age restricted", "confirm your age",
    ))


def _manual_export_hint(platform: str) -> str:
    """Единый текст подсказки о ручном экспорте кук (папка зависит от режима:
    legacy - рядом со скриптом, pip - папка настроек rex.vdl)."""
    target = Path(default_cookie_path(platform))
    if not target.is_absolute():
        # legacy: каноническое имя относительно папки скрипта
        target = Path(__file__).resolve().parent.parent / target
    return (
        f"Как получить куки вручную:\n"
        f"  1) Установите расширение «Get cookies.txt LOCALLY» (Chrome/Edge/Firefox);\n"
        f"  2) Залогиньтесь на {platform.capitalize()} в этом браузере и экспортируйте куки\n"
        f"     в формате Netscape (файл .txt);\n"
        f"  3) Сохраните файл как:\n"
        f"     {target}\n"
        f"     (или в Загрузки/Документы - файл найдётся универсальным поиском)\n"
        f"     и запустите скачивание снова - файл будет проверен и использован."
    )


def _strip_ansi(text: str) -> str:
    """Убирает ANSI-управляющие последовательности (цветовые коды сообщений yt-dlp)."""
    return re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text or '')


def cookie_file_is_valid(platform: str, cookie_path: str, test_url: str = None,
                         return_reason: bool = False):
    """
    Проверяет, «жив» ли куки-файл по реальной ссылке (например, на видео).
    Если test_url не задан, используется главная страница платформы.
    return_reason=True: возвращает (bool, причина_отказа|None) - нужно,
    чтобы отличить просроченную авторизацию от сетевого сбоя.
    """
    # --- Быстрая проверка формата: JSON-экспорты yt-dlp не читает ---
    try:
        with open(cookie_path, 'r', encoding='utf-8', errors='replace') as fh:
            head = fh.read(256).lstrip()
        if head[:1] in ('{', '['):
            print(Fore.RED + f"Файл {cookie_path} сохранён в формате JSON - yt-dlp читает только Netscape-формат. "
                  "Экспортируйте куки расширением «Get cookies.txt LOCALLY»." + Style.RESET_ALL)
            log_debug(f"cookie_file_is_valid: {cookie_path} - JSON вместо Netscape, yt-dlp не проверялся.")
            return (False, "файл в формате JSON вместо Netscape") if return_reason else False
    except OSError:
        pass
    if not test_url:
        # Если не указана тестовая ссылка — используем главную страницу платформы
        test_url = "https://www.youtube.com" if platform == "youtube" else "https://www.facebook.com"
    try:
        opts = {
            "quiet": True,
            "skip_download": True,
            "cookiefile": cookie_path,
            # без встроенных повторов yt-dlp: сетевой сбой не должен заваливать
            # терминал сериями Retrying при каждой проверке кук (репорт
            # 2026-12-27) - сетевые отказы обрабатывает вызывающий
            "retries": 0,
        }
        # process=False: проверяем только успешность извлечения с куками.
        # Полная обработка запускает выбор форматов, и залогиненная сессия
        # без PO-токена (YouTube отдаёт пустой список форматов) давала ложное
        # "Requested format is not available" - так «отклонялись» рабочие куки.
        with yt_dlp.YoutubeDL(add_js_runtime(opts)) as ydl:
            info = ydl.extract_info(test_url, download=False, process=False)
        if isinstance(info, dict) and 'entries' not in info and not info.get('formats'):
            print(Fore.YELLOW +
                  "    Примечание: куки приняты, но yt-dlp не получил список форматов "
                  "(YouTube не всегда отдаёт потоки залогиненной сессии без PO-токена; "
                  "при скачивании yt-dlp попробует другие клиенты)." + Style.RESET_ALL)
            log_debug("cookie_file_is_valid: извлечение с куками прошло, но список форматов пуст.")
        return (True, None) if return_reason else True
    except DownloadError as e:
        # Показываем реальную причину отказа - без неё «не прошёл проверку» неинформативно
        reason = _strip_ansi(str(e).strip())
        if len(reason) > 300:
            reason = reason[:300] + '…'
        print(Fore.YELLOW + f"    Куки отклонены, причина: {reason}" + Style.RESET_ALL)
        log_debug(f"cookie_file_is_valid: куки отклонены: {reason}")
        return (False, reason) if return_reason else False
    except Exception as e:
        print(Fore.YELLOW + "    Куки не проверены из-за непредвиденной ошибки (подробности в debug.log)." + Style.RESET_ALL)
        log_debug(f"cookie_file_is_valid: непредвиденная ошибка:\n{traceback.format_exc()}")
        return (False, str(e)) if return_reason else False

def save_cookies_to_netscape_file(cj: http.cookiejar.CookieJar, filename: str):
    """
    Сохраняет объект CookieJar в файл Netscape-формата, который может быть использован yt-dlp.
    """
    try:
        # Создаём объект MozillaCookieJar для сохранения в Netscape-формате
        mozilla_cj = http.cookiejar.MozillaCookieJar(filename)
        # pip-режим: папка настроек может ещё не существовать
        try:
            Path(filename).parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        # Перебираем куки и добавляем их в объект
        for cookie in cj:
            mozilla_cj.set_cookie(cookie)
        # Сохраняем куки в файл
        mozilla_cj.save(ignore_discard=True, ignore_expires=True)
        print(Fore.GREEN + f"Куки успешно сохранены в файл: {filename}" + Style.RESET_ALL)
        log_debug(f"Куки успешно сохранены в файл: {filename}")
        return True
    except Exception as e:
        # В случае ошибки — выводим причину и логируем
        print(Fore.RED + f"Ошибка при сохранении куков в файл {filename}: {e}" + Style.RESET_ALL)
        log_debug(f"Ошибка при сохранении куков в файл {filename}:\n{traceback.format_exc()}")
        return False

def get_cookies_for_platform(platform: str, cookie_file: str, url: str = None, force_browser: bool = False) -> str | None:
    """
    Пытается получить куки: сначала перебирает файлы (последний рабочий ->
    канонический -> найденные поиском, свежие вперёд), затем браузер.
    Возвращает путь к файлу куков, если куки успешно получены/загружены, иначе None.
    Свежие куки из браузера сразу валидируются: в браузере может остаться та же
    просроченная сессия. Если рабочие куки не получены, но авторизация уже
    требовалась (файлы/свежие куки отклонены по авторизационной причине),
    поднимается CookieAuthFatalError - вызывающий должен остановить пакетную
    обработку с подсказкой, а не перебирать видео с заведомо нерабочими куками.
    Сетевой сбой (обрыв/таймаут) авторизацией не считается: текущий файл
    возвращается без перекачки кук (репорт 2026-12-27).
    Safari на MacOS не поддерживается.
    """
    # 0. Кандидаты для проверки: последний рабочий -> канонический ->
    # найденные поиском (свежие по экспирациям вперёд). Файлов может быть
    # несколько в разных местах - перебираем по очереди, пока какой-нибудь
    # не пройдёт проверку (репорт 2026-12-27).
    # Цель СОХРАНЕНИЯ кук из браузера - канонический файл (в pip - папка
    # настроек rex.vdl, в legacy - рядом со скриптом): пользовательские
    # экспорты в Загрузках не перезаписываем.
    candidates = _cookie_candidates(platform, cookie_file)
    save_target = Path(default_cookie_path(platform))
    if not save_target.is_absolute():
        save_target = Path(__file__).resolve().parent.parent / save_target
    save_target = str(save_target)
    log_debug(f"get_cookies_for_platform: кандидаты кук: {candidates}")

    # 1. Перебор файлов кук; сетевой сбой = куки НЕ отклонены
    need_auth = False    # авторизация уже требовалась и провалилась
    if not force_browser and candidates:
        for idx, cand in enumerate(candidates):
            print(Fore.CYAN + f"Проверка валидности куки-файла {cand} для {platform.capitalize()}... "
                  f"({describe_cookie_freshness(cand)})" + Style.RESET_ALL)
            log_debug(f"[LOG] Проверка куки-файла: {cand} для платформы {platform} "
                      f"по ссылке {url}; свежесть: {describe_cookie_freshness(cand)}")
            ok, reason = cookie_file_is_valid(platform, cand, test_url=url,
                                              return_reason=True)
            if ok:
                print(Fore.CYAN + f"Куки-файл {cand} валиден, используем для {platform.capitalize()}." + Style.RESET_ALL)
                log_debug(f"Файл куков '{cand}' существует и прошёл проверку. Используем его.")
                remember_working_cookie(platform, str(Path(cand).resolve()))
                return str(Path(cand).resolve())
            if is_network_error(reason):
                # Проверка упала о сеть, а не об авторизацию: куки не отклонены.
                # Возвращаем файл как есть - повтор попытки скачивания разберётся,
                # когда сеть оживёт (репорт 2026-12-27: обрыв 10054 раньше
                # трактовался как отказ кук и завершал сеанс).
                print(Fore.YELLOW + f"    Сеть недоступна - куки {Path(cand).name} не проверены, "
                      f"оставляем их и повторим попытку скачивания." + Style.RESET_ALL)
                log_debug(f"Проверка кук {cand} не удалась из-за сети (куки не отклонены): {reason}")
                return str(Path(cand).resolve())
            if _is_auth_reason(reason):
                need_auth = True
                forget_working_cookie(platform)
            more = idx + 1 < len(candidates)
            print(Fore.YELLOW + f"[!] Файл {cand} не прошёл проверку - "
                  + ("пробуем следующий куки-файл…" if more else "пробуем свежие куки из браузера…")
                  + Style.RESET_ALL)
            log_debug(f"Файл {cand} не прошёл проверку (причина: {reason}). "
                      f"Кандидатов осталось: {len(candidates) - idx - 1}, "
                      f"переходим к извлечению из браузера, авторизация обязательна: {need_auth}")
    elif candidates:
        # force_browser: файлы есть, но пропускаем их проверку
        print(Fore.CYAN + "Принудительный режим: пропускаем проверку и извлекаем куки из браузера." + Style.RESET_ALL)

    # 2. Попытка извлечь куки из браузера
    if state.system == "darwin":
        print(Fore.YELLOW + "Safari не поддерживается для автоматического получения куков. Используйте Chrome или Firefox, либо экспортируйте куки вручную." + Style.RESET_ALL)
    # На Windows Chrome/Edge защищают куки App-Bound Encryption (Chromium 127+):
    # расшифровать их сторонней программой нельзя в принципе. Чтобы не тратить
    # по 6-11 секунд на заведомо безнадёжные попытки, идём сразу в Firefox,
    # а если его нет/не вышло - сразу подсказка о ручном экспорте.
    if state.system == "windows":
        browsers_to_try = ['firefox']
        skipped_hint = ("Chrome и Edge пропущены: их куки защищены App-Bound Encryption "
                        "(Chromium 127+), автоматическое извлечение невозможно.")
    else:
        browsers_to_try = ['chrome', 'edge', 'firefox']
        skipped_hint = None
    browser_functions = {
        'chrome': browser_cookie3.chrome,
        'edge': browser_cookie3.edge,
        'firefox': browser_cookie3.firefox,
    }

    # Словарь доменов для каждой платформы
    platform_domains = {
        'youtube':  ['youtube.com', 'google.com'],  # fallback
        'facebook': ['facebook.com'],
        'vimeo':    ['vimeo.com'],
        'rutube':   ['rutube.ru'],
        'vk':       ['vk.com'],
        'telegram': ['t.me', 'telegram.me'], 
    }

    print(Fore.YELLOW + "Примечание: Для автоматического получения куков из браузера (Chrome/Firefox), "
          "убедитесь, что он закрыт или неактивен." + Style.RESET_ALL)

    # Получаем список доменов для текущей платформы
    domains = platform_domains.get(platform, [])
    extracted_cj = None

    # Перебираем браузеры для попытки извлечения куков
    for browser in browsers_to_try:
        try:
            print(Fore.GREEN + f"Пытаемся получить куки для {platform.capitalize()} из браузера ({browser})." + Style.RESET_ALL)
            log_debug(f"Попытка получить куки для {platform.capitalize()} из браузера: {browser}")

            # Перебираем домены, пробуем получить куки
            for domain in domains:
                log_debug(f"Пробуем домен {domain} в {browser}")
                extracted_cj = browser_functions[browser](domain_name=domain)
                if extracted_cj:
                    break

            # Если удалось получить куки — сохраняем их в файл
            if extracted_cj:
                print(Fore.GREEN + f"Куки для {platform.capitalize()} успешно получены из {browser.capitalize()}." + Style.RESET_ALL)
                log_debug(f"Куки для {platform.capitalize()} успешно получены из {browser.capitalize()}.")
                if not save_cookies_to_netscape_file(extracted_cj, save_target):
                    print(Fore.RED + "Не удалось сохранить извлеченные куки в файл. Пробуем следующий браузер…" + Style.RESET_ALL)
                    log_debug("Не удалось сохранить извлеченные куки в файл.")
                    continue
                saved_path = str(Path(save_target).resolve())
                # --- Валидация свежих кук (репорт пользователя 2026-12-21) ---
                # В браузере могла остаться та же просроченная сессия, что и в
                # старом файле. Раньше свежий файл возвращался без проверки, и
                # весь плейлист потом падал на бот-чеке с нерабочими куками.
                print(Fore.CYAN + f"Проверка свежих кук из {browser.capitalize()}..." + Style.RESET_ALL)
                ok, reason = cookie_file_is_valid(platform, save_target, test_url=url,
                                                  return_reason=True)
                if ok:
                    log_debug("Свежие куки прошли проверку, используем их.")
                    remember_working_cookie(platform, saved_path)
                    return saved_path
                if is_network_error(reason):
                    # Сеть недоступна - свежие куки не проверены, но и не
                    # отклонены: используем их, повтор попытки всё покажет
                    print(Fore.YELLOW + "    Сеть недоступна - свежие куки не проверены, "
                          "используем их и повторим попытку скачивания." + Style.RESET_ALL)
                    log_debug(f"Проверка свежих кук не удалась из-за сети: {reason}")
                    remember_working_cookie(platform, saved_path)
                    return saved_path
                print(Fore.YELLOW + f"    Свежие куки из {browser.capitalize()} не прошли проверку." + Style.RESET_ALL)
                log_debug(f"Свежие куки из {browser} отклонены: {reason}")
                if _is_auth_reason(reason):
                    need_auth = True   # сессия браузера просрочена — переходим к подсказке
                continue               # пробуем следующий браузер, если он есть

        except BrowserCookieError as e:
            # Ошибка специфична для browser_cookie3 — выводим причину
            if browser in ('chrome', 'edge') and _is_appbound_error(str(e)):
                print(Fore.YELLOW +
                      f"    {browser.capitalize()} защищает куки App-Bound Encryption (браузеры на Chromium 127+): "
                      "расшифровать их сторонней программой нельзя ни при открытом, ни при закрытом браузере. "
                      "Экспортируйте куки расширением вручную (подсказка ниже)." + Style.RESET_ALL)
            print(Fore.RED + f"Не удалось получить куки из браузера ({browser}) для {platform.capitalize()}: {e}" + Style.RESET_ALL)
            log_debug(f"BrowserCookieError при получении куков из {browser} для {platform.capitalize()}:\n{traceback.format_exc()}")
        except Exception as e:
            # Общая ошибка — выводим причину
            print(Fore.RED + f"Произошла непредвиденная ошибка при попытке получить куки из {browser} для {platform.capitalize()}: {e}" + Style.RESET_ALL)
            log_debug(f"Общая ошибка при получении куков из {browser} для {platform.capitalize()}:\n{traceback.format_exc()}")

    # Ни один источник не дал рабочих кук.
    if need_auth:
        # Авторизация обязательна (файлы уже не прошли проверку по
        # авторизационной причине и/или свежие куки браузера отклонены тем же
        # образом): продолжать бессмысленно, каждое видео упадёт на бот-чеке.
        # Останавливаемся с подсказкой — исключение прерывает пакетную обработку.
        hint = _manual_export_hint(platform)
        log_debug(f"Рабочие куки не получены, авторизация обязательна. Остановка.\n{hint}")
        raise CookieAuthFatalError(
            f"Видео требует авторизации, а рабочие куки автоматически получить не удалось.\n{hint}")
    if skipped_hint:
        print(Fore.YELLOW + skipped_hint + Style.RESET_ALL)
    print("\n" + Fore.YELLOW +
          f"Не удалось автоматически получить куки для {platform.capitalize()}.\n"
          + _manual_export_hint(platform)
          + Style.RESET_ALL + "\n")
    log_debug(f"Автоматическое получение куков для {platform.capitalize()} не удалось.")
    return None

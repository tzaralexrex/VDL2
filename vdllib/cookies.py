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
from urllib.parse import urlparse

from . import state
from .deps import BrowserCookieError, DownloadError, Fore, Style, add_js_runtime, browser_cookie3, yt_dlp
from .logger import log_debug
from .modes import APP_DIR, COOKIES_DIR, IS_PIP, TECH_DIR
from .netcall import run_interruptible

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


# --- Домены куки-файла (1.11.6, репорт 2027-01-01) ---
# Куки для сайта вне списка платформ ищутся по ДОМЕНУ ссылки: из поля «домен»
# строк Netscape и из имени файла вида «vimeo.com_cookies.txt» (дефолтное
# имя расширения «Get cookies.txt LOCALLY»). Раньше поиск работал только
# для шести известных платформ - файлы для остальных сайтов не находились
# вовсе. Совпадение доменов - лишь КАНДИДАТ: настоящую годность проверяет
# валидация по ссылке (cookie_file_is_valid).
_NAME_DOMAIN_RE = re.compile(r'^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$')


def _collect_cookie_domains(path: Path):
    """Все домены куки-файла: из поля «домен» строк Netscape + из имени
    (vimeo.com_cookies.txt -> vimeo.com). Не поднимает исключений."""
    domains = set()
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith('#') or '\t' not in line:
                    continue
                domain = line.split('\t', 1)[0].strip().lstrip('.').lower()
                if domain:
                    domains.add(domain)
    except OSError:
        pass
    for part in path.stem.lower().split('_'):
        part = part.strip().strip('.')
        if part and _NAME_DOMAIN_RE.fullmatch(part):
            domains.add(part)
    return domains


def _domain_matches(host: str, domain: str) -> bool:
    """Домен куки-файла подходит хосту ссылки: vimeo.com покрывает и
    player.vimeo.com, и наоборот (щедро - точный фильтр делает валидация)."""
    host = (host or '').strip().lstrip('.').lower()
    domain = (domain or '').strip().lstrip('.').lower()
    if not host or not domain:
        return False
    if host.startswith('www.'):
        host = host[4:]
    if domain.startswith('www.'):
        domain = domain[4:]
    return host == domain or host.endswith('.' + domain) or domain.endswith('.' + host)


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


# Кэш универсального поиска на сеанс (сброс - reset_discovery_cache()).
# 1.11.6 (репорт 2027-01-01, сеанс 22:46): кэш был «один раз на сеанс» -
# первый поиск (обычно youtube) заполнял его, и куки, СОХРАНЁННЫЕ позже
# в том же сеансе (пользователь получил подсказку об экспорте, сохранил
# файл и ввёл ссылку заново), не находились до перезапуска скрипта.
# Теперь каждая папка кэшируется по НАБОРУ (путь, mtime) своих файлов:
# появление/удаление/перезапись файла меняет набор - папка перечитывается
# (перечитывается только изменившаяся папка), так что новый файл виден сразу.
# (Набор файлов надёжнее mtime самой папки: не все файловые системы
# обновляют его при создании файла.)
_dir_scan_cache = {}         # папка -> (набор (путь, mtime), [(путь, платформа, домены, каноничность)])
_discovery_snapshot = None   # (сводный ключ, ({платформа: [пути]}, {домен: [пути]}))


def reset_discovery_cache():
    """Сбрасывает кэш универсального поиска кук (для тестов)."""
    global _discovery_snapshot
    _dir_scan_cache.clear()
    _discovery_snapshot = None


def _scan_search_dir(directory):
    """Файлы папки с «cookie» в имени + их платформа и домены.
    Кэшируется по набору (путь, mtime) файлов - см. комментарий у
    _dir_scan_cache. Возвращает (состояние_папки, записи)."""
    try:
        key = str(directory.resolve())
    except OSError:
        return (), []
    try:
        paths = [p for p in directory.glob('*.txt') if 'cookie' in p.stem.lower()]
    except OSError:
        return (), []
    stated = []
    for p in paths:
        try:
            stated.append((str(p), p.stat().st_mtime))
        except OSError:
            stated.append((str(p), 0.0))
    state = tuple(sorted(stated))
    hit = _dir_scan_cache.get(key)
    if hit is not None and hit[0] == state:
        return state, hit[1]
    entries = []
    for p in paths:
        platform = _detect_platform_by_content(p) or _detect_platform_by_name(p)
        domains = _collect_cookie_domains(p)
        canonical = 0 if p.stem.lower().startswith('cookies_') else 1
        entries.append((p, platform, domains, canonical))
    _dir_scan_cache[key] = (state, entries)
    return state, entries


def _discovery_data():
    """Снимок универсального поиска: ({платформа: [пути по свежести]},
    {домен: [пути]}). Пересобирается, когда изменилась хоть одна папка
    поиска (файл сохранили/удалили/перезаписали посреди сеанса)."""
    global _discovery_snapshot
    dirs = _cookie_search_dirs()
    combined = []
    for d in dirs:
        try:
            key = str(d.resolve())
        except OSError:
            continue
        state, entries = _scan_search_dir(d)
        combined.append((key, state, entries))
    state_key = tuple((k, s) for k, s, _ in combined)
    if _discovery_snapshot is not None and _discovery_snapshot[0] == state_key:
        return _discovery_snapshot[1]
    found = {}       # платформа -> [(priority, canonical, path)]
    domain_map = {}  # домен -> {пути}
    for idx, (key, state, entries) in enumerate(combined):
        for path, platform, domains, canonical in entries:
            if platform:
                found.setdefault(platform, []).append((idx, canonical, path))
            for d in domains:
                domain_map.setdefault(d, set()).add(path)
    result = {}
    for platform, items in found.items():
        items.sort(key=_cookie_fresh_sort_key)
        result[platform] = [str(p) for _, _, p in items]
    _discovery_snapshot = (state_key, (result, domain_map))
    return _discovery_snapshot[1]


def discover_cookie_candidates():
    """
    Все куки-файлы каждой платформы, найденные универсальным поиском
    (те же папки и правила, что раньше), отсортированные по свежести
    содержимого - самая поздняя экспирация Netscape вперёд (репорт
    2026-12-27: файлов может быть несколько, начинать стоит с самого
    свежего). Возвращает {платформа: [пути]}.
    """
    return {k: list(v) for k, v in _discovery_data()[0].items()}


def cookie_candidates_for_url(url):
    """
    Куки-файлы универсального поиска, подходящие ДОМЕНУ ссылки (1.11.7):
    та же доменная логика, что у _cookie_candidates, но БЕЗ валидации и
    браузера - лёгкая подборка для мест, где куки лишь вспомогательная
    попытка (fallback-режим: обойти 403 при получении HTML страницы).
    Свежие по дате изменения - вперёд; дубликаты (разные папки) убраны.
    Раньше fallback брал куки только из текущей папки и не видел файлы,
    сохранённые в Загрузки/Документы (непоследовательность с 1.11.6).
    """
    try:
        host = (urlparse(url).hostname or '').lower()
    except ValueError:
        host = ''
    if not host:
        return []
    _, domain_map = _discovery_data()
    found = {}
    for d, paths in domain_map.items():
        if not _domain_matches(host, d):
            continue
        for p in paths:
            try:
                key = str(Path(p).resolve())
            except OSError:
                continue
            found[key] = p
    def _mtime_key(p):
        try:
            return -Path(p).stat().st_mtime
        except OSError:
            return 0
    return sorted(found.values(), key=_mtime_key)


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
# TECH_DIR/cookies_last.json и начинаем с него следующий запуск. Вместе с
# путём храним время использования (репорт 2026-12-29): yt-dlp при каждом
# использовании сам обновляет файл кук, поэтому «свежесть по дате
# изменения» рабочий файл перекрывает сам себя - ориентиром служит
# сохранённый момент: файлы, изменённые ПОСЛЕ него, - свежие экспорты
# пользователя, они идут в переборе первыми. Формат:
#   {"платформа": {"path": ..., "used_at": <epoch>}}
# (старый формат {"платформа": "путь"} тоже читается - без времени). ---
_LAST_COOKIES_FILE = TECH_DIR / 'cookies_last.json'


def remember_working_cookie(platform, path):
    """Запоминает файл кук, прошедший проверку, для следующих запусков:
    путь + время использования (для приоритета свежих экспортов)."""
    try:
        data = {}
        if _LAST_COOKIES_FILE.is_file():
            data = json.loads(_LAST_COOKIES_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            data = {}
        data[platform] = {'path': str(path), 'used_at': int(time.time())}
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


def _last_cookie_state(platform):
    """(путь, epoch-время последнего использования) рабочего файла кук
    платформы либо (None, None). Понимает и старый формат без времени."""
    try:
        if _LAST_COOKIES_FILE.is_file():
            data = json.loads(_LAST_COOKIES_FILE.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                entry = data.get(platform)
                if isinstance(entry, dict):
                    p, used_at = entry.get('path'), entry.get('used_at')
                    if p and Path(p).is_file():
                        if not isinstance(used_at, (int, float)) or isinstance(used_at, bool):
                            used_at = None
                        return str(Path(p).resolve()), used_at
                elif isinstance(entry, str) and Path(entry).is_file():
                    return str(Path(entry).resolve()), None
    except (OSError, ValueError):
        pass
    return None, None


def get_last_working_cookie(platform):
    """Путь к последнему рабочему файлу кук платформы, если он ещё существует."""
    return _last_cookie_state(platform)[0]


def _cookie_fresh_sort_key(entry):
    """Ключ сортировки кандидатов: свежие по экспирациям вперёд, затем
    дата изменения файла, приоритет папки и каноничность имени."""
    priority, canonical, path = entry
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0
    return (-cookie_file_freshness(path)[3], -mtime, priority, canonical)


def _cookie_candidates(platform, cookie_file, url=None):
    """
    Кандидаты-файлы кук платформы в порядке проверки (репорт 2026-12-29):
      1) свежие экспорты - файлы, изменённые ПОСЛЕ последнего использования
         кук (пользователь сохранил новые куки перед сеансом; отличить их от
         автообновления рабочего файла yt-dlp можно только по сохранённому
         в cookies_last.json времени использования), из них новее - раньше;
      2) последний рабочий (гарантированно работал в прошлый сеанс);
      3) канонический (как передан вызывающим);
      4) найденные поиском - свежие по экспирациям вперёд, как раньше
         (репорт 2026-12-27);
      5) по домену ссылки (1.11.6, репорт 2027-01-01) - файлы, чьи домены
         (из строк куков или из имени вида «vimeo.com_cookies.txt»)
         покрывают хост ссылки. Так находятся куки для сайтов вне списка
         платформ, вплоть до generic; свежие по дате изменения - вперёд.
    Дубликаты исключаются.
    """
    last_path, used_at = _last_cookie_state(platform)

    # Собираем все уникальные пути кандидатов с датой изменения каждого
    pool = {}

    def pool_add(p):
        if not p:
            return
        try:
            rp = Path(p).resolve()
        except OSError:
            return
        if not rp.is_file():
            return
        s = str(rp)
        if s in pool:
            return
        try:
            pool[s] = rp.stat().st_mtime
        except OSError:
            pool[s] = 0.0

    pool_add(last_path)
    pool_add(cookie_file)
    discovered = list(discover_cookie_candidates().get(platform, []))
    _, domain_map = _discovery_data()

    # По домену ссылки: подходящие файлы, ещё не вошедшие в список выше
    host = ''
    if url:
        try:
            host = (urlparse(url).hostname or '').lower()
        except ValueError:
            host = ''
    if host:
        known = set(discovered)
        extra = []
        for d, paths in domain_map.items():
            if not _domain_matches(host, d):
                continue
            for p in paths:
                if str(p) not in known:
                    known.add(str(p))
                    extra.append(p)
        if extra:
            def _mtime_key(p):
                try:
                    return -p.stat().st_mtime
                except OSError:
                    return 0
            extra.sort(key=_mtime_key)
            discovered += [str(p) for p in extra]
            log_debug(f"Куки {platform}: по домену ссылки {host} найдены "
                      f"дополнительно: {[str(p) for p in extra]}")
    for p in discovered:
        pool_add(p)

    result = []

    def push(p):
        if p and p not in result:
            result.append(p)

    # 1) свежие экспорты: изменены позже последнего использования кук
    # (+1 c запаса на перезапись файла самим yt-dlp в момент проверки)
    fresh = [p for p, mtime in pool.items()
             if used_at is not None and mtime > used_at + 1]
    fresh.sort(key=lambda p: -pool[p])
    for p in fresh:
        push(p)
    # 2) последний рабочий, 3) канонический (только если файл реально
    #    существует: путь-призрак лишь зря гонял валидацию, а для сайтов
    #    вне списка платформ делал кандидатов «непустыми» и мешал тихому
    #    продолжению без кук)
    push(last_path)
    if cookie_file:
        try:
            cp = str(Path(cookie_file).resolve())
        except OSError:
            cp = None
        if cp and Path(cp).is_file():
            push(cp)
    # 4) остальные - прежний порядок поиска (свежесть экспираций)
    for p in discovered:
        try:
            push(str(Path(p).resolve()))
        except OSError:
            pass
    if fresh:
        log_debug(f"Куки {platform}: свежие экспорты (изменены после последнего "
                  f"использования кук) идут в переборе первыми: {fresh}")
    return result


def default_cookie_path(platform: str) -> str:
    """Путь, куда сохраняются куки, полученные из браузера:
    legacy - каноническое имя рядом со скриптом (как раньше, задаёт
    вызывающий); pip - папка cookies внутри папки настроек rex.vdl,
    чтобы не писать в текущую папку запуска."""
    if IS_PIP and COOKIES_DIR:
        return str(Path(COOKIES_DIR) / f"cookies_{PLATFORM_FILE_KEYS.get(platform, platform)}.txt")
    return f"cookies_{PLATFORM_FILE_KEYS.get(platform, platform)}.txt"


def get_platform_cookies(platform, url=None, canonical=None, force_browser=False):
    """Куки для ЛЮБОЙ платформы - известной (youtube/vimeo/...) или нет,
    вплоть до generic (репорт 2027-01-01, сеанс 22:46: поиск файлов работал
    только для известных платформ, куки остальных сайтов не находились).

    Для известных платформ canonical - прежний канонический файл из карты
    вызывающего (CWD/cookies_yt.txt и т.п.), для остальных -
    default_cookie_path(platform). Сайт вне списка, для которого файлов
    не нашлось (включая поиск по домену ссылки), - молча без кук: браузер
    не дёргаем и подсказками не шумим (большинству сайтов авторизация
    не нужна). В остальном - полный цикл get_cookies_for_platform: перебор
    кандидатов с валидацией, браузер, подсказка при отказе."""
    cookie_file = canonical or default_cookie_path(platform)
    if platform not in PLATFORM_FILE_KEYS and not force_browser:
        if not _cookie_candidates(platform, cookie_file, url):
            log_debug(f"Куки {platform}: файлов не найдено (включая поиск "
                      f"по домену ссылки) — продолжаем без кук")
            return None
    return get_cookies_for_platform(platform, cookie_file, url, force_browser)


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
        "unable to connect", "remote end closed", "remotedisconnected",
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
        # 1.11.6: Vimeo «The web client only works when logged-in» не
        # содержал ни одного из прежних токенов — «авторизация обязательна"
        # оставалась False и вместо чистой остановки с подсказкой
        # гонялись пустые повторы (журнал 2027-01-01 22:46)
        "logged-in", "logged in", "account credentials",
    ))


def _manual_export_hint(platform: str, url: str = None) -> str:
    """Единый текст подсказки о ручном экспорте кук (папка зависит от режима:
    legacy - рядом со скриптом, pip - папка настроек rex.vdl).
    1.11.6: показываем и имя домена сайта - расширение «Get cookies.txt
    LOCALLY» сохраняет файлы как «<домен>_cookies.txt» (репорт 2027-01-01:
    пользователь сохранял куки именно с таким именем), и напоминаем, что
    файл, сохранённый в Загрузки/Документы, находится поиском сразу."""
    target = Path(default_cookie_path(platform))
    if not target.is_absolute():
        # legacy: каноническое имя относительно папки скрипта
        target = Path(__file__).resolve().parent.parent / target
    # Домен сайта - для примера имени и человеческого названия площадки
    domain = None
    for plat, doms in _PLATFORM_DOMAINS:
        if plat == platform:
            domain = doms[0]
            break
    if not domain and url:
        try:
            domain = urlparse(url).hostname
        except ValueError:
            domain = None
    site = domain or platform.capitalize()
    sample = f"{domain}_cookies.txt" if domain else "<домен>_cookies.txt"
    return (
        f"Как получить куки вручную:\n"
        f"  1) Установите расширение «Get cookies.txt LOCALLY» (Chrome/Edge/Firefox);\n"
        f"  2) Залогиньтесь на {site} в этом браузере и экспортируйте куки\n"
        f"     в формате Netscape (файл .txt; имя вида {sample});\n"
        f"  3) Сохраните файл как:\n"
        f"     {target}\n"
        f"     (или в Загрузки/Документы с любым из этих имён — файл найдётся\n"
        f"      универсальным поиском сразу, без перезапуска скрипта)\n"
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
        # Если тестовая ссылка не задана — главная страница платформы;
        # до 1.11.6 для всех не-YouTube платформ по ошибке проверяли
        # facebook.com. Для сайтов вне списка — дефолт из домена файла не
        # вывести, остаётся нейтральная проверка (реальные вызывающие
        # всегда передают ссылку видео)
        homepage = {
            'youtube': 'https://www.youtube.com',
            'vk': 'https://vk.com',
            'facebook': 'https://www.facebook.com',
            'vimeo': 'https://vimeo.com',
            'rutube': 'https://rutube.ru',
            'telegram': 'https://t.me',
        }
        test_url = homepage.get(platform) or 'https://www.youtube.com'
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
        def _extract():
            with yt_dlp.YoutubeDL(add_js_runtime(opts)) as ydl:
                return ydl.extract_info(test_url, download=False, process=False)
        # Прерываемый вызов (1.11.5, репорт 2027-01-01: во время проверки кук
        # скрипт не реагировал на Ctrl+C, пока пользователь держал кнопки).
        # Блокирующее чтение сокета на уровне C не получает сигнал — сам вызов
        # идёт в фоновом потоке, ожидание порезано на короткие порции.
        # Контекстный менеджер yt-dlp (перезапись куков на выходе) целиком
        # внутри потока; параллельности со следующей проверкой не возникает
        # (см. netcall.run_interruptible).
        info = run_interruptible(_extract, label=f"проверка кук {Path(cookie_path).name}")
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

# --- Кэш проверенных куки-файлов (1.11.3) ---
# cookie_file_is_valid делает реальный сетевой запрос к платформе (yt-dlp
# extract_info, retries=0). Между повторами скачивания тот же файл
# проверялся заново и на флакающем интернете занимал по 15-60 с на проверку
# (журнал 2027-01-01), хотя файл не менялся. Вердикт кэшируется по
# (путь, mtime, ссылка) на 15 минут: повторные проверки в том же процессе
# мгновенны, а новый экспорт (изменившийся mtime) или другая ссылка
# проверяются по-настоящему.
_VALIDATION_TTL = 15 * 60
_validation_cache = {}


def _cached_validation(platform, cookie_path, test_url):
    """cookie_file_is_valid с кэшем по (путь, mtime): возвращает (ok, reason)."""
    try:
        key = str(Path(cookie_path).resolve())
        mtime = os.path.getmtime(cookie_path)
    except OSError:
        key = str(cookie_path)
        mtime = None
    now = time.time()
    hit = _validation_cache.get(key)
    if (hit is not None and hit[0] == mtime and hit[2] == (platform, test_url)
            and (now - hit[1]) < _VALIDATION_TTL):
        log_debug(f"Кэш проверки куки: {cookie_path} проверен {int(now - hit[1])} с назад — "
                  f"повторную проверку сетью не делаем")
        return hit[3]
    ok, reason = cookie_file_is_valid(platform, cookie_path, test_url=test_url,
                                       return_reason=True)
    _validation_cache[key] = (mtime, now, (platform, test_url), (ok, reason))
    return ok, reason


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
    Пытается получить куки: сначала перебирает файлы (свежие экспорты -
    изменённые после последнего использования кук - вперёд, затем последний
    рабочий, канонический и найденные поиском), затем браузер.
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
    # 0. Кандидаты для проверки: свежие экспорты (репорт 2026-12-29:
    # пользователь сохранил новые куки перед сеансом - они и так самые
    # свежие, идти с последнего использованного файла неправильно) ->
    # последний рабочий -> канонический -> найденные поиском (свежие по
    # экспирациям вперёд, репорт 2026-12-27). Файлов может быть несколько
    # в разных местах - перебираем по очереди, пока какой-нибудь не пройдёт
    # проверку.
    # Цель СОХРАНЕНИЯ кук из браузера - канонический файл (в pip - папка
    # настроек rex.vdl, в legacy - рядом со скриптом): пользовательские
    # экспорты в Загрузках не перезаписываем.
    candidates = _cookie_candidates(platform, cookie_file, url)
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
            ok, reason = _cached_validation(platform, cand, url)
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

    # Получаем список доменов для текущей платформы; для сайта вне списка
    # (1.11.6) - домен самой ссылки (куки из браузера нужны тем же сайтам,
    # что и файлы)
    domains = list(platform_domains.get(platform) or [])
    if not domains and url:
        try:
            host = (urlparse(url).hostname or '').lower()
        except ValueError:
            host = ''
        if host.startswith('www.'):
            host = host[4:]
        if host:
            domains.append(host)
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
        hint = _manual_export_hint(platform, url)
        log_debug(f"Рабочие куки не получены, авторизация обязательна. Остановка.\n{hint}")
        raise CookieAuthFatalError(
            f"Видео требует авторизации, а рабочие куки автоматически получить не удалось.\n{hint}")
    if skipped_hint:
        print(Fore.YELLOW + skipped_hint + Style.RESET_ALL)
    print("\n" + Fore.YELLOW +
          f"Не удалось автоматически получить куки для {platform.capitalize()}.\n"
          + _manual_export_hint(platform, url)
          + Style.RESET_ALL + "\n")
    log_debug(f"Автоматическое получение куков для {platform.capitalize()} не удалось.")
    return None

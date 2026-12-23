# -*- coding: utf-8 -*-
# Куки: валидация, сохранение в Netscape, получение из браузеров
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 444-688)

import http.cookiejar
import os
import re
import traceback
from pathlib import Path

from . import state
from .deps import BrowserCookieError, DownloadError, Fore, Style, add_js_runtime, browser_cookie3, yt_dlp
from .logger import log_debug
from .modes import APP_DIR, COOKIES_DIR, IS_PIP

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
_discovery_cache = {}


def reset_discovery_cache():
    """Сбрасывает кэш универсального поиска кук (для тестов)."""
    _discovery_cache.clear()


def discover_cookie_files():
    """
    Универсальный поиск куки-файлов: во всех папках _cookie_search_dirs()
    берём *.txt, в имени которых есть 'cookie' (без привязки к каноническому
    имени), определяем платформу по содержимому (домены в netscape-файле),
    при неудаче - по имени. Возвращает словарь {платформа: путь} первого
    найденного файла каждой платформы; канонические имена (cookies_yt.txt и
    т.п.) в одной папке имеют приоритет над произвольными.
    Поддержка: Windows, MacOS, Linux.
    """
    if _discovery_cache:
        return dict(_discovery_cache)
    found = {}  # платформа -> (dir_priority, is_canonical, path)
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
            canonical = path.stem.lower().startswith('cookies_')
            rank = (priority, 0 if canonical else 1)
            if platform not in found or rank < found[platform][0]:
                found[platform] = (rank, path)
    result = {platform: str(info[1]) for platform, info in found.items()}
    _discovery_cache.update(result)
    return dict(result)


def resolve_cookie_file(platform: str, cookie_file: str) -> str:
    """
    Возвращает путь к куки-файлу платформы: канонический файл (как задан -
    legacy-совместимость) или первый найденный универсальным поиском.
    Если найден «неканонический» файл - печатает, откуда взят.
    Поддержка: Windows, MacOS, Linux.
    """
    if Path(cookie_file).exists():
        return cookie_file
    discovered = discover_cookie_files().get(platform)
    if discovered:
        print(Fore.CYAN + f"Куки для {platform.capitalize()} найдены универсальным поиском: {discovered}" + Style.RESET_ALL)
        log_debug(f"resolve_cookie_file: {cookie_file} не найден, взят {discovered} (универсальный поиск)")
        return discovered
    return cookie_file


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


def _is_auth_reason(reason: str) -> bool:
    """True, если отказ проверки кук похож на требование авторизации/бот-чек
    (а не на сетевой сбой: тогда куки ни при чём и остановка не нужна)."""
    t = (reason or "").lower()
    return any(x in t for x in (
        "bot", "sign in", "login", "log in", "unauthorized",
        "403", "private", "members", "age",
    ))


def _manual_export_hint(platform: str, cookie_file: str) -> str:
    """Единый текст подсказки о ручном экспорте кук (папка зависит от режима:
    legacy - рядом со скриптом, pip - папка настроек rex.vdl)."""
    if IS_PIP:
        folder_line = f"     в папку настроек rex.vdl (или Загрузки/Документы - файл найдётся поиском):\n     {cookie_file}"
    else:
        folder_line = f"     в папку скрипта (рядом с vdl.py):\n     {cookie_file}"
    return (
        f"Как получить куки вручную:\n"
        f"  1) Установите расширение «Get cookies.txt LOCALLY» (Chrome/Edge/Firefox);\n"
        f"  2) Залогиньтесь на {platform.capitalize()} в этом браузере и экспортируйте куки\n"
        f"     в формате Netscape (файл .txt);\n"
        f"  3) Сохраните файл как cookies_<платформа>.txt ({folder_line})\n"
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
    Поддержка: Windows, MacOS, Linux.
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
    Поддержка: Windows, MacOS, Linux.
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
    Пытается получить куки: сначала из файла, затем из браузера.
    Возвращает путь к файлу куков, если куки успешно получены/загружены, иначе None.
    Свежие куки из браузера сразу валидируются: в браузере может остаться та же
    просроченная сессия. Если рабочие куки не получены, но авторизация уже
    требовалась (старый файл/свежие куки отклонены по авторизационной причине),
    поднимается CookieAuthFatalError - вызывающий должен остановить пакетную
    обработку с подсказкой, а не перебирать видео с заведомо нерабочими куками.
    Safari на MacOS не поддерживается.
    Поддержка: Windows, MacOS, Linux.
    """
    # 0. Универсальный поиск: канонический файл, а если его нет - любой
    # *.txt с "cookie" в имени из папок пользователя (Загрузки, Документы,
    # Рабочий стол, папка настроек rex.vdl, PATH) с определением платформы
    # по содержимому файла (репорт 2026-12-23: уйти от жёсткой привязки
    # к именам и папке скрипта).
    cookie_file = resolve_cookie_file(platform, cookie_file)
    # В pip-режиме цель для СОХРАНЕНИЯ кук из браузера - папка настроек,
    # а не текущая папка запуска (писать в произвольный каталог нельзя).
    if IS_PIP and not Path(cookie_file).is_absolute():
        cookie_file = default_cookie_path(platform)
        log_debug(f"get_cookies_for_platform: pip-режим, цель сохранения кук: {cookie_file}")

    # 1. Попытка загрузить куки из существующего файла
    need_auth = False    # авторизация уже требовалась и провалилась
    if Path(cookie_file).exists():
        if not force_browser:
            print(Fore.CYAN + f"Проверка валидности куки-файла {cookie_file} для {platform.capitalize()}..." + Style.RESET_ALL)
            # Передаём test_url — реальную ссылку (если есть)
            test_url = url
            log_debug(f"[LOG] Проверка куки-файла: {cookie_file} для платформы {platform} по ссылке {test_url}")
            # Проверяем валидность куки-файла
            ok, reason = cookie_file_is_valid(platform, cookie_file, test_url=test_url,
                                              return_reason=True)
            if ok:
                print(Fore.CYAN + f"Куки-файл {cookie_file} валиден, используем для {platform.capitalize()}." + Style.RESET_ALL)
                log_debug(f"Файл куков '{cookie_file}' существует и прошёл проверку. Используем его.")
                return str(Path(cookie_file).resolve())
            # Если файл найден, но невалиден — пробуем получить свежие куки из браузера
            need_auth = _is_auth_reason(reason)
            print(f"[!] Файл {cookie_file} найден, но авторизация не удалась. Пробуем свежие куки из браузера…")
            log_debug(f"Файл {cookie_file} найден, но не прошёл проверку "
                      f"(причина: {reason}). Переходим к извлечению из браузера, "
                      f"авторизация обязательна: {need_auth}")
    else:
        # Если файла нет — сразу переходим к извлечению из браузера
        print(Fore.CYAN + f"Принудительный режим: пропускаем проверку и извлекаем куки из браузера." + Style.RESET_ALL)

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

    print(Fore.YELLOW + f"Примечание: Для автоматического получения куков из браузера (Chrome/Firefox), "
          f"убедитесь, что он закрыт или неактивен." + Style.RESET_ALL)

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
                if not save_cookies_to_netscape_file(extracted_cj, cookie_file):
                    print(Fore.RED + "Не удалось сохранить извлеченные куки в файл. Пробуем следующий браузер…" + Style.RESET_ALL)
                    log_debug("Не удалось сохранить извлеченные куки в файл.")
                    continue
                saved_path = str(Path(cookie_file).resolve())
                # --- Валидация свежих кук (репорт пользователя 2026-12-21) ---
                # В браузере могла остаться та же просроченная сессия, что и в
                # старом файле. Раньше свежий файл возвращался без проверки, и
                # весь плейлист потом падал на бот-чеке с нерабочими куками.
                print(Fore.CYAN + f"Проверка свежих кук из {browser.capitalize()}..." + Style.RESET_ALL)
                ok, reason = cookie_file_is_valid(platform, cookie_file, test_url=url,
                                                  return_reason=True)
                if ok:
                    log_debug("Свежие куки прошли проверку, используем их.")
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
        # Авторизация обязательна (старый файл уже не прошёл проверку по
        # авторизационной причине и/или свежие куки браузера отклонены тем же
        # образом): продолжать бессмысленно, каждое видео упадёт на бот-чеке.
        # Останавливаемся с подсказкой — исключение прерывает пакетную обработку.
        hint = _manual_export_hint(platform, cookie_file)
        log_debug(f"Рабочие куки не получены, авторизация обязательна. Остановка.\n{hint}")
        raise CookieAuthFatalError(
            f"Видео требует авторизации, а рабочие куки автоматически получить не удалось.\n{hint}")
    if skipped_hint:
        print(Fore.YELLOW + skipped_hint + Style.RESET_ALL)
    print(Fore.YELLOW +
          f"Не удалось автоматически получить куки для {platform.capitalize()}.\n"
          + _manual_export_hint(platform, cookie_file)
          + Style.RESET_ALL)
    log_debug(f"Автоматическое получение куков для {platform.capitalize()} не удалось.")
    return None

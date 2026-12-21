# -*- coding: utf-8 -*-
# Куки: валидация, сохранение в Netscape, получение из браузеров
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 444-688)

import http.cookiejar
import re
import traceback
from pathlib import Path

from . import state
from .deps import BrowserCookieError, DownloadError, Fore, Style, add_js_runtime, browser_cookie3, yt_dlp
from .logger import log_debug

def _is_appbound_error(msg: str) -> bool:
    """True, если браузер не отдал куки из-за App-Bound Encryption (Chromium 127+)."""
    msg = msg.lower()
    return ('key for cookie decryption' in msg
            or 'dpapi' in msg
            or 'mac check failed' in msg
            or 'app-bound' in msg
            or 'appbound' in msg)


def _strip_ansi(text: str) -> str:
    """Убирает ANSI-управляющие последовательности (цветовые коды сообщений yt-dlp)."""
    return re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text or '')


def cookie_file_is_valid(platform: str, cookie_path: str, test_url: str = None) -> bool:
    """
    Проверяет, «жив» ли куки-файл по реальной ссылке (например, на видео).
    Если test_url не задан, используется главная страница платформы.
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
            return False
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
        return True
    except DownloadError as e:
        # Показываем реальную причину отказа - без неё «не прошёл проверку» неинформативно
        reason = _strip_ansi(str(e).strip())
        if len(reason) > 300:
            reason = reason[:300] + '…'
        print(Fore.YELLOW + f"    Куки отклонены, причина: {reason}" + Style.RESET_ALL)
        log_debug(f"cookie_file_is_valid: куки отклонены: {reason}")
        return False
    except Exception:
        print(Fore.YELLOW + "    Куки не проверены из-за непредвиденной ошибки (подробности в debug.log)." + Style.RESET_ALL)
        log_debug(f"cookie_file_is_valid: непредвиденная ошибка:\n{traceback.format_exc()}")
        return False

def save_cookies_to_netscape_file(cj: http.cookiejar.CookieJar, filename: str):
    """
    Сохраняет объект CookieJar в файл Netscape-формата, который может быть использован yt-dlp.
    Поддержка: Windows, MacOS, Linux.
    """
    try:
        # Создаём объект MozillaCookieJar для сохранения в Netscape-формате
        mozilla_cj = http.cookiejar.MozillaCookieJar(filename)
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
    Safari на MacOS не поддерживается.
    Поддержка: Windows, MacOS, Linux.
    """
    # 1. Попытка загрузить куки из существующего файла
    if Path(cookie_file).exists():
        if not force_browser:
            print(Fore.CYAN + f"Проверка валидности куки-файла {cookie_file} для {platform.capitalize()}..." + Style.RESET_ALL)
            # Передаём test_url — реальную ссылку (если есть)
            test_url = url
            log_debug(f"[LOG] Проверка куки-файла: {cookie_file} для платформы {platform} по ссылке {test_url}")
            # Проверяем валидность куки-файла
            if cookie_file_is_valid(platform, cookie_file, test_url=test_url):
                print(Fore.CYAN + f"Куки-файл {cookie_file} валиден, используем для {platform.capitalize()}." + Style.RESET_ALL)
                log_debug(f"Файл куков '{cookie_file}' существует и прошёл проверку. Используем его.")
                return str(Path(cookie_file).resolve())
            else:
                # Если файл найден, но невалиден — пробуем получить свежие куки из браузера
                print(f"[!] Файл {cookie_file} найден, но авторизация не удалась. Пробуем свежие куки из браузера…")
                log_debug(f"Файл {cookie_file} найден, но не прошёл проверку. Переходим к извлечению из браузера.")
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
                if save_cookies_to_netscape_file(extracted_cj, cookie_file):
                    return str(Path(cookie_file).resolve())
                else:
                    print(Fore.RED + "Не удалось сохранить извлеченные куки в файл. Продолжаем без них." + Style.RESET_ALL)
                    log_debug("Не удалось сохранить извлеченные куки в файл.")
                    return None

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

    # Если не удалось получить куки ни одним способом — даём понятную инструкцию
    if skipped_hint:
        print(Fore.YELLOW + skipped_hint + Style.RESET_ALL)
    print(Fore.YELLOW +
          f"Не удалось автоматически получить куки для {platform.capitalize()}.\n"
          f"Как получить их вручную:\n"
          f"  1) Установите расширение «Get cookies.txt LOCALLY» (Chrome/Edge/Firefox);\n"
          f"  2) Залогиньтесь на {platform.capitalize()} в этом браузере и экспортируйте куки\n"
          f"     в формате Netscape (файл .txt);\n"
          f"  3) Сохраните файл как {cookie_file} в папку скрипта (рядом с vdl.py)\n"
          f"     и запустите скачивание снова - файл будет проверен и использован."
          + Style.RESET_ALL)
    log_debug(f"Автоматическое получение куков для {platform.capitalize()} не удалось.")
    return None

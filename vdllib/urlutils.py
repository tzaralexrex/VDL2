# -*- coding: utf-8 -*-
# Проверка URL, чистка ссылок по платформе, YouTube-каналы/плейлисты
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 229-3004)

import re

from .deps import Fore, Style, requests
from .logger import log_debug

def check_url_exists(url):
    """
    Проверка наличия файла через HEAD-запрос
    Поддержка: Windows, MacOS, Linux.
    """
    try:
        resp = requests.head(url, allow_redirects=True, timeout=7)
        return resp.status_code == 200
    except Exception as e:
        log_debug(f"[Fallback] HEAD-запрос не удался для {url}: {e}")
        return False

def clean_url_by_platform(platform: str, url: str) -> str:
    """
    Очищает и нормализует ссылку для указанной платформы (Facebook, VK и др.).
    Поддержка: Windows, MacOS, Linux.
    """
    try:
        # Для Facebook — извлекаем ID видео по разным паттернам
        if platform == 'facebook':
            # Если ссылка уже содержит /watch/?v=..., не трогаем
            if re.search(r'/watch/\?v=\d+', url):
                return url
            fb_patterns = [
                r'/videos/(\d+)',
                r'v=(\d+)',
                r'/reel/(\d+)',
                r'/watch/\?v=(\d+)',
                r'/video.php\?v=(\d+)'
            ]
            # Перебираем паттерны, ищем совпадение
            for pattern in fb_patterns:
                match = re.search(pattern, url)
                if match:
                    video_id = match.group(1)
                    return f"https://m.facebook.com/watch/?v={video_id}&_rdr"
            # Если не удалось распознать — выбрасываем ошибку
            raise ValueError(f"{Fore.RED}Не удалось распознать ID видео Facebook{Style.RESET_ALL}")

        # Для VK — приводим ссылку к стандартному виду
        elif platform == 'vk':
            match = re.search(r'(video[-\d]+_\d+)', url)
            return f"https://vk.com/{match.group(1)}" if match else url

        # Для Vimeo — убираем якорь
        elif platform == 'vimeo':
            return url.split('#')[0]

        # Для Rutube — убираем query-параметры
        elif platform == 'rutube':
            return url.split('?')[0]

        elif platform == 'telegram':
            # Удаляем query и fragment
            from urllib.parse import urlparse, urlunparse
            parts = urlparse(url)
            clean_url = urlunparse((parts.scheme, parts.netloc, parts.path, '', '', ''))
            return clean_url      

    except Exception as e:
        # Логируем ошибку, если не удалось обработать ссылку
        log_debug(f"Ошибка при очистке URL для {platform}: {e}")
    # Если ничего не подошло — возвращаем исходную ссылку
    return url

def extract_platform_and_url(raw_url: str):
    """
    Определяет платформу по ссылке и возвращает (platform, cleaned_url).
    Поддержка: Windows, MacOS, Linux.
    """
    # Очищаем входную ссылку от пробелов
    url = raw_url.strip()

    # Словарь паттернов для определения платформы
    patterns = {
        'youtube':  [r'(?:youtube\.com|youtu\.be)'],
        'facebook': [r'(?:facebook\.com|fb\.watch)'],
        'vimeo':    [r'(?:vimeo\.com)'],
        'rutube':   [r'(?:rutube\.ru)'],
        'vk':       [r'(?:vk\.com|vkontakte\.ru)'],
        'telegram': [r'(?:t\.me|telegram\.me)'],
    }

    # Перебираем платформы и паттерны для поиска совпадения
    for platform, pats in patterns.items():
        for pat in pats:
            if re.search(pat, url, re.I):
                # Если совпало — нормализуем ссылку и возвращаем
                cleaned_url = clean_url_by_platform(platform, url)
                log_debug(f"Определена платформа: {platform} для URL: {cleaned_url}")
                return platform, cleaned_url

    # Если ни один паттерн не подошёл — возвращаем generic-режим
    log_debug("Платформа не опознана, пробуем generic-режим.")
    return "generic", url

def is_youtube_channel_url(url: str) -> bool:
    """
    Проверяет, является ли ссылка ссылкой на канал YouTube (не на видео, не на плейлист).
    https://www.youtube.com/@username
    https://www.youtube.com/channel/UC...
    https://www.youtube.com/c/...
    но не содержит /playlists, /videos, /shorts, /live, /community и т.п.
    Поддержка: Windows, MacOS, Linux.
    """
    channel_patterns = [
        r'^https?://(www\.)?youtube\.com/@[^/]+/?$',
        r'^https?://(www\.)?youtube\.com/channel/[^/]+/?$',
        r'^https?://(www\.)?youtube\.com/c/[^/]+/?$',
    ]
    for pat in channel_patterns:
        if re.match(pat, url, re.I):
            return True
    return False

def is_youtube_playlists_url(url: str) -> bool:
    """
    Проверяет, является ли ссылка ссылкой на раздел плейлистов YouTube-канала.
    Поддержка: Windows, MacOS, Linux.
    """
    return bool(re.match(r'^https?://(www\.)?youtube\.com/(c/|channel/|@)[^/]+/playlists/?$', url, re.I))

def get_youtube_playlists_url(channel_url: str) -> str:
    """
    Возвращает ссылку на раздел плейлистов для данного канала.
    Поддержка: Windows, MacOS, Linux.
    """
    if channel_url.endswith('/'):
        return channel_url + 'playlists'
    else:
        return channel_url + '/playlists'

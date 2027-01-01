# -*- coding: utf-8 -*-
# Получение метаданных видео (yt-dlp extract_info) с ретраями
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 690-828)

import copy
import re
import time
import traceback
from collections import OrderedDict
from pathlib import Path

from .config import COOKIES_GOOGLE, COOKIES_VK, COOKIES_YT, MAX_RETRIES, YOUTUBE_LANG
from .cookies import CookieAuthFatalError, _manual_export_hint
from .deps import DownloadError, Fore, Style, add_js_runtime, yt_dlp
from .logger import log_debug
from .netcall import run_interruptible

# Кэш извлечённой информации: за один прогон get_video_info вызывается
# несколько раз (выбор формата, проверка live, скачивание), и каждый реальный
# запрос к YouTube занимает 5-30 секунд.
_INFO_CACHE = OrderedDict()  # ключ -> (time.time(), info)
_INFO_CACHE_TTL = 300        # секунд доверия кэшу (пользователь выбирает параметры)
_INFO_CACHE_MAX = 8          # максимум записей, старейшие вытесняются


def _safe_copy(obj):
    """deepcopy с запасным вариантом: у ленивых плейлист-объектов yt-dlp копия может не получиться."""
    try:
        return copy.deepcopy(obj)
    except Exception:
        return obj


def _needs_cookies(err_text):
    """True, если ошибка похожа на требующую авторизации (куки могут помочь).
    Точные формулировки возрастного ограничения (урок классификатора
    2026-12-27, применён в cookies._is_auth_reason, а здесь до 1.11.7
    оставался голый токен «age»: он матчил «API p-age» в сетевых ошибках
    и зря поднимал повтор с куками)."""
    t = str(err_text).lower()
    return any(x in t for x in (
        "sign in", "login", "log in", "members", "private", "bot",
        "requested format is not available", "only images are available",
        "age-restricted", "age restricted", "confirm your age",
        "403", "unauthorized",
    ))


def _is_botcheck_error(err_text):
    """Бот-чек «Sign in to confirm you're not a bot» — гейт сессии/IP, а не
    конкретного видео: с ним упадут и все остальные видео пакета. Отличаем его
    от private/members-ограничений отдельного видео (те не повод останавливать
    плейлист)."""
    t = str(err_text).lower()
    return ("confirm you're not a bot" in t
            or "sign in to confirm" in t
            or "use --cookies" in t)


# Безопасные расширения субтитров: именно ext записи попадает в имя файла
# <имя>.<язык>.<ext> и yt-dlp отклоняет «необычные» расширения
# (_UnsafeExtensionError: unsafe file extension → DownloadError).
_SAFE_SUB_EXTS = {'srt', 'vtt', 'ttml', 'dfxp', 'srv1', 'srv2', 'srv3',
                  'json3', 'ssa', 'ass', 'scc', 'lrc', 'sbv', 'sami', 'vttc'}
_SUB_EXT_RE = re.compile(r'^[a-z0-9]{1,5}$')

# Известный пример мусорного ext (журнал 2026-12-21 23:03): экстрактор vk.py
# yt-dlp строит ext из НАЗВАНИЯ дорожки: `'ext': sub.get('title', '.srt')
# .split('.')[-1]`, а VK кладёт в title человекочитаемое имя («Ru AUTO» —
# русские автогенерированные). У строки без точек split('.')[-1] возвращает
# её целиком → ext='Ru AUTO' → при записи субтитров yt-dlp падает.
_URL_EXT_RE = re.compile(r'\.([a-z0-9]{1,5})(?:[?#]|$)')


def _sanitize_subtitles(info):
    """Чинит небезопасные 'ext' у записей субтитров прямо после извлечения.

    yt-dlp при скачивании СУБ-ТИТРОВ (не видео) пишет файл по ext записи из
    requested_subtitles, который строится из ЗАНОВО извлечённого info —
    чистить надо источник (info), а не только наш subtitlesformat. ext
    восстанавливаем по расширению в URL; если URL не содержит узнаваемого —
    'vtt' (VK и большинство CDN отдают WebVTT). Записи без url и без data
    бесполезны и удаляются.
    """
    for key in ('subtitles', 'automatic_captions'):
        tracks = info.get(key)
        if not isinstance(tracks, dict):
            continue
        for lang in list(tracks.keys()):
            entries = tracks.get(lang)
            if not isinstance(entries, list):
                continue
            cleaned = []
            for e in entries:
                if not isinstance(e, dict):
                    continue
                if not (e.get('url') or 'data' in e):
                    log_debug(f"Субтитры {key}/{lang}: запись без url/data удалена: {e}")
                    continue
                ext = str(e.get('ext') or '').strip().lower()
                if not ext or not _SUB_EXT_RE.fullmatch(ext) or ext not in _SAFE_SUB_EXTS:
                    url = str(e.get('url') or '')
                    m = _URL_EXT_RE.search(url.lower())
                    url_ext = m.group(1) if m else None
                    fixed = url_ext if (url_ext in _SAFE_SUB_EXTS) else 'vtt'
                    log_debug(f"Субтитры {key}/{lang}: небезопасный ext='{e.get('ext')}' "
                              f"→ '{fixed}' (экстрактор положил название дорожки в ext)")
                    ext = fixed
                    e['ext'] = fixed
                else:
                    e['ext'] = ext
                cleaned.append(e)
            if cleaned:
                tracks[lang] = cleaned
            else:
                tracks.pop(lang, None)


# Флаг сеанса: на YouTube без куков уже поймали бот-чек / требование авторизации.
# Бот-чек YouTube привязан к IP и сеансу, а не к конкретному URL, поэтому после
# первого отказа попытки без куков для остальных URL этого сеанса не повторяем:
# идём сразу с куками (экономит ~20-30 с и один «провальный» запрос на видео).
_YT_NEEDS_COOKIES = False


def get_video_info(url, platform, cookie_file_path=None, cookiesfrombrowser=None):
    """
    Получает информацию о видео/плейлисте через yt-dlp.
    Повторные запросы того же URL в течение 5 минут берутся из кэша.
    Для YouTube куки подключаются, если без них не вышло (бот-чек «Sign in to
    confirm you're not a bot» и т.п.): залогиненная сессия без PO-токена
    получает от веб-клиента лишь сторборды («Only images are available»),
    тогда как без куков публичные потоки отдаются. После первого требования
    куков в сеансе остальные YouTube-URL запрашиваются сразу с куками.
    """
    global _YT_NEEDS_COOKIES
    log_debug(f"get_video_info: Итоговая платформа: {platform}, URL: {url}")

    if (platform == "youtube" and not cookie_file_path and not cookiesfrombrowser
            and _YT_NEEDS_COOKIES and Path(COOKIES_YT).is_file()):
        # В этом сеансе YouTube уже требовал авторизацию, а проверенный
        # куки-файл есть: подключаем его сразу, чтобы не повторять заведомо
        # неудачный запрос без куков (раньше флаг «сразу с куками» работал
        # только если вызывающий сам передал файл).
        cookie_file_path = COOKIES_YT
        log_debug(f"get_video_info: сеанс уже требовал куки, подключаю {COOKIES_YT} автоматически")

    if platform == "youtube" and (cookie_file_path or cookiesfrombrowser):
        # Попытка без куков: публичные видео так и качаются. Если недавно для
        # этого URL куки уже понадобились (маркер в кэше) или в этом сеансе
        # уже был бот-чек - сразу с куками. cookiesfrombrowser передаётся,
        # только когда попытки без кук уже провалились (safe_get_video_info),
        # поэтому безкуковый проб не повторяем - иначе он дублировал заведомо
        # провальный запрос перед каждым браузером.
        flat = True if ("list=" in url or "/playlist" in url) else None
        nc_key = (url, platform, None, None, flat)
        neg = _INFO_CACHE.get(nc_key)
        neg_recent = (neg is not None and (time.time() - neg[0]) < _INFO_CACHE_TTL
                      and isinstance(neg[1], dict) and neg[1].get('__needs_cookies__'))
        if not (cookiesfrombrowser or _YT_NEEDS_COOKIES or neg_recent):
            try:
                return _get_video_info_uncached(url, platform, None, None)
            except DownloadError as e:
                if not _needs_cookies(str(e)):
                    raise
                _INFO_CACHE[nc_key] = (time.time(), {'__needs_cookies__': True})
                if not _YT_NEEDS_COOKIES:
                    _YT_NEEDS_COOKIES = True
                    print(Fore.YELLOW + "YouTube потребовал подтверждение (бот-чек/авторизация). "
                                        "До конца сеанса запросы будут идти сразу с куками." + Style.RESET_ALL)
                log_debug(f"get_video_info: без куков не вышло: {str(e)[:200]}")
                # Повтор сразу с куками, если файл известен (вход в функцию был
                # без кук, поэтому авто-подключение сверху не сработало).
                # Без кук повторять бессмысленно: тот же запрос уже провалился,
                # а выбор источников кук - работа safe_get_video_info (раньше
                # сюда приходил повторный запрос вообще без кук и дублировал
                # провал).
                retry_cookie = cookie_file_path or (COOKIES_YT if Path(COOKIES_YT).is_file() else None)
                if retry_cookie or cookiesfrombrowser:
                    return _get_video_info_uncached(url, platform, retry_cookie, cookiesfrombrowser)
                raise

    return _get_video_info_uncached(url, platform, cookie_file_path, cookiesfrombrowser)


def _get_video_info_uncached(url, platform, cookie_file_path, cookiesfrombrowser):
    """Реальное извлечение (ретраи + кэш); выбор куков сделан вызывающим."""
    ydl_opts = {'quiet': True, 'skip_download': True}
    if platform == "youtube" and ("list=" in url or "/playlist" in url):
        ydl_opts['extract_flat'] = True
    if platform == "youtube" and ydl_opts.get('extract_flat') and YOUTUBE_LANG and YOUTUBE_LANG != 'default':
        # Язык метаданных YouTube = язык интерфейса приложения (config.YOUTUBE_LANG)
        # ТОЛЬКО для flat-извлечения плейлистов: browse-ответ вкладки отдаёт
        # названия в языке запроса, без указания yt-dlp шлёт hl=en, и русские
        # видео получали в меню и файле-списке англо-автопереведённые и
        # обрезанные названия (журнал 2026-12-21 22:28). Полное извлечение
        # видео язык не меняет: оригинальное название и так берётся из
        # playerResponse, а вот displayName аудиодорожек при hl=ru
        # локализуется («Оригинал» вместо 'Original'), из-за чего yt-dlp
        # перестаёт распознавать оригинал по латинскому 'original' и метки
        # «оригинал/перевод» в меню форматов сдвигаются (репорт пользователя:
        # «оригиналом» оставались только HLS-дорожки 233/234 с неизвестным
        # битрейтом). no_warnings убирает одноразовое «Preferring "ru"
        # translated fields» из консоли; реальные проблемы приходят как ошибки.
        # Значение '' или 'default' (задаётся в settings.json) override
        # отключает: YouTube сам выбирает язык названий (yt-dlp шлёт hl=en).
        # «Оригинальные» названия flat-выборка не отдаёт в принципе - YouTube
        # переводит названия на язык запроса, поэтому для не-русских плейлистов
        # язык меню/списка - это настройка YOUTUBE_LANG, итоговые же файлы
        # всегда получают оригинальные метаданные (полное извлечение без lang).
        ydl_opts['extractor_args'] = {'youtube': {'lang': [YOUTUBE_LANG]}}
        ydl_opts['no_warnings'] = True
        log_debug(f"get_video_info: язык метаданных YouTube (flat): {YOUTUBE_LANG}")
    if cookie_file_path:
        ydl_opts['cookiefile'] = cookie_file_path
        log_debug(f"get_video_info: Используем cookiefile: {cookie_file_path}")
    if cookiesfrombrowser:
        ydl_opts['cookiesfrombrowser'] = cookiesfrombrowser
        log_debug(f"get_video_info: Пробуем cookiesfrombrowser: {cookiesfrombrowser}")

    cache_key = (url, platform, cookie_file_path, cookiesfrombrowser, ydl_opts.get('extract_flat'))
    cached = _INFO_CACHE.get(cache_key)
    if (cached is not None and (time.time() - cached[0]) < _INFO_CACHE_TTL
            and not (isinstance(cached[1], dict) and cached[1].get('__needs_cookies__'))):
        log_debug("get_video_info: беру info из кэша (запрашивалось менее 5 минут назад)")
        return _safe_copy(cached[1])

    log_debug(f"get_video_info: Запрос информации для URL: {url} с опциями: {ydl_opts}")

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            log_debug("get_video_info: Перед вызовом ydl.extract_info")
            # Прерываемый вызов (1.11.5): извлечение сидит в блокирующем чтении
            # сокета до 20+ с — Ctrl+C (Windows не доставляет сигнал в C-вызов)
            # теперь срабатывает мгновенно, вызов дорабатывает в фоне.
            def _extract():
                with yt_dlp.YoutubeDL(add_js_runtime(ydl_opts)) as ydl:
                    return ydl.extract_info(url, download=False)
            info = run_interruptible(_extract, label=f"информация о видео {url}")
            log_debug("get_video_info: После вызова ydl.extract_info")
            if info is None:
                log_debug("get_video_info: yt-dlp вернул None для info")
                raise DownloadError("yt-dlp не вернул информацию (info=None)")
            extractor = info.get('extractor', 'unknown')
            info_type = info.get('_type', 'video')
            log_debug(f"get_video_info: extractor={extractor}, _type={info_type}, title={info.get('title', 'N/A')}, id={info.get('id', 'N/A')}")
            _sanitize_subtitles(info)
            if cookie_file_path:
                info['__cookiefile__'] = cookie_file_path
            _INFO_CACHE[cache_key] = (time.time(), _safe_copy(info))
            while len(_INFO_CACHE) > _INFO_CACHE_MAX:
                _INFO_CACHE.popitem(last=False)
            return info
        except DownloadError as e:
            err_text = str(e)
            # Страховка: будущий yt-dlp может убрать код языка из поддерживаемых
            # (extractor-arg youtube:lang) — тогда повторяем без языка метаданных
            if ('unsupported language code' in err_text.lower()
                    and 'extractor_args' in ydl_opts):
                ydl_opts.pop('extractor_args', None)
                log_debug(f"get_video_info: yt-dlp отклонил язык метаданных "
                          f"{YOUTUBE_LANG}, повторяем без него: {err_text[:120]}")
                continue
            retriable = any(key in err_text for key in (
                "Got error:", "read,", "Read timed out", "retry", "HTTP Error 5", "HTTP Error 429", "Too Many Requests"
            ))
            log_debug(f"get_video_info: Ошибка при вызове ydl.extract_info: {e}\n{traceback.format_exc()}")
            if retriable and attempt < MAX_RETRIES:
                print(Fore.YELLOW + f"Ошибка получения информации о видео (попытка {attempt}/{MAX_RETRIES}) – повтор через 5 с…" + Style.RESET_ALL)
                time.sleep(5)
                continue
            else:
                if ("requested format is not available" in err_text.lower()
                        or "only images" in err_text.lower()):
                    print(Fore.YELLOW + "    YouTube не отдал видеопотоки (только сторборды). "
                          "Обычно это бот-чек или PO-токен-гейт залогиненной сессии; "
                          "куки подключаются автоматически, если они могут помочь." + Style.RESET_ALL)
                raise
        except Exception as e:
            log_debug(f"get_video_info: Ошибка при вызове ydl.extract_info: {e}\n{traceback.format_exc()}")
            raise

def is_video_unavailable_error(err):
    """
    Проверяет, относится ли ошибка к недоступности видео (премьера, удалено, скрыто и т.п.)
    """
    err_text = str(err).lower()
    return any(x in err_text for x in [
        "premiere", "not yet available", "is unavailable", "is private", "is scheduled",
        "video unavailable", "this video is unavailable", "this video is private",
        "this video is scheduled", "this video is not yet available", "has been removed",
        "has been deleted", "is no longer available"
    ])

def safe_get_video_info(url: str, platform: str, cookie_file_to_use=None):
    """
    Безопасно получает информацию о видео, пробует разные куки и режимы.
    """
    if platform == "youtube" and not cookie_file_to_use:
        # YouTube без куки-файла: обычное извлечение. Generic-цикл с
        # cookies_google/cookies_vk для YouTube не нужен и лишь дублирует запрос.
        try:
            return get_video_info(url, platform, None)
        except DownloadError as err:
            err_l = str(err).lower()
            need_login = any(x in err_l for x in ("login", "403", "private", "sign in", "unauthorized"))
            if not need_login:
                raise
        # Требуется авторизация: cookiesfrombrowser, затем понятная подсказка.
        # ВАЖНО: yt-dlp ждёт КОРТЕЖ (browser_name, profile, keyring, container);
        # строка "chrome" распаковывается посимвольно и yt-dlp падал с
        # "_parse_browser_specification() takes from 1 to 4 positional
        # arguments but 6 were given" (репорт пользователя 2026-12-21).
        last_err = None
        for browser in ("chrome", "firefox"):
            try:
                log_debug(f"safe_get_video_info: Пробуем cookiesfrombrowser: ({browser},)")
                return get_video_info(url, platform, cookiesfrombrowser=(browser,))
            except DownloadError as err2:
                log_debug(f"safe_get_video_info: cookiesfrombrowser ({browser},) не сработал: {err2}")
                last_err = err2
                continue
        if _is_botcheck_error(last_err):
            # Бот-чек - гейт сессии/IP: каждое оставшееся видео упадёт так же.
            # Прерываем пакетную обработку с подсказкой вместо «пропуска».
            raise CookieAuthFatalError(
                "Видео требует авторизации, а рабочие куки автоматически получить не удалось.\n"
                + _manual_export_hint("youtube"))
        print(f"\nВидео требует авторизации, а получить рабочие куки автоматически не удалось.\n"
              f"Сохраните куки в файл {COOKIES_YT} (Netscape-формат, рядом со скриптом) и повторите.\n")
        raise DownloadError("Видео требует авторизации, а получить рабочие куки автоматически не удалось. Пропуск.")

    # Если путь к куки-файлу уже получен — используем его
    if cookie_file_to_use:
        try:
            print(Fore.CYAN + "Получение информации о видео..." + Style.RESET_ALL)
            return get_video_info(url, platform, cookie_file_to_use)
        except DownloadError as err:
            err_l = str(err).lower()
            need_login = any(x in err_l for x in ("login", "403", "private", "sign in", "unauthorized"))
            if not need_login:
                raise
            # Если требуется авторизация, пробуем cookiesfrombrowser
            # (кортеж, а не строка - см. комментарий выше)
            last_err = None
            for browser in ("chrome", "firefox"):
                try:
                    log_debug(f"safe_get_video_info: Пробуем cookiesfrombrowser: ({browser},)")
                    return get_video_info(url, platform, cookiesfrombrowser=(browser,))
                except DownloadError as err2:
                    log_debug(f"safe_get_video_info: cookiesfrombrowser ({browser},) не сработал: {err2}")
                    last_err = err2
                    continue
            if _is_botcheck_error(last_err):
                raise CookieAuthFatalError(
                    "Видео требует авторизации, а рабочие куки автоматически получить не удалось.\n"
                    + _manual_export_hint("youtube"))
            print(f"\nВидео требует авторизации, а получить рабочие куки автоматически не удалось.\n"
                  f"Сохраните их вручную и положите файл сюда: {cookie_file_to_use}\n")
            raise DownloadError("Видео требует авторизации, а получить рабочие куки автоматически не удалось. Пропуск.")

    else:
        # ----- generic -----
        # порядок попыток: Google-куки → VK-куки → пользовательский cookies.txt → без куков
        fallback_cookies = [
            COOKIES_GOOGLE,      # cookies_google.txt
            COOKIES_VK,          # cookies_vk.txt
            "cookies.txt",       # универсальное имя
        ]
    
        for cookie_file in fallback_cookies + [None]:          # None = без куков
            if cookie_file and not Path(cookie_file).is_file():
                # файла нет — пропускаем тихо
                continue
            try:
                if cookie_file:
                    log_debug(f"generic: пробуем куки «{cookie_file}»")
                    cookie_path = cookie_file                  # берём файл как есть, без проверки домена
                else:
                    log_debug("generic: пробуем без куков")
                    cookie_path = None
    
                return get_video_info(url, platform, cookie_path)
    
            except DownloadError as err:
                err_l = str(err).lower()
                need_login = any(x in err_l for x in
                                 ("login", "403", "private", "sign in", "unauthorized"))
                if not need_login:
                    raise          # ошибка не про авторизацию → пробрасываем
                continue           # иначе переходим к след. cookie-файлу
        # (аналогично добавить попытку cookiesfrombrowser)
        for browser in ("chrome", "firefox"):
            try:
                # КОРТЕЖ, а не строка (урок 2026-12-21: yt-dlp распаковывает
                # cookiesfrombrowser посимвольно и строка "chrome" роняет его
                # с "_parse_browser_specification() takes ... 6 were given";
                # до 1.11.7 здесь передавалась строка — попытка ломалась
                # не-DownloadError-исключением до подсказки об авторизации)
                log_debug(f"safe_get_video_info: generic: Пробуем cookiesfrombrowser: ({browser},)")
                return get_video_info(url, platform, cookiesfrombrowser=(browser,))
            except DownloadError as err2:
                log_debug(f"safe_get_video_info: generic: cookiesfrombrowser ({browser},) не сработал: {err2}")
                continue
        # --- все попытки провалились ---
        from urllib.parse import urlparse
        site_domain = urlparse(url).hostname or "неизвестный-домен"

        # 1.11.7 (аудит): сообщение приведено к единому виду 1.11.6 —
        # подсказка ручного экспорта с примером имени <домен>_cookies.txt и
        # путями универсального поиска (раньше упоминались только Google/VK
        # из текущей папки, что перестало соответствовать реальности)
        print(Fore.YELLOW + f"\nВаш сайт ({site_domain}) требует авторизации, а автоматически\n"
              "получить рабочие куки не удалось." + Style.RESET_ALL)
        print(_manual_export_hint('generic', url))
    log_debug(f"generic: авторизация не удалась для {site_domain}")
    raise DownloadError(f"Не удалось получить рабочие куки для сайта {site_domain}, видео пропущено.")

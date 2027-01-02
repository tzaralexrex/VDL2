# -*- coding: utf-8 -*-
# Загрузка: download_video, progress hook, HLS-фрагменты, fallback
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 241-1870)

import http
import re
import shutil
import subprocess
import time
import traceback
from glob import escape as _glob_escape
from pathlib import Path

from . import journal, state
from .config import COOKIES_YT, MAX_RETRIES, NET_WAIT_LIMIT, SUBTITLE_SLEEP
from .cookies import cookie_candidates_for_url, get_platform_cookies, is_network_error
from .deps import DownloadError, Fore, Style, add_js_runtime, psutil, requests, yt_dlp
from .ffmpeg_utils import detect_ffmpeg_path, ffmpeg_exec
from .formats import build_fallback_chain, find_by_format_id
from .fs_utils import parse_selection
from .logger import log_debug
from .muxing import set_comment_tag
from .netcall import run_interruptible
from .subtitles import normalize_srt_file
from .ui import ask, stdin_dead
from .urlutils import check_url_exists
from .video_info import get_video_info

# HTTP 403 при скачивании (1.11.3): yt-dlp помечает ошибку неповторяемой,
# но повторный запуск скачивания извлекает свежие ссылки googlevideo и
# обычно проходит (журнал 2027-01-01: попытка 3 упала с 403, повторный запуск
# с теми же параметрами докачал до конца). Потолок отдельных 403-повторов
# с растущей паузой — 30/60/120 с.
MAX_403_RETRIES = 3

# --- Отключение сети (1.11.5, репорт 2027-01-01) ---
# Серия БЫСТРЫХ ошибок соединения (обрыв/10054/DNS) БЕЗ единого скачанного
# байта — признак отвалившейся сети, а не нестабильного канала (там куски
# между обрывами докачиваются). После NET_DOWN_THRESHOLD таких неудач подряд
# включается режим ожидания сети: лёгкая проверка каждые NET_WAIT_STEP секунд,
# суммарно не дольше NET_WAIT_LIMIT (настройка; 0 — не ждать вовсе, поведение
# до 1.11.5). Ожидание не расходует MAX_RETRIES — бюджет нестабильного канала
# (при MAX_RETRIES=500 обрыв сети ждал бы часами). Каждый скачанный кусок
# восстанавливает бюджет ожидания: флакающий канал качается дальше.
NET_DOWN_THRESHOLD = 3
NET_WAIT_STEP = 30

# Классы сетевых исключений requests, захваченные при импорте (в тестах
# dl.requests подменяют упрощённым объектом без .exceptions — except-клауза
# не должна зависеть от подмены)
try:
    _REQ_NET_EXC = (requests.exceptions.Timeout, requests.exceptions.ConnectionError)
except Exception:            # requests недоступен/повреждён — классы не нужны
    _REQ_NET_EXC = ()


def _fmt_secs(n) -> str:
    """Человекочитаемая длительность для сообщений о режиме ожидания."""
    n = int(n)
    if n >= 60:
        return f"{n // 60} мин {n % 60} с" if n % 60 else f"{n // 60} мин"
    return f"{n} с"


def is_retriable_download_error(err_text: str) -> bool:
    """Классификация повторяемых ошибок yt-dlp при скачивании (вынесена
    из цикла повторов для тестов). 1.11.6 (репорт 2027-01-01): добавлен
    класс фрагментных сбоев — с выключенным skip_unavailable_fragments
    обрыв/истечение ссылок фрагментов поднимает «fragment N not found,
    unable to continue» (в т.ч. после 10 внутренних повторов yt-dlp при
    долгом обрыве сети). Такая ошибка обязана быть повторяемой: новый запуск
    переизвлекает манифест и продолжает С ТОГО ЖЕ фрагмента — состояние
    (.ytdl) хранит его номер, склейка остаётся честной, пропусков не
    появляется."""
    return any(key in err_text for key in (
        "Got error:", "read,", "Read timed out", "retry", "HTTP Error 5",
        "fragment",
    )) or is_network_error(err_text)   # 1.11.4: обрыв/10054/TransportError


def _parts_total(output_path, output_name) -> int:
    """Суммарный размер временных/промежуточных файлов закачки (.part,
    .part-Frag<N>, .ytdl, потоки .f<id>.<ext>, папка _frags) — индикатор
    прогресса между попытками: канал, качающий куски, отличается от
    отключённой сети ростом этого числа."""
    rec = {'output_path': str(output_path), 'output_name': str(output_name)}
    total = 0
    try:
        for p in journal.parts_info(rec):
            try:
                if p.is_dir():
                    total += sum(f.stat().st_size for f in p.iterdir() if f.is_file())
                else:
                    total += p.stat().st_size
            except OSError:
                pass
    except Exception:
        pass
    return total


def _probe_network(url) -> bool:
    """Быстрая проверка доступности сети (1.11.5): ЛЮБОЙ ответ сервера —
    даже редирект или 4xx/5xx — означает, что сеть поднялась; ошибки
    соединения/таймаута — всё ещё нет. Вызов прерываемый (netcall),
    таймаут короткий."""
    def _head():
        return requests.head(url, timeout=10, allow_redirects=True)
    try:
        run_interruptible(_head, label="проверка доступности сети")
        return True
    except KeyboardInterrupt:
        raise
    except _REQ_NET_EXC:
        log_debug("Проверка сети: соединения нет (timeout/обрыв)")
        return False
    except Exception as e:
        # Непонятная ошибка проверки (например, необычная схема URL):
        # считаем сеть поднятой — следующая реальная попытка рассудит
        log_debug(f"Проверка сети: непредвиденная ошибка ({e}) — считаем сеть доступной")
        return True


def _wait_for_network(url, budget):
    """Режим ожидания появления сети (1.11.5): проверка каждые NET_WAIT_STEP с,
    не дольше budget с. Возвращает (появилась_ли_сеть, сколько_сек_ждали).
    Ожидание прерывается Ctrl+C (запись закачки сохранена — см. журнал)."""
    print(Fore.YELLOW + f"\nПохоже, сеть недоступна: {NET_DOWN_THRESHOLD} ошибки соединения "
          f"подряд без единого скачанного байта — это не нестабильный канал." + Style.RESET_ALL)
    print(Fore.YELLOW + f"Жду появления сети: проверка каждые {NET_WAIT_STEP} с, не дольше "
          f"{_fmt_secs(budget)} (Ctrl+C — прервать; попытки не расходуют лимит повторов)."
          + Style.RESET_ALL)
    log_debug(f"Ожидание сети: бюджет {int(budget)} с, шаг проверки {NET_WAIT_STEP} с")
    waited = 0
    while True:
        time.sleep(NET_WAIT_STEP)
        waited += NET_WAIT_STEP
        if _probe_network(url):
            print(Fore.GREEN + "Сеть появилась — продолжаю закачку." + Style.RESET_ALL)
            return True, waited
        if waited >= budget:
            return False, waited
        print(Fore.YELLOW + f"Сеть ещё недоступна — жду (осталось {int(budget - waited)} с)…"
              + Style.RESET_ALL)


def _drop_truncated_stream_files(output_path, output_name, menu_formats):
    """
    Удаляет НЕДОКАЧАННЫЕ промежуточные файлы потоков <имя>.f<id>.<ext> (без .part)
    перед запуском yt-dlp (1.11.4, репорт 2027-01-01).

    yt-dlp считает существующий файл без .part «уже скачанным» и не
    перекачивает его (FileDownloader.download: continuedl + существующий
    файл — независимо от overwrites). Но до 1.11.4 обрыв сети при фрагментной
    закачке (HLS) «завершал» скачивание пропуском недоступных фрагментов
    (skip_unavailable_fragments по умолчанию включён) — файл без .part
    оставался БИТЫМ и при докачке уходил бы в итоговый контейнер. Признак
    недокачанности — размер заметно меньше ожидаемого (filesize или
    filesize_approx из меню форматов); вместе с файлом удаляются и остатки
    состояния (.ytdl, .part-Frag*). Полный размер (обрыв был уже на склейке),
    идущий рядом .part (обычная докачка) или неизвестный ожидаемый размер —
    файл не трогаем. Возвращает список удалённых путей.
    """
    removed = []
    seen = set()
    for fmt in menu_formats or []:
        fid = fmt.get('format_id') if isinstance(fmt, dict) else None
        if not fid or str(fid) in seen:
            continue
        seen.add(str(fid))
        ext = str(fmt.get('ext') or '')
        if not ext:
            continue
        stream_file = Path(output_path) / f"{output_name}.f{fid}.{ext}"
        try:
            if not stream_file.is_file():
                continue
            if Path(str(stream_file) + '.part').exists():
                continue   # рядом .part — yt-dlp продолжит с него, всё честно
            expected = fmt.get('filesize') or fmt.get('filesize_approx')
            if not expected:
                continue   # размер неизвестен — доверяем yt-dlp
            actual = stream_file.stat().st_size
            if actual >= int(expected) * 0.98:
                continue   # поток скачан целиком (обрыв на склейке) — используем
        except OSError:
            continue
        # Битый недокачанный файл (пропуск фрагментов до 1.11.4): удаляем
        # его и остатки состояния, чтобы yt-dlp скачал поток заново
        victims = [stream_file,
                   Path(str(stream_file) + '.ytdl'),
                   Path(str(stream_file) + '.temp')]
        try:
            victims += Path(output_path).glob(
                _glob_escape(f"{output_name}.f{fid}.{ext}") + '.part-Frag*')
        except Exception:
            pass
        for v in victims:
            try:
                if v.is_file():
                    v.unlink()
                    removed.append(str(v))
                    log_debug(f"Удалён недокачанный файл потока (размер меньше ожидаемого): {v} "
                              f"({actual} байт из ~{expected})")
            except OSError as e:
                log_debug(f"Не удалось удалить недокачанный файл потока {v}: {e}")
    return removed

def fallback_download(url):
    """
    Fallback-скачивание: попытка автоматического поиска видео на странице.
    """
    print("\n" + Fore.YELLOW + "[Fallback] yt-dlp не поддерживает этот сайт. Будет предпринята попытка автоматического поиска видео на странице..." + Style.RESET_ALL)
    log_debug(f"[Fallback] Запуск fallback-скачивания для URL: {url}")

    try:
        # 1.11.7: получение HTML прерываемое (netcall, как остальные сетевые
        # вызовы 1.11.5), а куки-файлы — из УНИВЕРСАЛЬНОГО поиска по домену
        # ссылки (до 1.11.7 — только текущая папка: файл из Загрузок не
        # находился, непоследовательность с 1.11.6)
        resp = run_interruptible(lambda: requests.get(url, timeout=15),
                                  label="страница fallback")
        html = None
        if resp.ok and resp.text:
            html = resp.text
        else:
            # --- Пробуем разные куки-файлы для обхода 403 ---
            cookie_candidates = ["cookies.txt"] + [str(p) for p in cookie_candidates_for_url(url)]
            for cookie_file in cookie_candidates:
                if not Path(cookie_file).is_file():
                    continue
                try:
                    cj = http.cookiejar.MozillaCookieJar(cookie_file)
                    cj.load(ignore_discard=True, ignore_expires=True)
                    cookies = requests.utils.dict_from_cookiejar(cj)
                    resp2 = run_interruptible(
                        lambda: requests.get(url, timeout=15, cookies=cookies),
                        label="страница fallback с куками")
                    if resp2.ok and resp2.text:
                        print(Fore.GREEN + f"[Fallback] Получено HTML с помощью куки-файла: {cookie_file}" + Style.RESET_ALL)
                        html = resp2.text
                        break
                except Exception as e:
                    log_debug(f"[Fallback] Ошибка с куки-файлом {cookie_file}: {e}")
            if html is None:
                # Если ни один куки-файл не помог — выводим ошибку
                print(Fore.RED + f"[Fallback] Не удалось получить HTML-код страницы ({resp.status_code}). Проверьте ссылку или доступность сайта." + Style.RESET_ALL)
                log_debug(f"[Fallback] Ошибка получения HTML: status={resp.status_code}, url={url}")
                return
        print(Fore.GREEN + "[Fallback] HTML-код страницы успешно получен." + Style.RESET_ALL)
        log_debug(f"[Fallback] HTML-код страницы получен, длина: {len(html)}")

        # --- Парсинг HTML: поиск прямых ссылок на видео --- 
        video_links = set()
        # ...поиск <video>, <source>, прямых ссылок...

        # --- Для Telegram: ищем ссылки на видео/файлы ---
        if "t.me/" in url or "telegram.me/" in url:
            # Пример поиска ссылок на CDN Telegram
            video_links.update(re.findall(r'https://cdn\.telegram-cdn\.org/file/[^\s"\'<>]+', html))

        # --- Поиск кастомных data-video объектов ---
        # Ищем <div ... data-video="{...}">
        data_video_blocks = re.findall(r'data-video=[\'"]({.*?})[\'"]', html, re.DOTALL)
        for block in data_video_blocks:
            try:
                import json
                data = json.loads(block.replace('&quot;', '"'))
                # Пробуем извлечь путь к видео
                path = data.get('path', '')
                file = data.get('file', '')
                # Иногда расширение не указано, пробуем стандартные
                for ext in ['.mp4', '.webm', '.mov', '.avi']:
                    candidate = f"{path}{file}{ext}"
                    video_links.add(candidate)
                # Если есть quality->sd->src
                sd_src = data.get('quality', {}).get('sd', {}).get('src', '')
                if sd_src:
                    video_links.add(sd_src)
            except Exception as e:
                log_debug(f"[Fallback] Ошибка парсинга data-video: {e}")

        # --- Можно добавить поиск ссылок в <script> и других data-* атрибутах ---
        data_srcs = re.findall(r'data-src=["\']([^"\']+)["\']', html, re.I)
        data_files = re.findall(r'data-file=["\']([^"\']+)["\']', html, re.I)
        data_streams = re.findall(r'data-stream=["\']([^"\']+)["\']', html, re.I)
        video_links.update(data_srcs)
        video_links.update(data_files)
        video_links.update(data_streams)

        # --- Поиск iframe, embed, внешних видеохостингов ---
        # Ищем <iframe src="...">
        iframe_srcs = re.findall(r'<iframe[^>]+src=["\']([^"\']+)["\']', html, re.I)
        # Ищем <embed src="...">
        embed_srcs = re.findall(r'<embed[^>]+src=["\']([^"\']+)["\']', html, re.I)
        # Ищем <object data="...">
        object_datas = re.findall(r'<object[^>]+data=["\']([^"\']+)["\']', html, re.I)
        # Универсальный поиск прямых ссылок на потоки/файлы (.m3u8, .mpd, .mp4, .webm)
        playlist_links = re.findall(r'https?://[^\s"\'<>]+?\.(m3u8|mpd|mp4|webm)', html)
        if playlist_links:
            print(Fore.YELLOW + "\n[Fallback] Найдены прямые ссылки на потоки/файлы:" + Style.RESET_ALL)
            for idx, link in enumerate(playlist_links, 1):
                print(f"{idx}: {link}")
            sel = ask(Fore.CYAN + "Скачать этот поток? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
            if sel in ("", "1"):
                try:
                    with yt_dlp.YoutubeDL(add_js_runtime({'outtmpl': '%(title)s.%(ext)s'})) as ydl:
                        ydl.download([playlist_links[0]])
                except Exception as e:
                    print(Fore.RED + f"Ошибка при скачивании потока: {e}" + Style.RESET_ALL)
            return

        # Добавляем найденные ссылки
        video_links.update(iframe_srcs)
        video_links.update(embed_srcs)
        video_links.update(object_datas)

        # Ищем ссылки на внешние видеохостинги (YouTube, Vimeo, Rutube, VK, Dailymotion и др.)
        external_patterns = [
            r'https?://(?:www\.)?youtube\.com/embed/[^\s\'"<>]+',
            r'https?://(?:www\.)?youtu\.be/[^\s\'"<>]+',
            r'https?://(?:player\.)?vimeo\.com/[^\s\'"<>]+',
            r'https?://(?:www\.)?rutube\.ru/play/embed/[^\s\'"<>]+',
            r'https?://(?:vk\.com|vkontakte\.ru)/video_ext\.php\?[^"\'>]+',
            r'https?://(?:www\.)?dailymotion\.com/embed/video/[^\s\'"<>]+',
        ]
        for pat in external_patterns:
            found = re.findall(pat, html, re.I)
            video_links.update(found)

        # Выводим найденные iframe/embed/внешние ссылки отдельно
        if iframe_srcs or embed_srcs or object_datas:
            print(Fore.YELLOW + "\n[Fallback] Найдены встроенные объекты (iframe/embed/object):" + Style.RESET_ALL)
            for idx, link in enumerate(sorted(set(iframe_srcs + embed_srcs + object_datas)), 1):
                print(f"{idx}: {link}")
            log_debug(f"[Fallback] Найдено {len(set(iframe_srcs + embed_srcs + object_datas))} встроенных ссылок: {set(iframe_srcs + embed_srcs + object_datas)}")

        if any(re.findall(pat, html, re.I) for pat in external_patterns):
            print(Fore.YELLOW + "\n[Fallback] Найдены ссылки на внешние видеохостинги:" + Style.RESET_ALL)
            ext_links = []
            for pat in external_patterns:
                ext_links += re.findall(pat, html, re.I)
            for idx, link in enumerate(sorted(set(ext_links)), 1):
                print(f"{idx}: {link}")
            log_debug(f"[Fallback] Найдено {len(set(ext_links))} внешних ссылок: {set(ext_links)}")

        # Можно добавить рекурсивный парсинг по найденным iframe/embed/object ссылкам (по желанию)

        # Итоговый вывод всех уникальных ссылок
        if video_links:
            print(Fore.YELLOW + "\n[Fallback] Все найденные уникальные ссылки (видео/потоки/встроенные):" + Style.RESET_ALL)
            sorted_links = sorted(video_links)
            for idx, link in enumerate(sorted_links, 1):
                print(f"{idx}: {link}")
            log_debug(f"[Fallback] Итоговые уникальные ссылки: {sorted_links}")

            # --- Выбор номера для скачивания ---
            print(Fore.CYAN + "\nВведите номер(а) ссылки для скачивания (через запятую, пробелы, диапазоны через тире). Enter — отмена." + Style.RESET_ALL)
            sel = ask(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL).strip()
            if not sel:
                print(Fore.YELLOW + "Скачивание отменено пользователем." + Style.RESET_ALL)
                return

            selected_indexes = parse_selection(sel, len(sorted_links))
            if not selected_indexes:
                print(Fore.YELLOW + "Не выбрано ни одной ссылки. Пропуск." + Style.RESET_ALL)
                return

            # --- Преобразуем относительные ссылки в абсолютные ---
            from urllib.parse import urljoin
            base_url = url
            abs_links = []
            for idx in selected_indexes:
                link = sorted_links[idx - 1]
                if link.startswith('/'):
                    abs_link = urljoin(base_url, link)
                else:
                    abs_link = link
                abs_links.append(abs_link)
                print(Fore.GREEN + f"Ссылка для скачивания: {abs_link}" + Style.RESET_ALL)

            valid_links = []
            for abs_link in abs_links:
                print(Fore.YELLOW + f"Проверка наличия файла: {abs_link}" + Style.RESET_ALL)
                if check_url_exists(abs_link):
                    valid_links.append(abs_link)
                else:
                    print(Fore.RED + f"Файл не найден (404): {abs_link}" + Style.RESET_ALL)

            if not valid_links:
                print(Fore.RED + "Не найдено ни одного доступного файла для скачивания." + Style.RESET_ALL)
                return

            # --- Запускаем скачивание через yt-dlp ---
            for abs_link in valid_links:
                try:
                    print(Fore.YELLOW + f"\nСкачивание: {abs_link}" + Style.RESET_ALL)
                    with yt_dlp.YoutubeDL(add_js_runtime({'outtmpl': '%(title)s.%(ext)s'})) as ydl:
                        ydl.download([abs_link])
                except Exception as e:
                    print(Fore.RED + f"Ошибка при скачивании {abs_link}: {e}" + Style.RESET_ALL)
                    log_debug(f"[Fallback] Ошибка при скачивании {abs_link}: {e}")

            print(Fore.CYAN + "\nСкачивание завершено." + Style.RESET_ALL)
            # Папка результатов для вопроса при выходе (1.6.0): fallback
            # качает с outtmpl без папки - файлы оказываются в текущей
            state.COMPLETED_OUTPUTS.append(str(Path.cwd()))
            return
        
        if not video_links:
            print(Fore.YELLOW + "[Fallback] На странице не найдено постоянных ссылок на видео или плейлисты. Возможно, видео загружается динамически через JS или защищённые потоки." + Style.RESET_ALL)
            log_debug("[Fallback] Нет постоянных ссылок на видео/потоки.")
            return
        
    except Exception as e:
        print(Fore.RED + f"[Fallback] Ошибка при получении HTML-кода страницы: {e}" + Style.RESET_ALL)
        log_debug(f"[Fallback] Ошибка при получении HTML-кода: {e}\n{traceback.format_exc()}")
        return

def pphook(d):
    """Хук постобработки yt-dlp (склейка FFmpegMerger и т.п.) - только в
    журнал отладки. Раньше между «Файл скачан …f140.m4a» и итоговым файлом
    не писалось ничего, и пауза на мерджере (репорт 2026-12-29: тормозящая
    виртуалка - файл склеен, но дальше скрипт не продвигался) была в
    журнале невидима: непонятно, качается, клеится или зависло."""
    try:
        pp = d.get('postprocessor') or '?'
        status = d.get('status') or '?'
        log_debug(f"Постобработка yt-dlp: {pp} - {status}")
    except Exception:
        pass

def phook(d, last_file_ref, subtitle_options=None, output_name=None, output_path=None):
    """
    Хук для yt-dlp: сохраняет имя скачанного файла.
    Если скачан файл автоматических субтитров — сразу нормализует его.
    """
    if d['status'] == 'finished':
        last_file_ref[0] = d.get('filename')
        log_debug(f"Файл скачан: {last_file_ref[0]}")
        # --- Нормализация автоматических субтитров сразу после скачивания ---
        if subtitle_options and subtitle_options.get('writeautomaticsub'):
            normalize_auto = subtitle_options.get('normalize_auto_subs', False)
            keep_bak = subtitle_options.get('keep_original_auto_subs', False)
            sub_format = subtitle_options.get('subtitlesformat', 'srt')
            auto_langs = subtitle_options.get('automatic_subtitles_langs', [])
            fname = d.get('filename')
            # Проверяем, что это файл автоматических субтитров
            for lang in auto_langs:
                expected_file = str(Path(output_path) / f"{output_name}.{lang}.{sub_format}")
                if fname and fname.lower() == expected_file.lower() and normalize_auto and sub_format == "srt":
                    try:
                        normalize_srt_file(fname, overwrite=True, backup=keep_bak)
                        print(Fore.GREEN + f"Автоматические субтитры для '{lang}' нормализованы: {fname}" + Style.RESET_ALL)
                        log_debug(f"Автоматические субтитры для '{lang}' нормализованы: {fname}")
                    except Exception as e:
                        print(Fore.RED + f"Ошибка нормализации субтитров {fname}: {e}" + Style.RESET_ALL)
                        log_debug(f"Ошибка нормализации субтитров {fname}: {e}")

def build_format_string(video_id, audio_id=None, video_fmt=None, audio_fmt=None, all_formats=None):
    """
    Строит строку --format для yt-dlp с запасными вариантами.

    yt-dlp помечает дубликаты itag (один и тот же id от разных клиентов
    YouTube) суффиксами «-2», «-drc» и т.п. Состав суффиксов меняется между
    извлечениями: при скачивании yt-dlp извлекает информацию заново, и в меню
    аудио может не быть обычного «140» вовсе, а при скачивании не оказаться
    «140-2» — тогда цепочка «135+140-2/135+140» не срабатывает целиком
    (журнал 2026-12-21 22:27: видео 1 и 3 упали с «Requested format is not
    available», видео 2 с обычным «140» скачался).

    Со словарями форматов (video_fmt/audio_fmt/all_formats — из info меню,
    которое download_video берёт из кэша) строится полная цепочка: точная
    пара → варианты того же itag и языка → обычный itag → универсальные
    селекторы yt-dlp (ba[ext=…][language^=…], bv[height<=…]) → b-сеть
    (см. formats.build_fallback_chain). Без словарей — прежнее поведение:
    «точный id → обычный базовый itag».
    """
    if video_fmt is not None and (audio_id is None or audio_fmt is not None):
        return build_fallback_chain(video_fmt, audio_fmt=audio_fmt, all_formats=all_formats or [])

    def variants(fid):
        fid = str(fid)
        m = re.match(r'^(\d+)-\d+$', fid)
        return [fid, m.group(1)] if m else [fid]

    if audio_id is None:
        return '/'.join(variants(video_id))
    combos = []
    for v in variants(video_id):
        for a in variants(audio_id):
            combo = f'{v}+{a}'
            if combo not in combos:
                combos.append(combo)
    return '/'.join(combos)

def _download_subtitles_manually(info, subtitle_options, output_path, output_name):
    """
    Скачивает субтитры напрямую из info['subtitles']/['automatic_captions'].
    Обход падения yt-dlp «unsafe file extension» при записи субтитров:
    экстракторы вроде vk.py кладут в ext записи НАЗВАНИЕ дорожки («Ru AUTO»,
    журнал 2026-12-21 23:03), а при скачивании yt-dlp извлекает info заново,
    так что мусорный ext возвращается даже после санитайза менюшного info.
    Повторяет логику process_subtitles yt-dlp: вложенные субтитры приоритетнее
    автоматических, запрошенный формат приоритетнее последней записи ('best').
    Возвращает список путей записанных файлов.
    """
    if not info or not subtitle_options:
        return []
    available = {}
    if subtitle_options.get('writesubtitles') and isinstance(info.get('subtitles'), dict):
        available.update(info['subtitles'])
    if subtitle_options.get('writeautomaticsub') \
            and isinstance(info.get('automatic_captions'), dict):
        for lang, entries in info['automatic_captions'].items():
            available.setdefault(lang, entries)
    want_ext = str(subtitle_options.get('subtitlesformat') or '').strip().lower()
    auto_langs = subtitle_options.get('automatic_subtitles_langs') or []
    normalize_auto = subtitle_options.get('normalize_auto_subs', False)
    keep_bak = subtitle_options.get('keep_original_auto_subs', False)
    written = []
    for lang in subtitle_options.get('subtitleslangs') or []:
        entries = [e for e in (available.get(lang) or [])
                   if isinstance(e, dict) and e.get('url')]
        if not entries:
            log_debug(f"Субтитры '{lang}': в info нет записей с url — пропускаем")
            continue
        pick = None
        if want_ext:
            pick = next((e for e in entries
                         if str(e.get('ext') or '').lower() == want_ext), None)
        if pick is None:
            pick = entries[-1]          # как 'best' у yt-dlp
        ext = str(pick.get('ext') or 'vtt')
        dest = Path(output_path) / f"{output_name}.{lang}.{ext}"
        try:
            resp = requests.get(pick['url'], timeout=30, headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                              'AppleWebKit/537.36 (KHTML, like Gecko) '
                              'Chrome/126.0 Safari/537.36'})
            resp.raise_for_status()
            data = resp.content
            if not data:
                log_debug(f"Субтитры '{lang}': пустой ответ — пропускаем")
                continue
            dest.write_bytes(data)
            written.append(str(dest))
            log_debug(f"Субтитры '{lang}' скачаны вручную: {dest} ({len(data)} байт)")
            if lang in auto_langs and normalize_auto and ext == 'srt':
                # та же пост-обработка, что в phook для yt-dlp-скачанных
                # автоматических субтитров
                normalize_srt_file(str(dest), overwrite=True, backup=keep_bak)
        except Exception as e:
            log_debug(f"Субтитры '{lang}': не удалось скачать вручную "
                      f"{pick.get('url')}: {e}")
    return written


def _subtitle_file_ready(f: Path) -> bool:
    """Готов ли файл субтитров (репорт 2027-01-01, сеанс 22:49: валидный VTT
    короткого ролика на 910 байт «не считался скачанным» из-за порога 1 КБ,
    и после УСПЕШНОЙ загрузки показывался ложный отказ с упоминанием чужого
    лимита 429). Готов = непустой файл, который либо заметно больше 1 КБ
    (как раньше), либо похож на субтитры по содержимому: тайминги «-->»,
    заголовок WEBVTT, XML субтитров или json3. Пустые/битые (0 байт, HTML
    страницы ошибки) готовыми не считаются."""
    try:
        size = f.stat().st_size
    except OSError:
        return False
    if size <= 0:
        return False
    if size > 1024:
        return True
    try:
        head = f.read_bytes()[:4096]
    except OSError:
        return False
    h = head.lstrip(b'\xef\xbb\xbf \t\r\n')
    return (b'-->' in h                      # srt/vtt: тайминги реплик
            or h[:6].upper() == b'WEBVTT'    # заголовок WebVTT
            or b'<transcript' in h          # srv1/srv2
            or b'<timedtext' in h           # srv3/ttml
            or b'<tt' in h                  # ttml/dfxp
            or b'"events"' in h)            # json3


def _missing_subtitle_langs(subtitle_options, output_path, output_name):
    """Языки, чей файл субтитров ещё не лежит рядом с видео (готовность —
    по размеру и содержимому, см. _subtitle_file_ready).
    Для автоматических языков годится и переименованный вариант
    <имя>.<lang>.auto.<fmt> (1.11.3): прежний запуск мог скачать и
    переименовать субтитры до сбоя — докачка не должна качать их заново."""
    sub_format = (subtitle_options or {}).get('subtitlesformat', 'srt')
    auto_langs = set((subtitle_options or {}).get('automatic_subtitles_langs') or [])
    missing = []
    for lang in (subtitle_options or {}).get('subtitleslangs') or []:
        cands = [Path(output_path) / f"{output_name}.{lang}.{sub_format}"]
        if lang in auto_langs:
            cands.append(Path(output_path) / f"{output_name}.{lang}.auto.{sub_format}")
        if not any(_subtitle_file_ready(f) for f in cands):
            missing.append(lang)
    return missing


def _download_subtitles_pass(url, cookie_file_path, info,
                              subtitle_options, output_path, output_name,
                              full_tmpl):
    """
    Отдельный проход yt-dlp только за субтитрами (skip_download) - после
    успешного скачивания видео (репорт пользователя 2026-12-29: yt-dlp
    пишет субтитры ДО скачивания видео, и лимит YouTube 429 на переводных
    авто-субтитрах (en - оригинал, ru - перевод) срывал всю загрузку, а
    повтор начинался заново и перекачивал даже уже скаченные языки, ещё
    подпитывая лимит). Теперь:
      - повторы идут только по отсутствующим языкам (файл на диске =
        язык готов, повтор его не трогает);
      - перед каждым языком пауза SUBTITLE_SLEEP (sleep_interval_subtitles);
      - при HTTP 429 пауза растёт: 60 -> 120 -> 240 -> 480 -> 600 c (потолок);
      - отказ субтитров НЕ роняет скачанное видео.
    Возвращает список языков, которые так и не удалось скачать (пустой = всё
    на месте). Нормализацию скачанных авто-субтитров делает тот же phook.
    """
    if not (subtitle_options.get('writeautomaticsub')
            or subtitle_options.get('writesubtitles')):
        return []
    remaining = _missing_subtitle_langs(subtitle_options, output_path, output_name)
    if not remaining:
        log_debug("Субтитры: все файлы уже на месте, отдельный проход не нужен")
        return []

    sub_format = subtitle_options.get('subtitlesformat', 'srt')
    last_file = [None]
    opts = {
        'skip_download'          : True,
        'outtmpl'                : full_tmpl,
        'overwrites'             : True,
        'quiet'                  : False,
        'writedescription'       : False,
        'writeinfojson'          : False,
        'subtitlesformat'        : sub_format,
        # Пауза перед каждым языком: без неё второй подряд запрос к endpoint
        # автоматических субтитров YouTube отвечает 429 (журнал 2026-12-29:
        # en скачивался, ru сразу за ним - отлуп)
        'sleep_interval_subtitles': max(0, int(SUBTITLE_SLEEP)),
        'progress_hooks'         : [lambda d: phook(d, last_file, subtitle_options,
                                                    output_name, output_path)],
    }
    if subtitle_options.get('writesubtitles'):
        opts['writesubtitles'] = True
    if subtitle_options.get('writeautomaticsub'):
        opts['writeautomaticsub'] = True
    if cookie_file_path:
        opts['cookiefile'] = cookie_file_path

    # Субтитры - дозагрузка к скачанному видео, а не повод качать его
    # заново: потолок попыток ниже общего MAX_RETRIES
    attempts_limit = min(MAX_RETRIES, 5)
    for attempt in range(1, attempts_limit + 1):
        opts['subtitleslangs'] = list(remaining)
        try:
            print(Fore.CYAN + f"Скачивание субтитров ({', '.join(remaining)}) отдельным проходом..."
                  + Style.RESET_ALL)
            log_debug(f"Субтитры отдельным проходом, попытка {attempt}/{attempts_limit}: "
                      f"{dict(opts, progress_hooks=['phook'])}")
            with yt_dlp.YoutubeDL(add_js_runtime(dict(opts))) as ydl:
                ydl.download([url])
            return _missing_subtitle_langs(subtitle_options, output_path, output_name)
        except DownloadError as e:
            err_text = str(e)
            err_l = err_text.lower()
            log_debug(f"Субтитры: DownloadError (попытка {attempt}/{attempts_limit}): {err_text}")
            # «unsafe file extension» (vk.py кладёт название дорожки в ext,
            # репорт 2026-12-21 23:03) - скачиваем напрямую из info и не
            # дёргаем yt-dlp повторами: причина воспроизводится каждый раз
            if ("unsafe file extension" in err_l
                    or "unusual and will be skipped" in err_l):
                print(Fore.YELLOW + "yt-dlp отказался писать субтитры с нестандартным "
                                    "расширением - скачиваю субтитры напрямую..." + Style.RESET_ALL)
                try:
                    _download_subtitles_manually(info, subtitle_options, output_path, output_name)
                except Exception as sub_err:
                    log_debug(f"Ручное скачивание субтитров упало: {sub_err}")
                break
            # Уже скачанные за попытку языки не повторяем
            remaining = _missing_subtitle_langs(subtitle_options, output_path, output_name)
            if not remaining:
                return []
            if "HTTP Error 429" in err_text or "Too Many Requests" in err_text:
                if attempt >= attempts_limit:
                    break       # попытки исчерпаны - зря не ждём
                pause = min(60 * 2 ** (attempt - 1), 600)
                # 1.11.6: без «YouTube» - субтитры качают и Vimeo, и другие
                # сайты (репорт 2027-01-01: подсказка про лимит YouTube
                # показывалась для Vimeo)
                print(Fore.YELLOW + f"Сервис ограничивает запросы субтитров (HTTP 429). "
                      f"Пауза {pause} с перед повтором ({attempt}/{attempts_limit})..." + Style.RESET_ALL)
                log_debug(f"Субтитры: HTTP 429, пауза {pause} с перед повтором "
                          f"({attempt}/{attempts_limit}), остались: {remaining}")
                time.sleep(pause)
                continue
            if attempt < attempts_limit and any(key in err_text for key in (
                    "HTTP Error 5", "timed out", "connection", "retry")):
                print(Fore.YELLOW + f"Ошибка загрузки субтитров (попытка {attempt}/{attempts_limit}) - "
                      f"повтор через 5 с..." + Style.RESET_ALL)
                time.sleep(5)
                continue
            break   # неизвестная ошибка (бот-чек и т.п.) - повторы не помогут
    return _missing_subtitle_langs(subtitle_options, output_path, output_name)


def download_video(
        url, video_id, audio_id,
        output_path, output_name,
        merge_format, platform,
        cookie_file_path=None,
        subtitle_options=None,
        comment_url=None):
    """
    Скачивает (и, при необходимости, сливает) выбранные потоки, затем
    отдельным проходом докачивает субтитры (репорт 2026-12-29: отказ
    субтитров, например лимит 429 YouTube, больше не срывает само видео).
    comment_url, если задан, записывается в поле «Комментарий» итогового
    файла (тег COMMENT / атом ©cmt) после успешного скачивания.
    Возвращает путь к итоговому файлу либо None.
    """
    full_tmpl = str(Path(output_path) / f"{output_name}.%(ext)s")
    log_debug(f"yt-dlp outtmpl: {full_tmpl}")

    ffmpeg_path = detect_ffmpeg_path()
    if not ffmpeg_path:
        print(Fore.RED + "FFmpeg не найден – установка обязательна." + Style.RESET_ALL)
        return None

    # --- Если выбран m3u8/HLS, используем ручное скачивание ---
    info = get_video_info(url, platform, cookie_file_path)
    # Куки, реально понадобившиеся извлечению, используем и для скачивания:
    # YouTube бот-чекает и сами скачивания без авторизации (журнал
    # 2026-12-21 20:12: инфо прошло без кук, скачивание упало с «not a bot»)
    cookie_file_path = info.get('__cookiefile__') or cookie_file_path
    hls_formats = [f for f in info.get('formats', []) if f.get('ext') == 'm3u8' and f.get('url')]
    if hls_formats:
        m3u8_url = hls_formats[-1]['url']
        print(Fore.YELLOW + "Обнаружен HLS-поток, запускается контролируемое скачивание фрагментов..." + Style.RESET_ALL)
        return download_hls_fragments(m3u8_url, output_path, output_name, cookie_file_path)
    
    # ---------------- 1. Формируем строку для --format -----------------
    # info здесь — из кэша get_video_info, т.е. тот же список форматов, что
    # показан в меню: по нему и строим запасные варианты (при скачивании
    # yt-dlp извлекает заново, и состав itag меняется)
    menu_formats = info.get('formats') or []
    menu_video_fmt = find_by_format_id(menu_formats, str(video_id), is_video=True) \
        if video_id else None
    menu_audio_fmt = find_by_format_id(menu_formats, str(audio_id), is_video=False) \
        if audio_id else None

    manifest_mode = False
    if isinstance(video_id, str) and '+' in video_id:          # bestvideo+bestaudio
        format_string = video_id
        manifest_mode = True
        log_debug(f"Используем составной формат: {format_string}")
    elif audio_id:                                             # видео + аудио
        format_string = build_format_string(
            video_id, audio_id,
            video_fmt=menu_video_fmt, audio_fmt=menu_audio_fmt,
            all_formats=menu_formats)
        log_debug(f"Выбрано два потока: {format_string}")
    else:                                                      # только видео
        format_string = build_format_string(
            video_id, video_fmt=menu_video_fmt, all_formats=menu_formats)
        log_debug(f"Выбран один поток: {format_string}")

    # ---------------- 2. Базовые опции yt-dlp --------------------------
    # Субтитры в этот запуск НЕ добавляем (репорт 2026-12-29): yt-dlp
    # пишет их ДО скачивания видео, и лимит YouTube 429 на переводных
    # авто-субтитрах срывал всю загрузку. Видео качается отдельно,
    # субтитры — отдельным проходом после него (_download_subtitles_pass).
    ydl_opts = {
        'format'           : format_string,
        'outtmpl'          : full_tmpl,
        'quiet'            : False,
        'ffmpeg_location'  : str(ffmpeg_path),
        'overwrites'       : True,
        'continuedl'       : True,
        # Обрыв сети не должен «завершать» фрагментную закачку пропуском
        # недоступных фрагментов (репорт 2027-01-01: при выключенном интернете
        # yt-dlp сыпал тысячами строк «Skipping fragment N» и «завершил»
        # скачивание битым файлом без .part, который при докачке считался
        # готовым). Отключённый пропуск = ошибка уходит в наш цикл повторов
        'skip_unavailable_fragments': False,
        'writedescription' : False,
        'writeinfojson'    : False,
        'writesubtitles'   : False,
        'progress_hooks'   : [],      # заполним ниже
    }

    # --- live_from_start для трансляций ---
    try:
        info = get_video_info(url, platform, cookie_file_path)
        # Если это трансляция (is_live) или формат m3u8 — добавляем опцию
        if info.get('is_live') or (isinstance(info.get('formats'), list) and any(f.get('ext') == 'm3u8' for f in info['formats'])):
            ydl_opts['live_from_start'] = True
            log_debug("Добавлена опция live_from_start для трансляции.")
    except Exception as e:
        log_debug(f"Не удалось определить is_live: {e}")

    if manifest_mode:                 # DASH/HLS – склейку доверяем yt-dlp
        ydl_opts['postprocessors'] = [{'key': 'FFmpegMerger'}]
        log_debug("Обнаружен поток-манифест – задействуем FFmpegMerger.")
    else:
        ydl_opts['merge_output_format'] = merge_format
        log_debug(f"merge_output_format = {merge_format}")

    if cookie_file_path:
        ydl_opts['cookiefile'] = cookie_file_path
        log_debug(f"cookiefile = {cookie_file_path}")

    # ---------------- 3. progress-hook & подготовка --------------------
    Path(output_path).mkdir(parents=True, exist_ok=True)
    # Битые промежуточные файлы потоков без .part (до 1.11.4 — пропуск
    # фрагментов при обрыве): yt-dlp счёл бы их готовыми и не перекачал —
    # проверяем размер и удаляем недокачанные ДО запуска yt-dlp
    _drop_truncated_stream_files(output_path, output_name, menu_formats)
    last_file = [None]
    ydl_opts['progress_hooks'] = [lambda d: phook(d, last_file, subtitle_options, output_name, output_path)]
    # Лог постобработки (склейка FFmpegMerger): раньше между «Файл скачан …»
    # и итоговым файлом в журнале не было ничего, и пауза на мерджере
    # (репорт 2026-12-29) была невидимой
    ydl_opts['postprocessor_hooks'] = [pphook]

    # ---------------- 4. Загрузка с повторами --------------------------
    err403_count = 0
    # Отключение сети (1.11.5): серия быстрых ошибок соединения без
    # скачанных байт — не расходует MAX_RETRIES, а ждёт появления сети
    # в пределах NET_WAIT_LIMIT (каждый скачанный кусок восстанавливает
    # бюджет ожидания — флакающий канал качается порциями как раньше)
    net_streak = 0
    netdown_budget = NET_WAIT_LIMIT
    prev_size = _parts_total(output_path, output_name)
    attempt = 0
    while True:
        attempt += 1
        try:
            log_debug(f"Запуск yt-dlp, попытка {attempt}/{MAX_RETRIES}: {ydl_opts}")
            with yt_dlp.YoutubeDL(add_js_runtime(ydl_opts)) as ydl:
                ydl.download([url])
            log_debug(f"yt-dlp завершил работу без ошибок (попытка {attempt}/{MAX_RETRIES})")

            # ---- поиск итогового файла ----
            # После склейки FFmpegMerger исходные .fXXX-файлы удаляются,
            # поэтому имя берём из папки
            candidate = last_file[0] or full_tmpl.replace('%(ext)s', merge_format)
            if not Path(candidate).is_file():
                candidate = None
                base_low = output_name.lower()
                for fn in Path(output_path).iterdir():
                    if fn.name.lower().startswith(base_low) and fn.name.lower().endswith(f'.{merge_format}'):
                        candidate = str(fn.resolve())
                        break
            if not candidate or not Path(candidate).is_file():
                log_debug(f"Итоговый файл после скачивания не найден (last_file={last_file[0]!r})")
                return None
            log_debug(f"Итоговый файл после скачивания: {candidate}")

            # ---- субтитры отдельным проходом (репорт 2026-12-29) ----
            if subtitle_options:
                missing = _download_subtitles_pass(
                    url, cookie_file_path, info, subtitle_options,
                    output_path, output_name, full_tmpl)
                if missing:
                    # 1.11.6: без ложного «YouTube ограничивает запросы
                    # (HTTP 429)» - здесь оказываются и другие причины
                    # (например, субтитры недоступны на сайте), а сообщение
                    # показывалось и для не-YouTube платформ
                    print(Fore.YELLOW + f"Субтитры ({', '.join(missing)}) скачать не удалось. "
                          f"Видео скачано без них; повторный запуск этого видео дозагрузит "
                          f"только отсутствующие субтитры." + Style.RESET_ALL)
                    log_debug(f"Субтитры не скачаны: {missing}")

            if comment_url:
                set_comment_tag(candidate, comment_url)
            return candidate

        except DownloadError as e:
            err_text = str(e)
            retriable = is_retriable_download_error(err_text)
            # при извлечении тоже повторяем — обрыв сети не должен ронять
            # закачку фатально (репорт 2027-01-01: «Unable to download API
            # page» сразу завершал докачку); фрагментные сбои - тоже
            # (is_retriable_download_error, 1.11.6): повтор продолжает
            # закачку с того же фрагмента, без пропусков

            log_debug(f"DownloadError: {err_text} (retriable={retriable})")

            # --- Бот-чек при скачивании без кук: подключаем куки и повторяем ---
            err_l = err_text.lower()
            if ("sign in" in err_l or "not a bot" in err_l) \
                    and 'cookiefile' not in ydl_opts and 'cookiesfrombrowser' not in ydl_opts:
                cf = cookie_file_path or (
                    COOKIES_YT if platform == "youtube" and Path(COOKIES_YT).is_file() else None)
                if cf:
                    ydl_opts['cookiefile'] = cf
                    cookie_file_path = cf
                    log_debug(f"Бот-чек при скачивании: подключаю cookiefile {cf} и повторяю")
                    continue

            # --- Субтитры в этой фазе не участвуют (репорт 2026-12-29):
            # «unsafe file extension» и HTTP 429 на субтитрах обрабатывает
            # отдельный проход _download_subtitles_pass после скачивания
            # видео; раньше повтор из-за субтитров перекачивал и сам видео.

            # --- Обработка ошибки HTTP 416 ---
            part_416_found = False
            if "HTTP Error 416" in err_text or "Requested range not satisfiable" in err_text:
                # Попробуем найти .part-файл и сравнить его размер с ожидаемым
                part_file = None
                final_file = None
                base_path = Path(output_path) / output_name
                found_parts = []
                # Возможные расширения
                ext_try = None
                for ext_try in ("mp4", "mkv", "webm", "avi", "m4a", "mp3"):
                    # Стандартный вариант
                    candidate_part = str(base_path) + f".{ext_try}.part"
                    candidate_final = str(base_path) + f".{ext_try}"
                    if Path(candidate_part).exists():
                        part_file = candidate_part
                        final_file = candidate_final
                        found_parts.append(candidate_part)
                        break
                    # Вариант с суффиксом .f{video_id}
                    candidate_part2 = str(base_path) + f".f{video_id}.{ext_try}.part"
                    candidate_final2 = str(base_path) + f".f{video_id}.{ext_try}"
                    if Path(candidate_part2).exists():
                        part_file = candidate_part2
                        final_file = candidate_final2
                        found_parts.append(candidate_part2)
                        break
                    # Вариант с суффиксом .f{audio_id}
                    if audio_id:
                        candidate_part3 = str(base_path) + f".f{audio_id}.{ext_try}.part"
                        candidate_final3 = str(base_path) + f".f{audio_id}.{ext_try}"
                        if Path(candidate_part3).exists():
                            part_file = candidate_part3
                            final_file = candidate_final3
                            found_parts.append(candidate_part3)
                            break
                log_debug(f"Проверены .part-файлы: {found_parts}")
                if part_file and final_file:
                    part_416_found = True
                    part_size = Path(part_file).stat().st_size
                    log_debug(f"Найден .part-файл: {part_file}, размер: {part_size}")
                    try:
                        info = get_video_info(url, platform, cookie_file_path)
                        formats = info.get("formats", [])
                        expected_size = None
                        for f in formats:
                            if f.get("ext") == ext_try and f.get("filesize"):
                                expected_size = f["filesize"]
                                break
                        log_debug(f"Ожидаемый размер: {expected_size}")

                        # --- Проверяем аудиофайл, если скачивается отдельно ---
                        audio_part_file = None
                        audio_final_file = None
                        audio_expected_size = None
                        audio_ok = True
                        if audio_id:
                            for ext_try_a in ("m4a", "mp3", "webm", "aac"):
                                candidate_audio_part = str(base_path) + f".f{audio_id}.{ext_try_a}.part"
                                candidate_audio_final = str(base_path) + f".f{audio_id}.{ext_try_a}"
                                if Path(candidate_audio_part).exists():
                                    audio_part_file = candidate_audio_part
                                    audio_final_file = candidate_audio_final
                                    for f in formats:
                                        if f.get("format_id") == str(audio_id) and f.get("ext") == ext_try_a and f.get("filesize"):
                                            audio_expected_size = f["filesize"]
                                            break
                                    break
                            if audio_part_file:
                                audio_part_size = Path(audio_part_file).stat().st_size
                                audio_ok = (audio_expected_size and audio_part_size >= audio_expected_size) or (not audio_expected_size and audio_part_size > 5 * 1024 * 1024)

                        # --- Переименовываем видео и аудио, если оба скачаны ---
                        video_ok = (expected_size and part_size >= expected_size) or (not expected_size and part_size > 10 * 1024 * 1024)
                        if video_ok and audio_ok:
                            if part_file is not None and final_file is not None:
                                Path(part_file).rename(final_file)
                                log_debug(f"Переименован видеофайл: {part_file} → {final_file}")
                                print(Fore.YELLOW + f"\nФайл {part_file} был скачан полностью, переименован в {final_file}." + Style.RESET_ALL)
                            if audio_id and audio_part_file is not None and audio_final_file is not None:
                                Path(audio_part_file).rename(audio_final_file)
                                log_debug(f"Переименован аудиофайл: {audio_part_file} → {audio_final_file}")
                                print(Fore.YELLOW + f"\nАудиофайл {audio_part_file} был скачан полностью, переименован в {audio_final_file}." + Style.RESET_ALL)
                            # После переименования НЕ возвращаем, а продолжаем выполнение!
                        elif video_ok and not audio_ok and audio_id:
                            print(Fore.YELLOW + "\nВидео скачано, но аудиофайл ещё не завершён. Ожидание аудио..." + Style.RESET_ALL)
                            log_debug("Видео скачано, аудио не завершено. Продолжаем попытки.")
                        elif not video_ok:
                            print(Fore.YELLOW + "\nВидео ещё не завершено. Ожидание..." + Style.RESET_ALL)
                            log_debug("Видео не завершено. Продолжаем попытки.")
                        # Не возвращаем, чтобы цикл попыток продолжался!
                    except Exception as info_err:
                        log_debug(f"Ошибка при попытке получить размер видео/аудио: {info_err}")
                else:
                    log_debug("HTTP 416: .part-файл не найден или не удалось обработать.")
                # 1.11.7 (аудит): комментарий «продолжаем попытки» был неправдой — код
                # проваливался в общий raise, и закачка помечалась проваленной ДАЖЕ
                # ПОСЛЕ переименования готовых .part в итоговые имена. Теперь при
                # найденном .part продолжаем цикл попыток (не бесконечно: потолок
                # MAX_RETRIES как у всех): переименованные файлы без .part yt-dlp
                # считает готовыми и доводит до конца (мерджер для пары),
                # недокачанные — докачивает с места (continuedl)
                if part_416_found and attempt < MAX_RETRIES:
                    log_debug(f"HTTP 416: временные файлы есть — продолжаем попытки "
                              f"({attempt}/{MAX_RETRIES})")
                    time.sleep(5)
                    continue

            # Доп. проверка на блокировку .part-файла
            if "being used by another process" in err_text or "access is denied" in err_text.lower():
                log_debug("Попытка устранить блокировку .part-файла.")
                try:
                    part_file = None
                    base_path = Path(output_path) / output_name
                    for ext_try in ("mp4", "mkv", "webm", "avi", "m4a", "mp3"):
                        # Стандартный вариант
                        part_candidate = str(base_path) + f".{ext_try}.part"
                        if Path(part_candidate).exists():
                            part_file = part_candidate
                            break
                        # Вариант с суффиксом .f{video_id}
                        part_candidate2 = str(base_path) + f".f{video_id}.{ext_try}.part"
                        if Path(part_candidate2).exists():
                            part_file = part_candidate2
                            break
                        # Вариант с суффиксом .f{audio_id}
                        if audio_id:
                            part_candidate3 = str(base_path) + f".f{audio_id}.{ext_try}.part"
                            if Path(part_candidate3).exists():
                                part_file = part_candidate3
                                break

                    if part_file:
                        try:
                            for proc in psutil.process_iter(['pid', 'name']):
                                try:
                                    for f in proc.open_files():
                                        if Path(f.path).resolve() == Path(part_file).resolve():
                                            pname = proc.name()
                                            pid = proc.pid
                                            log_debug(f"Файл блокирует: {pname} (PID {pid})")
                                            print(Fore.RED + f"Файл блокирует {pname} (PID {pid}) — закрой процесс и повтори." + Style.RESET_ALL)
                                            break
                                except (psutil.NoSuchProcess, psutil.AccessDenied):
                                    continue
                        except ImportError:
                            log_debug("psutil не установлен — не можем определить блокирующий процесс.")

                        # Попробуем удалить файл (на свой страх и риск)
                        try:
                            Path(part_file).unlink()
                            log_debug("Удалили .part-файл.")
                        except Exception as del_err:
                            log_debug(f"Не удалось удалить файл: {del_err}")
                except Exception as general_err:
                    log_debug(f"Ошибка в блоке устранения блокировки: {general_err}")

            # --- Обновление куков перед повтором / 403-повтор (1.11.3) ---
            # HTTP 403: yt-dlp считает ошибку неповторяемой, но ссылка
            # googlevideo могла устареть за время долгой докачки по частям
            # (или сработал лимит) — новый запуск скачивания извлекает
            # свежие ссылки и обычно проходит. Повторяем с растущей паузой
            # 30/60/120 с, потолок MAX_403_RETRIES, затем фатально как раньше.
            is_403 = ("HTTP Error 403" in err_text) or ("HTTP 403" in err_text)
            if is_403 and err403_count >= MAX_403_RETRIES:
                log_debug(f"HTTP 403: 403-повторы исчерпаны ({err403_count}) — остановка")
                raise

            # --- Отключение сети (1.11.5, репорт 2027-01-01) ---
            # «Кластер» повторов: серия быстрых соединительных ошибок
            # без роста временных файлов = сеть отвалилась, а не флакает.
            # Проверка ДО счётчика попыток: сгоревший MAX_RETRIES не должен
            # мешать дождаться сеть (при MAX_RETRIES=500 — см. настройку).
            size_now = _parts_total(output_path, output_name)
            if size_now > prev_size:
                # Канал качает куски между обрывами — «нестабильный»,
                # это норма: серию обнуляем, бюджет ожидания восстанавливаем
                net_streak = 0
                netdown_budget = NET_WAIT_LIMIT
            elif is_network_error(err_text):
                net_streak += 1
            else:
                net_streak = 0
            prev_size = max(prev_size, size_now)
            if net_streak >= NET_DOWN_THRESHOLD and netdown_budget > 0:
                log_debug(f"Отключение сети: {net_streak} ошибки соединения подряд "
                          f"без прогресса (временные файлы {size_now} байт) — режим "
                          f"ожидания сети (бюджет {int(netdown_budget)} с)")
                net_up, waited = _wait_for_network(url, netdown_budget)
                netdown_budget -= waited
                if not net_up:
                    print(Fore.RED + f"Сеть не появилась за {_fmt_secs(waited)} — останавливаю закачку "
                          f"(запись сохранена: при следующем запуске будет предложена докачка)."
                          + Style.RESET_ALL)
                    raise
                net_streak = 0
                attempt = 0   # сеть вернулась — попытки считаем заново, лимит цел
                continue
            if not (attempt < MAX_RETRIES and (retriable or is_403)):
                raise
            if is_403:
                err403_count += 1
                pause = min(30 * 2 ** (err403_count - 1), 120)
                print(Fore.YELLOW + f"Сервер ответил 403 (ссылка на поток могла устареть "
                      f"за время докачки). Повтор через {pause} с со свежей ссылкой "
                      f"(403-повтор {err403_count}/{MAX_403_RETRIES})…" + Style.RESET_ALL)
            else:
                print(Fore.YELLOW + f"Обрыв загрузки (попытка {attempt}/{MAX_RETRIES}) – повтор через 5 с…" + Style.RESET_ALL)
            if retriable and attempt < MAX_RETRIES and not is_network_error(err_text):
                # Сетевой сбой (обрыв/таймаут): куки ни при чём, перекачивать их
                # бессмысленно (репорт 2026-12-27: обрыв 10054 уходил в проверку
                # кук, падал о тот же мёртвый канал и поднимал «фатальную
                # авторизацию») - просто повторяем попытку.
                # 1.11.6: куки обновляем для ЛЮБОЙ платформы (вплоть до
                # generic): нужен-то один и тот же универсальный поиск,
                # а карты платформ в каждом месте вызова рассинхронизировались
                # (в этой карте, например, не было telegram)
                new_cookie_file = get_platform_cookies(platform, url)
                if new_cookie_file:
                    cookie_file_path = new_cookie_file
                    ydl_opts['cookiefile'] = cookie_file_path
                    log_debug(f"Перед повтором обновили cookiefile: {cookie_file_path}")
            time.sleep(pause if is_403 else 5)
            continue

        except Exception as e:
            # Любая другая ошибка – пробрасываем после логирования
            log_debug(f"Непредвиденная ошибка (попытка {attempt}): {e}\n{traceback.format_exc()}")
            raise

def download_hls_fragments(m3u8_url, output_path, output_name, cookie_file_path=None, max_retries=None):
    """
    Скачивает HLS-фрагменты вручную, объединяет их в итоговый файл.
    Не пропускает фрагменты, делает повторные попытки.
    Поддержка куки-файлов.
    """
    if max_retries is None:
        max_retries = MAX_RETRIES
    temp_folder = Path(output_path) / f"{output_name}_frags"
    temp_folder.mkdir(parents=True, exist_ok=True)

    # --- Загружаем куки, если указаны ---
    cookies = None
    if cookie_file_path and Path(cookie_file_path).is_file():
        cj = http.cookiejar.MozillaCookieJar(cookie_file_path)
        cj.load(ignore_discard=True, ignore_expires=True)
        cookies = requests.utils.dict_from_cookiejar(cj)

    m3u8_resp = run_interruptible(lambda: requests.get(m3u8_url, timeout=15, cookies=cookies),
                                  label="манифест m3u8")
    if not m3u8_resp.ok:
        print(Fore.RED + f"Не удалось получить m3u8: {m3u8_url}" + Style.RESET_ALL)
        return None
    lines = m3u8_resp.text.splitlines()
    fragment_urls = [line.strip() for line in lines if line and not line.startswith("#")]
    print(Fore.YELLOW + f"Всего фрагментов: {len(fragment_urls)}" + Style.RESET_ALL)

    for idx, frag_url in enumerate(fragment_urls, 1):
        frag_name = f"frag_{idx:04d}.ts"
        frag_path = temp_folder / frag_name
        # Докачка HLS (1.11.3): фрагмент записывается во временный файл и
        # переименовывается только после полного получения — существующий
        # frag_*.ts гарантированно целый, при повторном запуске пропускаем
        # его и не перекачиваем (обрыв оставлял папку _frags целиком)
        if frag_path.exists() and frag_path.stat().st_size > 0:
            print(Fore.CYAN + f"Фрагмент {idx}/{len(fragment_urls)} уже скачан — пропускаю." + Style.RESET_ALL)
            continue
        success = False
        # Отключение сети (1.11.5): серия сетевых ошибок — сначала ждём
        # появления сети в пределах бюджета (не расходуя попытки), и только
        # потом спрашиваем пользователя, как раньше
        netdown_budget = NET_WAIT_LIMIT
        while not success:
            last_err_text = ''
            for attempt in range(1, max_retries + 1):
                try:
                    # Прерываемый вызов (1.11.5): фрагмент может качаться
                    # минуту и дольше — Ctrl+C должен срабатывать сразу
                    frag_resp = run_interruptible(
                        lambda: requests.get(frag_url, timeout=15, cookies=cookies),
                        label=f"фрагмент {idx}")
                    if frag_resp.ok and frag_resp.content:
                        tmp_path = frag_path.parent / (frag_path.name + '.tmp')
                        with open(tmp_path, "wb") as f:
                            f.write(frag_resp.content)
                        tmp_path.replace(frag_path)
                        print(Fore.GREEN + f"Фрагмент {idx}/{len(fragment_urls)} скачан." + Style.RESET_ALL)
                        success = True
                        break
                    else:
                        print(Fore.YELLOW + f"Фрагмент {idx} не скачан (попытка {attempt})." + Style.RESET_ALL)
                except Exception as e:
                    last_err_text = str(e)
                    print(Fore.RED + f"Ошибка скачивания фрагмента {idx} (попытка {attempt}): {e}" + Style.RESET_ALL)
                time.sleep(2)
            if success:
                break
            if last_err_text and is_network_error(last_err_text) and netdown_budget > 0:
                net_up, waited = _wait_for_network(m3u8_url, netdown_budget)
                netdown_budget -= waited
                if net_up:
                    continue   # сеть вернулась — пробуем фрагмент заново
            break   # сеть не дождались / ошибка не сетевая — вопрос пользователю
        if not success:
            print(Fore.RED + f"Не удалось скачать фрагмент {idx} после {max_retries} попыток." + Style.RESET_ALL)
            # 1.11.8: при закрытом stdin (WinRM/перенаправление) ask() возвращает
            # Enter-ответ «повторить» — без счётчика цикл повторялся бы бесконечно
            # в необслуживаемом сеансе. Даём 3 автопаузы, затем чистое прерывание
            # (запись в журнале докачки сохранена — vdl -r продолжит с этого
            # же фрагмента, манифест переизвлекается заново).
            dead_retries = 0
            while True:
                user_input = ask(Fore.CYAN + f"Повторить попытки для фрагмента {idx}? (1 — да, 0 — прервать, Enter = 1): " + Style.RESET_ALL).strip()
                if user_input in ("", "1"):
                    if stdin_dead():
                        dead_retries += 1
                        if dead_retries > 3:
                            print(Fore.RED + f"Фрагмент {idx} не скачивается, ввод недоступен — прерываю закачку." + Style.RESET_ALL)
                            print(Fore.YELLOW + "Запись о закачке сохранена: «vdl -r» продолжит её с этого же фрагмента." + Style.RESET_ALL)
                            log_debug(f"Фрагмент {idx}: 3 автоповтора при закрытом stdin — прерывание закачки")
                            return None
                    print(Fore.YELLOW + f"Повторяем попытки для фрагмента {idx}..." + Style.RESET_ALL)
                    # Снова пробуем max_retries раз
                    for attempt in range(1, max_retries + 1):
                        try:
                            frag_resp = run_interruptible(
                                lambda: requests.get(frag_url, timeout=15, cookies=cookies),
                                label=f"фрагмент {idx}")
                            if frag_resp.ok and frag_resp.content:
                                tmp_path = frag_path.parent / (frag_path.name + '.tmp')
                                with open(tmp_path, "wb") as f:
                                    f.write(frag_resp.content)
                                tmp_path.replace(frag_path)
                                print(Fore.GREEN + f"Фрагмент {idx}/{len(fragment_urls)} скачан." + Style.RESET_ALL)
                                success = True
                                break
                            else:
                                print(Fore.YELLOW + f"Фрагмент {idx} не скачан (попытка {attempt})." + Style.RESET_ALL)
                        except Exception as e:
                            print(Fore.RED + f"Ошибка скачивания фрагмента {idx} (попытка {attempt}): {e}" + Style.RESET_ALL)
                        time.sleep(2)
                    if success:
                        break  # выходим из while True, продолжаем цикл по фрагментам
                elif user_input == "0":
                    print(Fore.RED + "Загрузка прервана пользователем." + Style.RESET_ALL)
                    return None
                else:
                    print(Fore.YELLOW + "Некорректный ввод. Введите 1 (повторить) или 0 (прервать)." + Style.RESET_ALL)
    # Объединяем фрагменты через ffmpeg
    concat_file = temp_folder / "frags.txt"
    with open(concat_file, "w", encoding="utf-8") as f:
        for idx in range(1, len(fragment_urls) + 1):
            f.write(f"file '{temp_folder / f'frag_{idx:04d}.ts'}'\n")
    final_file = Path(output_path) / f"{output_name}.mp4"
    ffmpeg_cmd = [
        ffmpeg_exec(), "-y", "-f", "concat", "-safe", "0",
        "-i", str(concat_file),
        "-c", "copy", str(final_file)
    ]
    print(Fore.YELLOW + "Объединение фрагментов..." + Style.RESET_ALL)
    try:
        subprocess.run(ffmpeg_cmd, check=True)
        print(Fore.GREEN + f"Видео собрано: {final_file}" + Style.RESET_ALL)
        # --- Очистка временных файлов (1.11.7: rmtree с ignore_errors — rmdir
        # на непустой папке (зависший .tmp от оборванной записи фрагмента)
        # раньше ронял УСПЕШНУЮ склейку в «Ошибка при объединении») ---
        shutil.rmtree(temp_folder, ignore_errors=True)
        return str(final_file)
    except Exception as e:
        print(Fore.RED + f"Ошибка при объединении: {e}" + Style.RESET_ALL)
        return None

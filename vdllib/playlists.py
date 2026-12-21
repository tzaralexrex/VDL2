# -*- coding: utf-8 -*-
# Плейлисты и каналы: пагинация, обход, выбор позиций, обработка
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 2316-2968)

import re
import shutil
import time
import traceback
from pathlib import Path

from .config import MAX_RETRIES, PAGE_SIZE, PAGE_TIMEOUT
from .cookies import CookieAuthFatalError
from .deps import DownloadError, Fore, Style
from .downloader import download_video, fallback_download
from . import state
from .formats import choose_format, find_best_audio, find_best_video, find_by_format_id
from .fs_utils import get_unique_filename, parse_selection
from .logger import log_debug
from .output import ask_output_format
from .subtitles import ask_and_select_subtitles
from .ui import wait_keys
from .video_info import is_video_unavailable_error, safe_get_video_info

def print_playlist_paginated(entries, page_size=PAGE_SIZE, timeout=PAGE_TIMEOUT, playlist_title=None, auto_mode=False):
    """
    Выводит список видео плейлиста порциями по page_size.
    После каждой порции ждёт Enter или timeout секунд.
    Если нажата Space — таймер останавливается, ждём только Enter.
    После полного вывода спрашивает, сохранить ли список в файл.
    Возвращает путь к сохранённому файлу списка (или None).
    Поддержка: Windows, MacOS, Linux.
    """
    log_debug(f"print_playlist_paginated: entries_count={len(entries)}, title={playlist_title}")
    total = len(entries)
    all_lines = []
    saved_list_path = None

    # --- Определяем основной канал (channel_id) ---
    main_channel_id = None
    for entry in entries:
        if entry.get('channel_id'):
            main_channel_id = entry['channel_id']
            break

    # --- Проверяем наличие чужих видео ---
    has_other_channel = False
    for entry in entries:
        if entry.get('channel_id') and main_channel_id and entry['channel_id'] != main_channel_id:
            has_other_channel = True
            break

    if has_other_channel:
        print(Fore.YELLOW + "В плейлисте присутствуют видео с других каналов, номер — в квадратных скобках" + Style.RESET_ALL)

    for start in range(0, total, page_size):
        end = min(start + page_size, total)
        for idx in range(start, end):
            entry = entries[idx]
            title = entry.get('title') or entry.get('id') or f'Видео {idx+1}'
            # --- Если видео с другого канала, выводим номер в квадратных скобках ---
            if entry.get('channel_id') and main_channel_id and entry['channel_id'] != main_channel_id:
                line = f"[{idx+1}]. {title}"
            else:
                line = f"{idx+1}. {title}"
            print(line)
            all_lines.append(line)
        if end < total:
            print(Fore.CYAN + f"\nПоказано {end} из {total}. Enter — далее, Space — пауза, или ожидание {timeout} сек..." + Style.RESET_ALL)
            wait_only_enter = [False]
            enter_pressed = [False]

            wait_keys(wait_only_enter, enter_pressed, timeout)
    # --- После полного вывода ---
    if playlist_title:
        default_filename = f"{playlist_title}.txt"
    else:
        default_filename = "playlist.txt"

    save_list = True  # по умолчанию сохраняем
    if auto_mode:
        answer = "1"
    else:
        answer = input(
            Fore.CYAN + f"\nСохранить список видео в файл '{default_filename}'? (Enter — сохранить, 0 или - — не сохранять): " + Style.RESET_ALL
        ).strip()
    if answer in ("0", "-"):
        save_list = False
    if save_list:
        try:
            with open(default_filename, "w", encoding="utf-8") as f:
                for line in all_lines:
                    f.write(line + "\n")
            print(Fore.GREEN + f"Список сохранён в файл: {default_filename}" + Style.RESET_ALL)
            saved_list_path = str(Path(default_filename).resolve())
        except Exception as e:
            print(Fore.RED + f"Ошибка при сохранении файла: {e}" + Style.RESET_ALL)
    return saved_list_path

def expand_channel_entries(entries, platform, cookie_file_to_use, level=0):
    """
    Рекурсивно раскрывает только разделы/плейлисты, но НЕ делает запросов к каждому видео.
    Возвращает список элементов, где каждый — это видео (url/id/title), но без подробной info.
    Поддержка: Windows, MacOS, Linux.
    """
    expanded = []
    indent = "  " * level
    for entry in entries:
        # Если это раздел/плейлист — раскрываем его
        if entry.get('_type') == 'playlist' or ('url' in entry and not entry.get('formats') and not entry.get('ie_key') == 'Youtube'):
            title = entry.get('title') or entry.get('id') or entry.get('url')
            url = entry.get('url') or entry.get('webpage_url')
            if url:
                info = safe_get_video_info(url, platform, cookie_file_to_use)
                subentries = info.get('entries', [])
                print(Fore.MAGENTA + f"{indent}→ Найден раздел/плейлист: {title} ({len(subentries)} видео)" + Style.RESET_ALL)
                expanded.extend(expand_channel_entries(subentries, platform, cookie_file_to_use, level=level+1))
        # Если это видео (url/id/title), но НЕ плейлист — просто добавляем, не раскрываем!
        elif entry.get('_type') == 'url' or ('url' in entry and not entry.get('_type')):
            expanded.append(entry)
        # Иногда yt-dlp возвращает видео с _type='video' (например, для одиночных видео)
        elif entry.get('_type') == 'video' or 'formats' in entry:
            expanded.append(entry)
    return expanded

def has_nested_playlists(pls):
    """
    Проверяет, есть ли вложенные плейлисты.
    Поддержка: Windows, MacOS, Linux.
    """
    return any(pl.get("sub_playlists") for pl in pls)

def collect_playlists(entries, platform, cookie_file_to_use, level=0):
    """
    Рекурсивно строит структуру: [{title, videos, sub_playlists}]
    Корректно различает настоящие видео и плейлисты для YouTube /playlists.
    Поддержка: Windows, MacOS, Linux.
    """
    log_debug(f"collect_playlists: level={level}, entries_count={len(entries)}")
    playlists = []
    playlist_entries = []
    video_entries = []

    for e in entries:
        # Если это плейлист (YouTube: _type=url и url содержит playlist?list=...)
        if (e.get('_type') == 'playlist' or
            (e.get('_type') == 'url' and 'playlist?list=' in (e.get('url') or ''))):
            playlist_entries.append(e)
        # Если это видео
        elif e.get('_type') in ('url', 'video') or ('formats' in e):
            video_entries.append(e)

    for entry in playlist_entries:
        title = entry.get('title') or entry.get('id') or entry.get('url')
        url = entry.get('url') or entry.get('webpage_url')
        info = safe_get_video_info(url, platform, cookie_file_to_use)
        subentries = info.get('entries', [])
        log_debug(f"collect_playlists: subentries для '{title}' (count={len(subentries)})")
        # Разделяем вложенные плейлисты и видео
        sub_playlist_entries = [e for e in subentries if (e.get('_type') == 'playlist' or (e.get('_type') == 'url' and 'playlist?list=' in (e.get('url') or '')))]
        sub_video_entries = [e for e in subentries if e.get('_type') in ('url', 'video') or ('formats' in e)]
        sub_playlists = collect_playlists(subentries, platform, cookie_file_to_use, level=level+1) if sub_playlist_entries else []
        only_videos = len(subentries) == len(sub_video_entries)
        if only_videos:
            playlists.append({
                "title": title,
                "videos": sub_video_entries,
                "sub_playlists": []
            })
        else:
            playlists.append({
                "title": title,
                "videos": [],
                "sub_playlists": sub_playlists
            })

    if video_entries:
        playlists.append({
            "title": "Без раздела",
            "videos": video_entries,
            "sub_playlists": []
        })
    log_debug(f"collect_playlists: playlists на уровне {level}: {str(playlists)[:500]}")
    return playlists

def process_playlists(playlists, output_path, auto_mode, platform, args, cookie_file_to_use, parent_path=""):
    """
    Обрабатывает плейлисты: выводит, спрашивает, запускает скачивание.
    Поддержка: Windows, MacOS, Linux.
    """
    for pl in playlists:
        pl_title = pl["title"] or "playlist"
        print(Fore.MAGENTA + f"\nНачало обработки плейлиста: {pl_title}" + Style.RESET_ALL)        
        folder = Path(output_path) / re.sub(r'[<>:"/\\|?*!]', '', pl_title)
        if pl["videos"]:
            print(Fore.CYAN + f"\nПлейлист: {pl_title} ({len(pl['videos'])} видео)" + Style.RESET_ALL)
            saved_list_path = print_playlist_paginated(pl["videos"], page_size=PAGE_SIZE, timeout=PAGE_TIMEOUT, playlist_title=pl_title)
            if saved_list_path and Path(saved_list_path).is_file():
                try:
                    dest_path = folder / Path(saved_list_path).name
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.move(saved_list_path, dest_path)
                    print(Fore.GREEN + f"Список видео перемещён в папку плейлиста: {dest_path}" + Style.RESET_ALL)
                except Exception as e:
                    print(Fore.RED + f"Не удалось переместить файл списка: {e}" + Style.RESET_ALL)
            print(Fore.CYAN + "\nВведите номера видео для скачивания (через запятую, пробелы, диапазоны через тире).\nEnter или 0 — скачать все:" + Style.RESET_ALL)
            sel = input(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL)
            selected_indexes = parse_selection(sel, len(pl["videos"]))
            selected_indexes = sorted(selected_indexes)
            if not selected_indexes:
                print(Fore.YELLOW + "Не выбрано ни одного видео. Пропуск плейлиста." + Style.RESET_ALL)
                continue
            print(Fore.GREEN + f"Будут скачаны видео: {', '.join(str(i) for i in selected_indexes)}" + Style.RESET_ALL)
            log_debug(f"Выбраны номера видео для скачивания из '{pl_title}': {selected_indexes}")

            # --- Выбор ручной/автоматический режим для этого подплейлиста ---
            cmdline_auto_mode = auto_mode
            local_auto_mode = cmdline_auto_mode
            if not cmdline_auto_mode:
                user_auto = input(Fore.CYAN + "\nВыбрать параметры вручную для каждого видео? (1 — вручную, 0 — автоматически, Enter = 0): " + Style.RESET_ALL).strip()
                local_auto_mode = False if user_auto == '1' else True

            if local_auto_mode:
                first_idx = selected_indexes[0]
                entry = pl["videos"][first_idx - 1]
                entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                if not entry_url:
                    print(Fore.RED + f"Не удалось получить ссылку для первого видео. Пропуск." + Style.RESET_ALL)
                    continue
                print(Fore.YELLOW + f"\n=== Видео {first_idx} из плейлиста '{pl_title}' (выбор параметров) ===" + Style.RESET_ALL)
                try:
                    entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                except DownloadError as e:
                    if is_video_unavailable_error(e):
                        print(Fore.YELLOW + f"Видео {first_idx} ещё недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                        log_debug(f"Видео {first_idx} недоступно: {e}")
                        continue
                    else:
                        print(f"\n{Fore.RED}Ошибка загрузки видео {first_idx}: {e}{Style.RESET_ALL}")
                        log_debug(f"Ошибка загрузки видео {first_idx}: {e}")
                        continue
                except Exception as e:
                    print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {first_idx}: {e}{Style.RESET_ALL}")
                    log_debug(f"Ошибка при скачивании видео {first_idx}: {e}\n{traceback.format_exc()}")
                    continue

                video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(entry_info['formats'], auto_mode=False, bestvideo=args.bestvideo, bestaudio=args.bestaudio)
                subtitle_download_options = ask_and_select_subtitles(entry_info, auto_mode=False)
                chapters = entry_info.get("chapters")
                has_chapters = isinstance(chapters, list) and len(chapters) > 0
                output_format = ask_output_format(
                    desired_ext,
                    auto_mode=False,
                    subtitle_options=subtitle_download_options,
                    has_chapters=has_chapters
                )

                for idx in selected_indexes:
                    entry = pl["videos"][idx - 1]
                    entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                    if not entry_url:
                        print(Fore.RED + f"Не удалось получить ссылку для видео {idx}. Пропуск." + Style.RESET_ALL)
                        continue
                    print(Fore.YELLOW + f"\n=== Видео {idx} из плейлиста '{pl_title}' (автоматический режим) ===" + Style.RESET_ALL)
                    try:
                        try:
                            entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                        except DownloadError as e:
                            if is_video_unavailable_error(e):
                                print(Fore.YELLOW + f"Видео {idx} ещё недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                                log_debug(f"Видео {idx} недоступно: {e}")
                                continue
                            else:
                                print(f"\n{Fore.RED}Ошибка загрузки видео {idx}: {e}{Style.RESET_ALL}")
                                log_debug(f"Ошибка загрузки видео {idx}: {e}")
                                continue
                        except Exception as e:
                            print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
                            log_debug(f"Ошибка при скачивании видео {idx}: {e}\n{traceback.format_exc()}")
                            continue
                        video_fmt_auto = find_by_format_id(entry_info['formats'], video_id, is_video=True)
                        audio_fmt_auto = find_by_format_id(entry_info['formats'], audio_id, is_video=False) if audio_id else None
                        if not video_fmt_auto:
                            video_fmt_auto = find_best_video(entry_info['formats'], video_ext)
                        if audio_id and not audio_fmt_auto:
                            audio_fmt_auto = find_best_audio(entry_info['formats'], audio_ext)
                        video_id_auto = video_fmt_auto.get('format_id') if video_fmt_auto else None
                        audio_id_auto = audio_fmt_auto.get('format_id') if audio_fmt_auto else None
                        default_title = entry_info.get('title', f'video_{idx}')
                        safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
                        output_name = get_unique_filename(safe_title, folder, output_format)
                        downloaded_file = download_video(
                            entry_url, video_id_auto, audio_id_auto, folder, output_name, output_format,
                            platform, cookie_file_to_use, subtitle_options=subtitle_download_options,
                            comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
                        )
                        if downloaded_file:
                            print(Fore.GREEN + f"Видео {idx} успешно скачано: {downloaded_file}" + Style.RESET_ALL)
                        else:
                            print(Fore.RED + f"Ошибка при скачивании видео {idx}." + Style.RESET_ALL)
                    except Exception as e:
                        print(f"\n{Fore.RED}Ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
            else:
                # --- Ручной режим: параметры для каждого видео ---
                for idx in selected_indexes:
                    entry = pl["videos"][idx - 1]
                    entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                    if not entry_url:
                        print(Fore.RED + f"Не удалось получить ссылку для видео {idx}. Пропуск." + Style.RESET_ALL)
                        continue
                    print(Fore.YELLOW + f"\n=== Видео {idx} из плейлиста '{pl_title}' ===" + Style.RESET_ALL)
                    try:
                        try:
                            entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                        except DownloadError as e:
                            if is_video_unavailable_error(e):
                                print(Fore.YELLOW + f"Видео {idx} ещё недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                                log_debug(f"Видео {idx} недоступно: {e}")
                                continue
                            else:
                                print(f"\n{Fore.RED}Ошибка загрузки видео {idx}: {e}{Style.RESET_ALL}")
                                log_debug(f"Ошибка загрузки видео {idx}: {e}")
                                continue
                        except Exception as e:
                            print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
                            log_debug(f"Ошибка при скачивании видео {idx}: {e}\n{traceback.format_exc()}")
                            continue
                        video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(entry_info['formats'])
                        subtitle_download_options = ask_and_select_subtitles(entry_info)
                        chapters = entry_info.get("chapters")
                        has_chapters = isinstance(chapters, list) and len(chapters) > 0
                        output_format = ask_output_format(
                            desired_ext,
                            auto_mode=False,
                            subtitle_options=subtitle_download_options,
                            has_chapters=has_chapters
                        )
                        default_title = entry_info.get('title', f'video_{idx}')
                        safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
                        output_name = get_unique_filename(safe_title, folder, output_format)
                        downloaded_file = download_video(
                            entry_url, video_id, audio_id, folder, output_name, output_format,
                            platform, cookie_file_to_use, subtitle_options=subtitle_download_options,
                            comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
                        )
                        if downloaded_file:
                            print(Fore.GREEN + f"Видео {idx} успешно скачано: {downloaded_file}" + Style.RESET_ALL)
                        else:
                            print(Fore.RED + f"Ошибка при скачивании видео {idx}." + Style.RESET_ALL)
                    except Exception as e:
                        print(f"\n{Fore.RED}Ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
        if pl["sub_playlists"]:
            process_playlists(pl["sub_playlists"], folder, auto_mode, platform, args, cookie_file_to_use, f"{parent_path}/{pl_title}")

def print_playlists_tree(playlists, level=0):
    """
    Выводит дерево плейлистов с вложенностью.
    Поддержка: Windows, MacOS, Linux.
    """
    log_debug(f"print_playlists_tree: level={level}, playlists_count={len(playlists)}")
    for pl in playlists:
        indent = "  " * level
        print(f"{indent}- {pl['title'] or 'Без названия'} ({len(pl['videos'])} видео)")
        if pl["sub_playlists"]:
            print_playlists_tree(pl["sub_playlists"], level+1)

def collect_user_choices_for_playlists(playlists, output_path, auto_mode, platform, args, cookie_file_to_use, parent_path="", selected_video_ids=None):
    """
    Рекурсивно собирает пользовательские выборы по всем плейлистам.
    Возвращает список задач на скачивание: [{folder, entry, параметры...}]
    Поддержка: Windows, MacOS, Linux.
    """
    if selected_video_ids is None:
        selected_video_ids = {}

    tasks = []
    for pl in playlists:
        pl_title = pl["title"] or "playlist"
        print(Fore.MAGENTA + f"\nНачало обработки плейлиста: {pl_title}" + Style.RESET_ALL)        
        folder = Path(output_path) / re.sub(r'[<>:"/\\|?*!]', '', pl_title)
        add_index_prefix = True
        if pl["videos"]:
            answer = input(
                Fore.CYAN + f"\nДобавлять номер видео в начале имени файла для плейлиста '{pl_title}'? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL
            ).strip()
            if answer == "0":
                add_index_prefix = False
            log_debug(f"add_index_prefix для плейлиста '{pl_title}' = {add_index_prefix}")

            print(Fore.CYAN + f"\nПлейлист: {pl_title} ({len(pl['videos'])} видео)" + Style.RESET_ALL)
            saved_list_path = print_playlist_paginated(pl["videos"], page_size=PAGE_SIZE, timeout=PAGE_TIMEOUT, playlist_title=pl_title)
            if saved_list_path and Path(saved_list_path).is_file():
                try:
                    dest_path = folder / Path(saved_list_path).name
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.move(saved_list_path, dest_path)
                    print(Fore.GREEN + f"Список видео перемещён в папку плейлиста: {dest_path}" + Style.RESET_ALL)
                except Exception as e:
                    print(Fore.RED + f"Не удалось переместить файл списка: {e}" + Style.RESET_ALL)
            print(Fore.CYAN + "\nВведите номера видео для скачивания (через запятую, пробелы, диапазоны через тире).\nEnter или 0 — скачать все:" + Style.RESET_ALL)
            sel = input(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL)
            selected_indexes = parse_selection(sel, len(pl["videos"]))
            selected_indexes = sorted(selected_indexes)
            if not selected_indexes:
                print(Fore.YELLOW + "Не выбрано ни одного видео. Пропуск плейлиста." + Style.RESET_ALL)
            else:
                print(Fore.GREEN + f"Будут скачаны видео: {', '.join(str(i) for i in selected_indexes)}" + Style.RESET_ALL)
                log_debug(f"Выбраны номера видео для скачивания из '{pl_title}': {selected_indexes}")

                cmdline_auto_mode = auto_mode
                local_auto_mode = cmdline_auto_mode
                if not cmdline_auto_mode:
                    user_auto = input(Fore.CYAN + "\nВыбрать параметры вручную для каждого видео? (1 — вручную, 0 — автоматически, Enter = 0): " + Style.RESET_ALL).strip()
                    local_auto_mode = False if user_auto == '1' else True

                if local_auto_mode:
                    first_idx = selected_indexes[0]
                    entry = pl["videos"][first_idx - 1]
                    entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                    if not entry_url:
                        print(Fore.RED + f"Не удалось получить ссылку для первого видео. Пропуск." + Style.RESET_ALL)
                    else:
                        print(Fore.YELLOW + f"\n=== Видео {first_idx} из плейлиста '{pl_title}' (выбор параметров) ===" + Style.RESET_ALL)
                        try:
                            entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                        except DownloadError as e:
                            if is_video_unavailable_error(e):
                                print(Fore.YELLOW + f"Видео {first_idx} ещё недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                                log_debug(f"Видео {first_idx} недоступно: {e}")
                                continue
                            else:
                                print(f"\n{Fore.RED}Ошибка загрузки видео {first_idx}: {e}{Style.RESET_ALL}")
                                log_debug(f"Ошибка загрузки видео {first_idx}: {e}")
                                continue
                        except Exception as e:
                            print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {first_idx}: {e}{Style.RESET_ALL}")
                            log_debug(f"Ошибка при скачивании видео {first_idx}: {e}\n{traceback.format_exc()}")
                            continue
                        video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(entry_info['formats'], auto_mode=False, bestvideo=args.bestvideo, bestaudio=args.bestaudio)
                        subtitle_download_options = ask_and_select_subtitles(entry_info, auto_mode=False)
                        chapters = entry_info.get("chapters")
                        has_chapters = isinstance(chapters, list) and len(chapters) > 0
                        output_format = ask_output_format(
                            desired_ext,
                            auto_mode=False,
                            subtitle_options=subtitle_download_options,
                            has_chapters=has_chapters
                        )
                        # Можно добавить обработку глав и субтитров, если нужно

                        for idx in selected_indexes:
                            entry = pl["videos"][idx - 1]
                            entry_id = entry.get('id') or entry.get('url') or entry.get('webpage_url')
                            if entry_id in selected_video_ids:
                                prev_pl = selected_video_ids[entry_id]
                                print(Fore.YELLOW + f"\nВидео '{entry.get('title', entry_id)}' уже выбрано для скачивания в плейлисте '{prev_pl}'.")
                                ans = input(Fore.CYAN + "Скачать ещё раз? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip()
                                if ans != "1":
                                    print(Fore.YELLOW + "Пропуск этого видео." + Style.RESET_ALL)
                                    continue
                            selected_video_ids[entry_id] = pl_title
                            # --- Формируем имя с префиксом, если нужно ---
                            default_title = entry.get('title', f'video_{idx}')
                            safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
                            if add_index_prefix:
                                safe_title = f"{idx:02d} {safe_title}"
                            tasks.append({
                                "folder": folder,
                                "entry": entry,
                                "video_id": video_id,
                                "audio_id": audio_id,
                                "output_format": output_format,
                                "subtitle_options": subtitle_download_options,
                                "platform": platform,
                                "cookie_file_to_use": cookie_file_to_use,
                                "add_index_prefix": add_index_prefix,
                                "index_number": idx,
                                "safe_title": safe_title,
                            })
                else:
                    # Ручной режим: параметры для каждого видео
                    for idx in selected_indexes:
                        entry = pl["videos"][idx - 1]
                        entry_id = entry.get('id') or entry.get('url') or entry.get('webpage_url')
                        if entry_id in selected_video_ids:
                            prev_pl = selected_video_ids[entry_id]
                            print(Fore.YELLOW + f"\nВидео '{entry.get('title', entry_id)}' уже выбрано для скачивания в плейлисте '{prev_pl}'.")
                            ans = input(Fore.CYAN + "Скачать ещё раз? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip()
                            if ans != "1":
                                print(Fore.YELLOW + "Пропуск этого видео." + Style.RESET_ALL)
                                continue
                        selected_video_ids[entry_id] = pl_title
                        entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                        if not entry_url:
                            print(Fore.RED + f"Не удалось получить ссылку для видео {idx}. Пропуск." + Style.RESET_ALL)
                            continue
                        print(Fore.YELLOW + f"\n=== Видео {idx} из плейлиста '{pl_title}' ===" + Style.RESET_ALL)
                        entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                        video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(entry_info['formats'])
                        subtitle_download_options = ask_and_select_subtitles(entry_info)
                        chapters = entry_info.get("chapters")
                        has_chapters = isinstance(chapters, list) and len(chapters) > 0
                        output_format = ask_output_format(
                            desired_ext,
                            auto_mode=False,
                            subtitle_options=subtitle_download_options,
                            has_chapters=has_chapters
                        )
                        default_title = entry.get('title', f'video_{idx}')
                        safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
                        if add_index_prefix:
                            safe_title = f"{idx:02d} {safe_title}"
                        tasks.append({
                            "folder": folder,
                            "entry": entry,
                            "video_id": video_id,
                            "audio_id": audio_id,
                            "output_format": output_format,
                            "subtitle_options": subtitle_download_options,
                            "platform": platform,
                            "cookie_file_to_use": cookie_file_to_use,
                            "add_index_prefix": add_index_prefix,
                            "index_number": idx,
                            "safe_title": safe_title,
                        })
        # Рекурсивно для подплейлистов
        if pl["sub_playlists"]:
            tasks.extend(collect_user_choices_for_playlists(
                pl["sub_playlists"], folder, auto_mode, platform, args, cookie_file_to_use, f"{parent_path}/{pl_title}", selected_video_ids
            ))
    return tasks

def download_tasks(tasks):
    """
    Выполняет скачивание по списку задач, собранных collect_user_choices_for_playlists.
    Поддержка: Windows, MacOS, Linux.
    """
    for task in tasks:
        entry = task["entry"]
        entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
        if not entry_url:
            print(Fore.RED + "Не удалось получить ссылку для видео. Пропуск." + Style.RESET_ALL)
            continue

        entry_info = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                entry_info = safe_get_video_info(entry_url, task["platform"], task["cookie_file_to_use"])
                break
            except DownloadError as e:
                err_text = str(e).lower()
                if is_video_unavailable_error(e):
                    print(Fore.YELLOW + f"Видео недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                    log_debug(f"Видео недоступно: {e}")
                    break
                if ("cannot parse data" in err_text or
                    "extractorerror" in err_text or
                    "unsupported site" in err_text or
                    "unsupported url" in err_text):
                    fallback_download(entry_url)
                    break
                if "network" in err_text or "timeout" in err_text or "connection" in err_text or "http error" in err_text:
                    print(Fore.RED + f"Ошибка сети при получении информации о видео (попытка {attempt}/{MAX_RETRIES}). Проверьте интернет и попробуйте снова." + Style.RESET_ALL)
                    if attempt < MAX_RETRIES:
                        time.sleep(5)
                        continue
                    else:
                        break
                print(Fore.RED + f"Ошибка загрузки видео: {e}" + Style.RESET_ALL)
                log_debug(f"Ошибка загрузки видео: {e}")
                break
            except Exception as e:
                print(Fore.RED + f"Непредвидённая ошибка при скачивании видео: {e}" + Style.RESET_ALL)
                log_debug(f"Ошибка при скачивании видео: {e}\n{traceback.format_exc()}")
                break
        if not entry_info:
            continue  # если не удалось получить entry_info, пропускаем видео

        formats = entry_info.get('formats', [])

        # --- Fallback-поиск формата, если выбранный не найден ---
        video_id = task["video_id"]
        audio_id = task["audio_id"]
        video_ext = None
        audio_ext = None

        # Ищем видеоформат по format_id
        video_fmt = find_by_format_id(formats, video_id, is_video=True)
        if not video_fmt:
            # Если не найден — ищем лучший совместимый
            video_fmt = find_best_video(formats, task["output_format"])
            if video_fmt:
                print(Fore.YELLOW + f"Для видео '{entry_info.get('title', entry_url)}' не найден выбранный формат ({video_id}), выбран ближайший: {video_fmt.get('format_id')}" + Style.RESET_ALL)
                log_debug(f"Fallback: не найден видеоформат {video_id}, выбран {video_fmt.get('format_id')}")
            else:
                print(Fore.RED + f"Не найден подходящий видеоформат для '{entry_info.get('title', entry_url)}'. Пропуск." + Style.RESET_ALL)
                log_debug(f"Не найден подходящий видеоформат для {entry_url}")
                continue
        video_id_final = video_fmt.get('format_id')
        video_ext = video_fmt.get('ext', '')

        # Аналогично для аудио
        audio_fmt = None
        audio_id_final = None
        if audio_id:
            audio_fmt = find_by_format_id(formats, audio_id, is_video=False)
            if not audio_fmt:
                audio_fmt = find_best_audio(formats, task["output_format"])
                if audio_fmt:
                    print(Fore.YELLOW + f"Для видео '{entry_info.get('title', entry_url)}' не найден выбранный аудиоформат ({audio_id}), выбран ближайший: {audio_fmt.get('format_id')}" + Style.RESET_ALL)
                    log_debug(f"Fallback: не найден аудиоформат {audio_id}, выбран {audio_fmt.get('format_id')}")
                else:
                    print(Fore.YELLOW + f"Не найден подходящий аудиоформат для '{entry_info.get('title', entry_url)}'. Будет использован звук из видео." + Style.RESET_ALL)
            if audio_fmt:
                audio_id_final = audio_fmt.get('format_id')
                audio_ext = audio_fmt.get('ext', '')

        # --- Используем safe_title из task, если есть ---
        if "safe_title" in task:
            output_name = get_unique_filename(task["safe_title"], task["folder"], task["output_format"])
        else:
            default_title = entry_info.get('title', 'video')
            safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
            output_name = get_unique_filename(safe_title, task["folder"], task["output_format"])

        try:
            downloaded_file = download_video(
                entry_url, video_id_final, audio_id_final, task["folder"], output_name, task["output_format"],
                task["platform"], task["cookie_file_to_use"], subtitle_options=task["subtitle_options"],
                comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
            )
        except DownloadError as e:
            # Fatal-ошибка авторизации — гейт сеанса/IP: продолжаем вверх
            # (выше есть общий обработчик с подсказкой про куки).
            if isinstance(e, CookieAuthFatalError):
                raise
            log_debug(f"download_video упал (плейлист): {e}")
            print(Fore.RED + f"Ошибка загрузки видео: {str(e)[:300]}" + Style.RESET_ALL)
            downloaded_file = None
        if downloaded_file:
            print(Fore.GREEN + f"Видео успешно скачано: {downloaded_file}" + Style.RESET_ALL)
            # --- Переименование автоматических субтитров с .auto ---
            subtitle_download_options = task.get("subtitle_options")
            output_name = output_name  # уже определён выше
            output_path = task["folder"]
            if subtitle_download_options:
                auto_suffix = subtitle_download_options.get('add_auto_suffix', True)
                auto_langs = subtitle_download_options.get('automatic_subtitles_langs', [])
                sub_format = subtitle_download_options.get('subtitlesformat', 'srt')
                if auto_suffix and output_name and output_path:
                    for lang in auto_langs:
                        orig_file = Path(output_path) / f"{output_name}.{lang}.{sub_format}"
                        new_file = Path(output_path) / f"{output_name}.{lang}.auto.{sub_format}"
                        if orig_file.exists():
                            try:
                                orig_file.rename(new_file)
                                print(Fore.YELLOW + f"Файл автоматических субтитров переименован: {new_file.name}" + Style.RESET_ALL)
                                log_debug(f"Переименован файл автоматических субтитров: {orig_file} -> {new_file}")
                            except Exception as e:
                                print(Fore.RED + f"Ошибка при переименовании субтитров: {e}" + Style.RESET_ALL)
                                log_debug(f"Ошибка при переименовании субтитров: {e}")
        else:
            print(Fore.RED + f"Ошибка при скачивании видео." + Style.RESET_ALL)

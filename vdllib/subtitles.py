# -*- coding: utf-8 -*-
# Субтитры: выбор, разбор и нормализация SRT (функционал nys.py)
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 64-3136)

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List

from .config import INTER_CAPTION_GAP_MS, MIN_DISPLAY_MS
from .deps import Fore, Style
from .logger import log_debug
from .ui import ask

# Класс для хранения информации о субтитре (индекс, время начала/конца, текст)
@dataclass
class Caption:
    idx: int
    start: int
    end: int
    text: str

# Регулярное выражение для разбора блоков субтитров SRT
SRT_BLOCK_RE = re.compile(
    r"(\d+)\s*\n(\d{2}:\d{2}:\d{2},\d{3})\s-->\s(\d{2}:\d{2}:\d{2},\d{3})\s*\n(.*?)(?=\n{2,}|\Z)",
    re.DOTALL
)

# Безопасное расширение субтитров: ext попадает в имя файла
# <имя>.<язык>.<ext> и yt-dlp отклоняет «необычные» расширения
# (_UnsafeExtensionError: unsafe file extension, репорт 2026-12-21 23:03 —
# vk.py yt-dlp кладёт в ext название дорожки «Ru AUTO»).
SAFE_SUB_EXT_RE = re.compile(r'^[a-z0-9]{1,5}$')

def ask_and_select_subtitles(info, auto_mode=False):
    """ 
    Обрабатывает наличие вложенных и автоматических субтитров, формирует выбор пользователя
    Запрашивает у пользователя выбор субтитров и их формата.
    Возвращает словарь с параметрами загрузки субтитров.
    """
    write_automatic = False
    subtitles_info = info.get('subtitles') or {}
    auto_info = info.get('automatic_captions') or {}

    embedded_langs = list(subtitles_info.keys())
    auto_langs = list(auto_info.keys())

    use_embedded = bool(embedded_langs)
    use_auto = bool(auto_langs)

    selected_langs = []
    download_automatics = set()
    # Значения для автоматических субтитров инициализируем ДО ветвления:
    # автоматические языки можно добавить и к выбору вложенных субтитров,
    # и без этого return ниже падал с NameError (репорт 2026-12-29)
    normalize_auto_subs = False
    keep_original_auto_subs = False
    add_auto_suffix = True   # по умолчанию True

    if not use_embedded and not use_auto:
        print(Fore.YELLOW + "Субтитры к видео не обнаружены." + Style.RESET_ALL)
        log_debug("Субтитры не найдены.")
        return None

    if use_embedded:
        print(Fore.MAGENTA + "\nК видео найдены вложенные субтитры:" + Style.RESET_ALL)
        numbered = []
        for idx, lang in enumerate(sorted(embedded_langs), start=1):
            formats = sorted({e['ext'] for e in subtitles_info[lang]
                              if isinstance(e, dict) and e.get('ext')
                              and SAFE_SUB_EXT_RE.fullmatch(str(e['ext']))})
            print(f"{idx}. {lang} — Доступные форматы: {', '.join(formats)}")
            numbered.append(lang)

        if use_auto:
            intersect = [lang for lang in numbered if lang in auto_info]
            if intersect:
                print(Fore.CYAN + f"\nТакже доступны автоматические субтитры для: {', '.join(intersect)}" + Style.RESET_ALL)

        if auto_mode:
            selected_langs = numbered
            # В авто-режиме не спрашиваем про автоматические субтитры, просто не скачиваем их отдельно
            write_automatic = False
        else:
            sel = ask(Fore.CYAN + "\nВведите номера или коды языков (например, '1,3' или 'en,ru'), '-' — не скачивать субтитры (по умолчанию: 0 — все): " + Style.RESET_ALL).strip()
            if sel == '-':
                print(Fore.YELLOW + "Загрузка субтитров отменена пользователем." + Style.RESET_ALL)
                return None

            if not sel or sel == '0':
                selected_langs = numbered
            else:
                parts = [s.strip() for s in re.split(r'[,\s]+', sel) if s.strip()]
                for p in parts:
                    if p.isdigit():
                        i = int(p) - 1
                        if 0 <= i < len(numbered):
                            selected_langs.append(numbered[i])
                    elif p in numbered:
                        selected_langs.append(p)

            selected_langs = sorted(set(selected_langs))
            if not selected_langs:
                print(Fore.YELLOW + "Неверный выбор. Субтитры загружены не будут." + Style.RESET_ALL)
                log_debug("Пустой или неверный выбор языков субтитров.")
                return None

            for lang in selected_langs:
                if lang in auto_info:
                    if ask(Fore.CYAN + f"Скачать автоматические субтитры для языка '{lang}'? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip() == '1':
                        download_automatics.add(lang)

            write_automatic = bool(download_automatics)

    elif use_auto:
        print(Fore.MAGENTA + "К видео доступны только автоматические субтитры для языков:" + Style.RESET_ALL)
        print(', '.join(sorted(auto_langs)))
        if auto_mode:
            # В авто-режиме выбираем en и ru, если есть, иначе все доступные
            default_langs = ['en', 'ru']
            selected_langs = [lang for lang in default_langs if lang in auto_langs]
            if not selected_langs:
                selected_langs = auto_langs
            print(Fore.GREEN + f"Автоматически выбраны автоматические субтитры: {', '.join(selected_langs)}" + Style.RESET_ALL)
        else:
            sel = ask(Fore.CYAN + "Введите языки для загрузки автоматических субтитров (например, 'en,ru'), '-' — не загружать (по умолчанию: en, ru): " + Style.RESET_ALL).strip()
            if sel == '-':
                print(Fore.YELLOW + "Загрузка субтитров отменена пользователем." + Style.RESET_ALL)
                return None
            elif not sel:
                default_langs = ['en', 'ru']
                selected_langs = [lang for lang in default_langs if lang in auto_langs]
                print(Fore.GREEN + f"По умолчанию выбраны автоматические субтитры: {', '.join(selected_langs)}" + Style.RESET_ALL)
            elif sel == '0':
                selected_langs = auto_langs
            else:
                parts = [s.strip() for s in re.split(r'[,\s]+', sel) if s.strip()]
                for lang in parts:
                    if lang in auto_langs:
                        selected_langs.append(lang)
        selected_langs = sorted(set(selected_langs))
        if not selected_langs:
            print(Fore.YELLOW + "Выбранные языки не найдены среди автоматических субтитров." + Style.RESET_ALL)
            return None
        download_automatics.update(selected_langs)
        write_automatic = True if selected_langs else False

    # Вопросы про автоматические субтитры - общие для обеих веток выбора:
    # автоматические языки добавляются и к вложенным, и сами по себе
    if write_automatic and not auto_mode:
        norm_ans = ask(Fore.CYAN + "Нормализовать автоматические субтитры (убрать перекрытия таймингов)? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
        normalize_auto_subs = (norm_ans != "0")
        if normalize_auto_subs:
            keep_ans = ask(Fore.CYAN + "Сохранять оригинальные автоматические субтитры? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip()
            keep_original_auto_subs = (keep_ans == "1")
        # --- Дописывать ли .auto к автоматическим субтитрам ---
        auto_suffix_ans = ask(Fore.CYAN + "Дописать суффикс .auto к автоматическим субтитрам? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
        add_auto_suffix = (auto_suffix_ans != "0")

    print(Fore.GREEN + f"Выбранные языки субтитров: {', '.join(selected_langs)}" + Style.RESET_ALL)
    log_debug(f"Выбранные субтитры: {selected_langs}, автоматические: {sorted(download_automatics)}")

    # Собираем все доступные форматы для выбранных языков. Оставляем только
    # безопасные расширения: ext попадает в имя файла <имя>.<язык>.<ext>, и
    # yt-dlp отказывается писать «необычные» (_UnsafeExtensionError). Известный
    # случай — vk.py yt-dlp кладёт в ext название дорожки («Ru AUTO», журнал
    # 2026-12-21 23:03); get_video_info уже чистит info, здесь страховка на
    # случай info из других источников.
    _safe_ext_re = SAFE_SUB_EXT_RE
    available_formats = set()
    for lang in selected_langs:
        entries = list(subtitles_info.get(lang) or []) + list(auto_info.get(lang) or [])
        for src in entries:
            ext = str(src.get('ext') or '').strip().lower() if isinstance(src, dict) else ''
            if ext and _safe_ext_re.fullmatch(ext):
                available_formats.add(ext)
    if not available_formats:
        available_formats = {'srt', 'vtt'}  # fallback

    default_format = 'srt' if 'srt' in available_formats else sorted(available_formats)[0]
    if auto_mode:
        sub_format = default_format
        print(Fore.GREEN + f"Автоматически выбран формат субтитров: {sub_format}" + Style.RESET_ALL)
    else:
        print(Fore.CYAN + f"\nВ каком формате сохранить субтитры? ({'/'.join(sorted(available_formats))}, Enter = {default_format}): " + Style.RESET_ALL)
        sub_format = ask().strip().lower()
        if not sub_format or sub_format not in available_formats:
            sub_format = default_format

        print(Fore.GREEN + f"Выбранный формат субтитров: {sub_format}" + Style.RESET_ALL)
    log_debug(f"Выбранный формат субтитров: {sub_format}")

    return {
        'writesubtitles': use_embedded,
        'writeautomaticsub': write_automatic,
        'subtitleslangs': selected_langs,
        'subtitlesformat': sub_format,
        'normalize_auto_subs': normalize_auto_subs if write_automatic else False,
        'keep_original_auto_subs': keep_original_auto_subs if write_automatic else False,
        'automatic_subtitles_langs': sorted(download_automatics) if write_automatic else [],
        'add_auto_suffix': add_auto_suffix if write_automatic else True  # по умолчанию True
    }

def rename_auto_subtitle_files(output_path, output_name, subtitle_options):
    """
    Переименование файлов автоматических субтитров после успешной закачки:
    <имя>.<lang>.<fmt> -> <имя>.<lang>.auto.<fmt>.

    Цель при наличии ЗАМЕНЯЕТСЯ: Path.rename на Windows не перезаписывает
    существующий файл (урок 1.11.3), а при докачке/повторной закачке
    плейлиста .auto-файл мог остаться с прошлого запуска. До 1.11.7 этот
    блок существовал в трёх копиях (main/resume/playlists), и в плейлистовой
    замены цели не было — переименование падало с FileExistsError. Возвращает
    число переименованных файлов.
    """
    so = subtitle_options or {}
    auto_suffix = so.get('add_auto_suffix', True)
    auto_langs = so.get('automatic_subtitles_langs', [])
    sub_format = so.get('subtitlesformat', 'srt')
    renamed = 0
    if not (auto_suffix and output_name and output_path):
        return 0
    for lang in auto_langs:
        orig_file = Path(output_path) / f"{output_name}.{lang}.{sub_format}"
        new_file = Path(output_path) / f"{output_name}.{lang}.auto.{sub_format}"
        if not orig_file.exists():
            continue
        try:
            if new_file.exists():
                new_file.unlink()
                log_debug(f"Удалён прежний {new_file.name} перед переименованием")
            orig_file.rename(new_file)
            renamed += 1
            print(Fore.YELLOW + f"Файл автоматических субтитров переименован: {new_file.name}" + Style.RESET_ALL)
            log_debug(f"Переименован файл автоматических субтитров: {orig_file} -> {new_file}")
        except Exception as e:
            print(Fore.RED + f"Ошибка при переименовании субтитров: {e}" + Style.RESET_ALL)
            log_debug(f"Ошибка при переименовании субтитров: {e}")
    return renamed


def parse_time_to_ms(t: str) -> int:
    """
    Преобразует строку времени SRT в миллисекунды.
    """
    h, m, s_ms = t.split(":")
    s, ms = s_ms.split(",")
    return (int(h)*3600 + int(m)*60 + int(s)) * 1000 + int(ms)

def ms_to_srt_time(ms: int) -> str:
    """
    Преобразует миллисекунды в строку времени SRT.
    """
    if ms < 0:
        ms = 0
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms = ms % 1000
    return f"{h:02}:{m:02}:{s:02},{ms:03}"

def parse_srt(path: str) -> List[Caption]:
    """
    Парсит SRT-файл, возвращает список Caption.
    """
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    caps: List[Caption] = []
    for m in SRT_BLOCK_RE.finditer(content):
        idx = int(m.group(1))
        start = parse_time_to_ms(m.group(2))
        end = parse_time_to_ms(m.group(3))
        text = re.sub(r"[ \t]+\n", "\n", m.group(4).strip())
        text = re.sub(r"[ \t]{2,}", " ", text)
        if end <= start or not text.strip():
            continue
        caps.append(Caption(idx, start, end, text))
    caps.sort(key=lambda c: (c.start, c.end, c.idx))
    return caps

def normalize_by_pairs_strict(caps: List[Caption]) -> List[Caption]:
    """
    Нормализует субтитры: убирает перекрытия, объединяет блоки.
    """
    out: List[Caption] = []
    i = 0
    n = len(caps)
    while i < n:
        top = caps[i]
        if i + 1 < n:
            bottom = caps[i+1]
            if not (top.end <= bottom.start or bottom.end <= top.start):
                block_start = top.start
                if i + 2 < n:
                    next_first_start = caps[i+2].start
                    if bottom.end <= next_first_start:
                        block_end = bottom.end
                    else:
                        block_end = next_first_start - INTER_CAPTION_GAP_MS
                else:
                    block_end = bottom.end
                if block_end < block_start + MIN_DISPLAY_MS:
                    block_end = block_start + MIN_DISPLAY_MS
                out.append(Caption(len(out)+1, block_start, block_end, top.text + "\n" + bottom.text))
                i += 2
                continue
        block_start = top.start
        if i + 1 < n:
            next_start = caps[i+1].start
            if top.end <= next_start:
                block_end = top.end
            else:
                block_end = next_start - INTER_CAPTION_GAP_MS
        else:
            block_end = top.end
        if block_end < block_start + MIN_DISPLAY_MS:
            block_end = block_start + MIN_DISPLAY_MS
        out.append(Caption(len(out)+1, block_start, block_end, top.text))
        i += 1
    for k in range(1, len(out)):
        prev = out[k-1]
        cur = out[k]
        if cur.start < prev.end:
            prev.end = cur.start
            if prev.end < prev.start + MIN_DISPLAY_MS:
                prev.end = prev.start + MIN_DISPLAY_MS
                if prev.end > cur.start:
                    cur.start = prev.end
                    if cur.end < cur.start + MIN_DISPLAY_MS:
                        cur.end = cur.start + MIN_DISPLAY_MS
    for idx, c in enumerate(out, start=1):
        if c.end < c.start:
            c.end = c.start + MIN_DISPLAY_MS
        c.idx = idx
    return out

def write_srt(path: str, caps: List[Caption]):
    """
    Записывает список Caption в SRT-файл.
    """
    with open(path, "w", encoding="utf-8") as f:
        for i, c in enumerate(caps, start=1):
            f.write(f"{i}\n{ms_to_srt_time(c.start)} --> {ms_to_srt_time(c.end)}\n{c.text}\n\n")

def normalize_srt_file(inp: str, overwrite: bool = True, backup: bool = False):
    """
    Нормализует SRT-файл, создаёт резервную копию при необходимости.
    """
    if not Path(inp).exists():
        print(f"Input file not found: {inp}")
        return
    caps = parse_srt(inp)
    norm = normalize_by_pairs_strict(caps)
    if overwrite:
        if backup:
            bakfile = Path(inp).with_suffix('.bak')
            if not bakfile.exists():
                Path(inp).replace(bakfile)
                print(f"Backup created: {bakfile}")
        target = inp
    else:
        target = str(Path(inp).with_suffix('')) + "_normalized.srt"
    write_srt(target, norm)
    print(f"Processed {inp} -> {target} ({len(norm)} blocks)")

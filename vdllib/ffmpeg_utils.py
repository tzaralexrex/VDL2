# -*- coding: utf-8 -*-
# Поиск ffmpeg/ffprobe
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 470-489)

import sys
from pathlib import Path
from shutil import which

from . import state
from .logger import log_debug

# Результат поиска кэшируется на сеанс: detect_ffmpeg_path вызывается из
# нескольких модулей (yt-dlp, мукс, конкатенация, теги), а каждый поиск
# пишет 2-3 строки в журнал отладки.
_FFMPEG_PATH = None
_FFMPEG_SEARCHED = False

def detect_ffmpeg_path():
    """
    Ищет ffmpeg (ffmpeg.exe для Windows, ffmpeg для MacOS/Linux) в локальной папке и в системном PATH.
    Возвращает путь к ffmpeg или None. Результат кэшируется на сеанс.
    Поддержка: Windows, MacOS, Linux.
    """
    global _FFMPEG_PATH, _FFMPEG_SEARCHED
    if _FFMPEG_SEARCHED:
        return _FFMPEG_PATH
    _FFMPEG_SEARCHED = True
    script_dir = Path(sys.argv[0]).resolve().parent
    ffmpeg_filename = "ffmpeg.exe" if state.system == "windows" else "ffmpeg"
    local_path = script_dir / ffmpeg_filename
    log_debug(f"Поиск ffmpeg: Проверяем локальный путь: {local_path}")
    if Path(local_path).is_file():
        log_debug(f"FFmpeg найден по локальному пути: {local_path}")
        _FFMPEG_PATH = local_path
        return _FFMPEG_PATH
    system_path = which("ffmpeg")
    log_debug(f"Поиск ffmpeg: Проверяем системный PATH: {system_path}")
    if system_path and Path(system_path).is_file():
        log_debug(f"FFmpeg найден в системном PATH: {system_path}")
        _FFMPEG_PATH = system_path
        return _FFMPEG_PATH
    log_debug("FFmpeg не найден ни по локальному пути, ни в системном PATH.")
    _FFMPEG_PATH = None
    return _FFMPEG_PATH

def ffmpeg_exec():
    """
    Полный путь к ffmpeg для прямых subprocess-вызовов (мукс, конкатенация, теги).
    Раньше эти вызовы использовали голое 'ffmpeg' из PATH, и при ffmpeg,
    лежащем рядом со скриптом (основной сценарий подсказки при установке),
    сборка MKV падала с FileNotFoundError. Если ffmpeg не найден вовсе,
    возвращается 'ffmpeg' - subprocess возьмёт его из PATH и выдаст
    понятную ошибку FileNotFoundError.
    Поддержка: Windows, MacOS, Linux.
    """
    p = detect_ffmpeg_path()
    return str(p) if p else "ffmpeg"

def ffprobe_exec():
    """
    Полный путь к ffprobe: ищем рядом с найденным ffmpeg, иначе 'ffprobe' из PATH.
    Поддержка: Windows, MacOS, Linux.
    """
    p = detect_ffmpeg_path()
    if p:
        probe = Path(p).with_name("ffprobe.exe" if state.system == "windows" else "ffprobe")
        if probe.is_file():
            return str(probe)
    return "ffprobe"

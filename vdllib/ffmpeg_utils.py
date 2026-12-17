# -*- coding: utf-8 -*-
# Поиск ffmpeg/ffprobe
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 470-489)

import sys
from pathlib import Path
from shutil import which

from . import state
from .logger import log_debug

def detect_ffmpeg_path():
    """
    Ищет ffmpeg (ffmpeg.exe для Windows, ffmpeg для MacOS/Linux) в локальной папке и в системном PATH.
    Возвращает путь к ffmpeg или None.
    Поддержка: Windows, MacOS, Linux.
    """
    script_dir = Path(sys.argv[0]).resolve().parent
    ffmpeg_filename = "ffmpeg.exe" if state.system == "windows" else "ffmpeg"
    local_path = script_dir / ffmpeg_filename
    log_debug(f"Поиск ffmpeg: Проверяем локальный путь: {local_path}")
    if Path(local_path).is_file():
        log_debug(f"FFmpeg найден по локальному пути: {local_path}")
        return local_path
    system_path = which("ffmpeg")
    log_debug(f"Поиск ffmpeg: Проверяем системный PATH: {system_path}")
    if system_path and Path(system_path).is_file():
        log_debug(f"FFmpeg найден в системном PATH: {system_path}")
        return system_path
    log_debug("FFmpeg не найден ни по локальному пути, ни в системном PATH.")
    return None

# -*- coding: utf-8 -*-
# Поиск ffmpeg/ffprobe
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 470-489);
# приоритет путей - 1.9.1 (репорт пользователя 2026-12-28: which брал
# первый попавшийся каталог PATH - там оказался ffmpeg из состава ImageMagick,
# а версии, встроенные в посторонние пакеты, бывают устаревшими/обрезанными)

import os
import sys
from pathlib import Path
from shutil import which

from . import state
from .logger import log_debug

# Результат поиска кэшируется на сеанс: detect_ffmpeg_path вызывается из
# нескольких модулей (yt-dlp, мукс, конкатенация, теги), а каждый поиск
# пишет несколько строк в журнал отладки.
_FFMPEG_PATH = None
_FFMPEG_SEARCHED = False


def _standard_package_dirs():
    """
    Стандартные места установки пакетного ffmpeg (второй приоритет):
    winget/chocolatey/scoop на Windows, homebrew/macports на macOS,
    системные префиксы на Linux. Каталоги могут не существовать -
    наличие файлов проверяет вызывающий код.
    """
    dirs = []
    if state.system == "windows":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            winget = Path(local_app) / "Microsoft" / "WinGet"
            # winget install Gyan.FFmpeg: общая ссылка + папки пакетов
            dirs.append(winget / "Links")
            packages = winget / "Packages"
            if packages.is_dir():
                try:
                    for pkg in sorted(packages.glob("Gyan.FFmpeg*")):
                        dirs.extend(sorted(pkg.glob("*/bin")))
                except OSError:
                    pass
        # chocolatey
        dirs.append(Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "chocolatey" / "bin")
        # scoop
        dirs.append(Path.home() / "scoop" / "shims")
        dirs.append(Path.home() / "scoop" / "apps" / "ffmpeg" / "current")
        # классические ручные места установки
        dirs.append(Path(r"C:\ffmpeg\bin"))
        dirs.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin")
    elif state.system == "darwin":
        dirs = [Path("/opt/homebrew/bin"),   # homebrew на Apple Silicon
                Path("/usr/local/bin"),      # homebrew на Intel / вручную
                Path("/opt/local/bin")]      # macports
    else:  # linux и прочие unix
        dirs = [Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"),
                Path("/snap/bin"), Path("/opt/ffmpeg/bin")]
    return dirs


def _system_dirs():
    """
    Системные папки (третий приоритет): сюда ffmpeg кладут вручную
    «чтобы работал» - проверяются раньше прочих каталогов PATH.
    """
    if state.system == "windows":
        root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        return [root, root / "System32", root / "SysWOW64"]
    return [Path("/bin"), Path("/sbin"), Path("/usr/sbin")]


def detect_ffmpeg_path():
    """
    Ищет ffmpeg (ffmpeg.exe для Windows, ffmpeg для macOS/Linux) по
    приоритету (1.9.1): 1) локальная папка скрипта; 2) стандартные места
    установки пакетного ffmpeg (winget/chocolatey/scoop, homebrew,
    /usr/local/bin и т.п.); 3) системные папки (Windows, System32, /bin);
    4) остальной PATH в его порядке. ffmpeg, встроенный в посторонние
    пакеты (например, ImageMagick в PATH), берётся только если ничего
    другого нет. Возвращает путь к ffmpeg или None. Результат
    кэшируется на сеанс.
    """
    global _FFMPEG_PATH, _FFMPEG_SEARCHED
    if _FFMPEG_SEARCHED:
        return _FFMPEG_PATH
    _FFMPEG_SEARCHED = True
    name = "ffmpeg.exe" if state.system == "windows" else "ffmpeg"

    def try_dir(folder, stage):
        cand = Path(folder) / name
        try:
            if cand.is_file():
                log_debug(f"FFmpeg найден ({stage}): {cand}")
                return cand
        except OSError:
            pass
        return None

    # 1) Локальная папка (ffmpeg рядом со скриптом - основной сценарий
    # подсказки при установке в legacy)
    script_dir = Path(sys.argv[0]).resolve().parent
    log_debug(f"Поиск ffmpeg: 1) локальная папка скрипта: {script_dir}")
    found = try_dir(script_dir, "локальный путь")

    # 2) Стандартные места установки пакета ffmpeg
    if found is None:
        standard = _standard_package_dirs()
        log_debug("Поиск ffmpeg: 2) стандартные места установки пакета: "
                  + "; ".join(str(d) for d in standard))
        for folder in standard:
            found = try_dir(folder, "стандартное место установки")
            if found is not None:
                break

    # 3) Системные папки
    if found is None:
        system_dirs = _system_dirs()
        log_debug("Поиск ffmpeg: 3) системные папки: "
                  + "; ".join(str(d) for d in system_dirs))
        for folder in system_dirs:
            found = try_dir(folder, "системная папка")
            if found is not None:
                break

    # 4) Остальной PATH (первое совпадение в порядке PATH)
    if found is None:
        system_path = which("ffmpeg")
        log_debug(f"Поиск ffmpeg: 4) остальной PATH (первое совпадение): {system_path}")
        if system_path and Path(system_path).is_file():
            log_debug(f"FFmpeg найден в системном PATH: {system_path}")
            found = Path(system_path)

    if found is None:
        log_debug("FFmpeg не найден (локальная папка, стандартные места "
                  "установки, системные папки, PATH).")
    _FFMPEG_PATH = found
    return _FFMPEG_PATH


def ffmpeg_exec():
    """
    Полный путь к ffmpeg для прямых subprocess-вызовов (мукс, конкатенация, теги).
    Раньше эти вызовы использовали голое 'ffmpeg' из PATH, и при ffmpeg,
    лежащем рядом со скриптом (основной сценарий подсказки при установке),
    сборка MKV падала с FileNotFoundError. Если ffmpeg не найден вовсе,
    возвращается 'ffmpeg' - subprocess возьмёт его из PATH и выдаст
    понятную ошибку FileNotFoundError.
    """
    p = detect_ffmpeg_path()
    return str(p) if p else "ffmpeg"


def ffprobe_exec():
    """
    Полный путь к ffprobe: ищем рядом с найденным ffmpeg, иначе 'ffprobe' из PATH.
    """
    p = detect_ffmpeg_path()
    if p:
        probe = Path(p).with_name("ffprobe.exe" if state.system == "windows" else "ffprobe")
        if probe.is_file():
            return str(probe)
    return "ffprobe"

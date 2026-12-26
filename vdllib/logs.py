# -*- coding: utf-8 -*-
"""Работа с журналом отладки: ключ --log/--logs (1.5.0) и стартовая
проверка размера журнала.

Подкоманды (vdl --log ПОДКОМАНДА [ПАРАМЕТР]):
  (без параметров)  - путь, размер и лимит текущего журнала;
  size / size set   - размер и лимит / установить новый лимит (МБ);
  name / name set   - имя файла журнала / установить новое имя;
  path / path set   - папка журнала / выбрать новую (системный диалог
                      выбора папки, в --terminal - ввод пути; это папка
                      ЖУРНАЛА - она не связана с папкой сохранения видео);
  delete            - удалить текущий журнал;
  rename            - переименовать текущий журнал (старый сохраняется
                      с датой в имени);
  clear            - удалить ВСЕ журналы (*.log) в папке журнала,
                      с перечислением и подтверждением;
  view [N]          - показать последние N строк журнала (по умолчанию 30);
  open              - открыть папку журнала в проводнике/менеджере;
  help              - список подкоманд.

Стартовая проверка check_log_size_on_start(): если при запуске журнал
больше LOG_MAX_SIZE МБ - предупреждение и выбор (d - удалить,
r - переименовать, Enter - оставить); в --auto - только предупреждение.
Поддержка: Windows, MacOS, Linux.
"""

import platform
import re
import subprocess
from datetime import datetime
from pathlib import Path

from . import config as cfg
from . import logger
from .deps import Fore, Style
from .modes import SETTINGS_FILE
from .settings import update_setting

MB = 1024 * 1024

# Первые токены подкоманд (для разбора ключей без тире в main.parse_args)
LOG_SUBCOMMANDS = frozenset((
    'size', 'name', 'path', 'delete', 'clear', 'rename', 'view', 'open', 'help',
))


def format_size(num_bytes):
    """Человекочитаемый размер: Б / КБ / МБ."""
    if num_bytes < 1024:
        return f"{num_bytes} Б"
    if num_bytes < MB:
        return f"{num_bytes / 1024:.1f} КБ"
    return f"{num_bytes / MB:.2f} МБ"


def _limit_mb():
    """Текущий лимит размера журнала (МБ), 0 - проверка выключена."""
    try:
        return max(0, int(cfg.LOG_MAX_SIZE))
    except (TypeError, ValueError):
        return 0


def print_log_info():
    """Путь, размер и лимит текущего журнала (vdl --log)."""
    path = logger.log_file_path()
    try:
        exists = path.exists()
        size = path.stat().st_size if exists else 0
    except OSError:
        exists, size = False, 0
    print(Fore.CYAN + f"Журнал отладки: {path.resolve()}" + Style.RESET_ALL)
    if exists:
        print(f"Размер: {format_size(size)}")
    else:
        print("Размер: файл не существует (создастся при первой записи с DEBUG=1)")
    lim = _limit_mb()
    if lim > 0:
        print(f"Лимит при старте: {lim} МБ")
    else:
        print("Лимит при старте: проверка размера выключена (0)")


def _delete_log(path):
    """Удаляет файл журнала (vdl --log delete и стартовая проверка)."""
    try:
        size = path.stat().st_size
        path.unlink()
    except OSError as e:
        print(Fore.RED + f"[!] Не удалось удалить {path}: {e}" + Style.RESET_ALL)
        return
    logger.debug_file_initialized = False  # следующая запись создаст файл заново
    print(Fore.GREEN + f"Журнал удалён ({format_size(size)})." + Style.RESET_ALL)


def _rename_log(path):
    """Переименовывает журнал: старый сохраняется с датой в имени."""
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    new_path = path.with_name(f"{path.stem}-{stamp}{path.suffix or '.log'}")
    try:
        path.rename(new_path)
    except OSError as e:
        print(Fore.RED + f"[!] Не удалось переименовать {path}: {e}" + Style.RESET_ALL)
        return
    logger.debug_file_initialized = False
    print(Fore.GREEN + f"Старый журнал сохранён: {new_path.name}" + Style.RESET_ALL)
    print("Новый журнал создастся при следующей записи.")


def _select_log_folder(terminal):
    """
    Выбор папки ЖУРНАЛА: вне --terminal - системный диалог (tkinter,
    как у выбора папки видео, но с начальной папкой журнала и БЕЗ записи
    в InitialDir/last_dir.txt - папки видео и журнала не связаны);
    в --terminal или без графической среды - ввод пути в терминале.
    None - отмена. Поддержка: Windows, MacOS, Linux.
    """
    current = logger.log_file_path().resolve().parent
    if not terminal:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes('-topmost', True)
            folder = filedialog.askdirectory(
                title="Папка журнала отладки", initialdir=str(current))
            root.destroy()
            if folder:
                return Path(folder)
            return None
        except Exception:
            pass  # нет графической среды (headless) - спросим в терминале
    try:
        raw = input(f"Папка журнала (Enter - оставить {current}): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if not raw:
        return None
    folder = Path(raw).expanduser()
    if not folder.is_absolute():
        folder = (Path.cwd() / folder).resolve()
    return folder


def _cmd_size_set():
    try:
        raw = input("Новый предельный размер журнала, МБ (0 - не проверять; Enter - отмена): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if not raw:
        print("Отмена.")
        return
    try:
        value = int(raw, 10)
    except ValueError:
        print(Fore.RED + "[!] Нужно целое число МБ - не изменено." + Style.RESET_ALL)
        return
    if value < 0:
        print(Fore.RED + "[!] Отрицательное число не допускается - не изменено." + Style.RESET_ALL)
        return
    update_setting('LOG_MAX_SIZE', value)
    print(Fore.GREEN + f"Сохранено: LOG_MAX_SIZE = {value} МБ ({SETTINGS_FILE})." + Style.RESET_ALL)


def _cmd_name_set():
    try:
        raw = input(f"Имя файла журнала (сейчас {cfg.DEBUG_FILE}; Enter - отмена): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if not raw:
        print("Отмена.")
        return
    if not raw or re.search(r'[\\/:"<>|*?]', raw) or raw in ('.', '..'):
        print(Fore.RED + "[!] Имя не должно содержать путь (/, \\, :, * и др.) - не изменено." + Style.RESET_ALL)
        return
    update_setting('DEBUG_FILE', raw)
    print(Fore.GREEN + f"Сохранено: DEBUG_FILE = {raw} ({SETTINGS_FILE})." + Style.RESET_ALL)
    print("Файл со старым именем останется в папке журнала; убрать его: vdl --log clear.")


def _cmd_path_set(terminal):
    print("\n" + Fore.CYAN + "Выбор папки ЖУРНАЛА ОТЛАДКИ (это НЕ папка сохранения видео!)" + Style.RESET_ALL)
    folder = _select_log_folder(terminal)
    if folder is None:
        print("Отмена.")
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(Fore.RED + f"[!] Не удалось создать папку {folder}: {e}" + Style.RESET_ALL)
        return
    update_setting('LOG_DIR', str(folder))
    print(Fore.GREEN + f"Сохранено: LOG_DIR = {folder} ({SETTINGS_FILE})." + Style.RESET_ALL)
    print(f"Новый журнал: {folder / cfg.DEBUG_FILE}")


def _cmd_clear():
    """Удаление ВСЕХ журналов (*.log) в папке журнала - с подтверждением."""
    folder = logger.log_file_path().resolve().parent
    try:
        files = sorted(p for p in folder.glob('*.log') if p.is_file())
    except OSError:
        files = []
    if not files:
        print(f"В папке {folder} файлов *.log нет.")
        return
    total = 0
    print(f"\nФайлы журналов в {folder}:")
    for p in files:
        try:
            sz = p.stat().st_size
            total += sz
            print(f"  {p.name}  ({format_size(sz)})")
        except OSError:
            print(f"  {p.name}  (размер неизвестен)")
    print(f"Всего: {len(files)} файлов, {format_size(total)}.")
    try:
        ans = input("Удалить все? (y - да, Enter/n - нет): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if ans not in ('y', 'yes', 'д', 'да'):
        print("Отмена.")
        return
    removed = 0
    for p in files:
        try:
            p.unlink()
            removed += 1
        except OSError as e:
            print(Fore.RED + f"[!] Не удалось удалить {p.name}: {e}" + Style.RESET_ALL)
    logger.debug_file_initialized = False
    print(Fore.GREEN + f"Удалено файлов: {removed} из {len(files)}." + Style.RESET_ALL)


def _cmd_view(arg):
    """Последние N строк журнала (по умолчанию 30), постранично."""
    n = 30
    if arg:
        try:
            n = int(arg, 10)
        except ValueError:
            print(Fore.YELLOW + f"[!] «{arg}» - не число; показываю 30 строк." + Style.RESET_ALL)
            n = 30
    if n <= 0:
        print(Fore.YELLOW + "[!] Число строк должно быть больше нуля." + Style.RESET_ALL)
        return
    path = logger.log_file_path()
    if not path.exists():
        print(f"Журнал не найден: {path.resolve()}")
        return
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = f.read().splitlines()
    except OSError as e:
        print(Fore.RED + f"[!] Не удалось прочитать {path}: {e}" + Style.RESET_ALL)
        return
    if not lines:
        print("Журнал пуст.")
        return
    tail = lines[-n:]
    print(f"=== Последние {len(tail)} строк из {len(lines)} ({path.name}) ===")
    from .main import _print_paginated
    _print_paginated('\n'.join(tail))


def _cmd_open():
    """Открыть папку журнала в системном файловом менеджере."""
    folder = str(logger.log_file_path().resolve().parent)
    system = platform.system().lower()
    try:
        if system == 'windows':
            import os
            os.startfile(folder)  # только Windows
        elif system == 'darwin':
            subprocess.Popen(['open', folder])
        else:
            subprocess.Popen(['xdg-open', folder])
        print(f"Открываю папку журнала: {folder}")
    except Exception as e:
        print(Fore.YELLOW + f"[!] Не удалось открыть папку: {e}" + Style.RESET_ALL)
        print(f"Папка журнала: {folder}")


def _print_subcommands():
    print("Подкоманды (vdl --log ПОДКОМАНДА [ПАРАМЕТР]):")
    print("  (без параметров)  - путь, размер и лимит журнала")
    print("  size [set]        - размер и лимит / установить новый лимит, МБ")
    print("  name [set]        - имя файла журнала / установить новое имя")
    print("  path [set]        - папка журнала / выбрать новую (НЕ папка видео)")
    print("  delete            - удалить текущий журнал")
    print("  rename            - сохранить текущий журнал с датой в имени")
    print("  clear             - удалить все журналы (*.log), с подтверждением")
    print("  view [N]          - последние N строк (по умолчанию 30)")
    print("  open              - открыть папку журнала в проводнике")
    print("  help              - этот список")


def run_log_command(params, terminal=False):
    """
    Обрабатывает ключ --log/--logs: params - список из командной строки
    (подкоманда и, возможно, параметр). Печатает результат и возвращается;
    вызывающая сторона (main) после этого завершается, если ссылки нет.
    Поддержка: Windows, MacOS, Linux.
    """
    params = [str(p) for p in (params or [])]
    sub = params[0].lower() if params else ''
    if len(params) > 2:
        print(Fore.YELLOW + f"[!] Лишние параметры после --log проигнорированы: {' '.join(params[2:])}" + Style.RESET_ALL)
    arg = params[1] if len(params) > 1 else ''

    if sub == '':
        print_log_info()
        print("Подкоманды журнала: vdl --log help")
    elif sub == 'size':
        if arg == 'set':
            _cmd_size_set()
        else:
            print_log_info()
    elif sub == 'name':
        if arg == 'set':
            _cmd_name_set()
        else:
            print(f"Имя файла журнала: {cfg.DEBUG_FILE}")
            print(f"Папка: {logger.log_file_path().resolve().parent}")
            print("Сменить: vdl --log name set")
    elif sub == 'path':
        if arg == 'set':
            _cmd_path_set(terminal)
        else:
            print(f"Папка журнала: {logger.log_file_path().resolve().parent}")
            print(f"Сейчас журнал: {logger.log_file_path().resolve()}")
            print("Сменить: vdl --log path set")
    elif sub == 'delete':
        _delete_log(logger.log_file_path())
    elif sub == 'rename':
        _rename_log(logger.log_file_path())
    elif sub == 'clear':
        _cmd_clear()
    elif sub == 'view':
        _cmd_view(arg)
    elif sub == 'open':
        _cmd_open()
    elif sub == 'help':
        _print_subcommands()
    else:
        print(Fore.YELLOW + f"Нет подкоманды журнала «{sub}»." + Style.RESET_ALL)
        _print_subcommands()


def check_log_size_on_start(auto=False):
    """
    Стартовая проверка размера журнала (1.5.0): если файл больше
    LOG_MAX_SIZE МБ - предупреждение; интерактивно: d - удалить,
    r - переименовать (старый сохранится), Enter - оставить.
    В авто-режиме (--auto) вопросов нет - только предупреждение.
    LOG_MAX_SIZE=0 - проверка выключена. Поддержка: Windows, MacOS, Linux.
    """
    lim = _limit_mb()
    if lim <= 0:
        return
    path = logger.log_file_path()
    try:
        if not path.exists():
            return
        size = path.stat().st_size
    except OSError:
        return
    if size <= lim * MB:
        return
    print(Fore.YELLOW
          + f"[!] Журнал отладки {format_size(size)} превышает лимит {lim} МБ: {path.resolve()}"
          + Style.RESET_ALL)
    if auto:
        print("Авто-режим: файл не тронут. Очистить: vdl --log delete (или clear).")
        return
    try:
        ans = input("d — удалить, r — переименовать (сохранить старый), Enter — оставить как есть: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if ans == 'd':
        _delete_log(path)
    elif ans == 'r':
        _rename_log(path)
    # Enter или любое другое - оставить как есть

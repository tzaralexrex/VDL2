# -*- coding: utf-8 -*-
# Диалоги вывода: папка (tkinter), имя файла (буфер обмена), формат
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 220-1422)

import platform
import subprocess
from pathlib import Path

from . import state
from .config import InitialDir
from .deps import Fore, Style
from .logger import log_debug

# ctypes нужен для центрирования окна tkinter на Windows
if state.system == "windows":
    import ctypes

try:
    from tkinter import filedialog, Tk
    import tkinter as tk
except ImportError:
    tk = None
    filedialog = None

def select_output_folder(auto_mode=False):
    """
    Запрашивает у пользователя папку для сохранения файлов.
    В автоматическом режиме выбирает папку по умолчанию.
    Поддержка: Windows, MacOS, Linux.
    """
    print("\n" + Fore.CYAN + "Выберите папку для сохранения видео" + Style.RESET_ALL)
    system = platform.system().lower()
    if auto_mode:
        folder = Path(InitialDir).resolve()
        folder.mkdir(exist_ok=True)
        print(Fore.GREEN + f"Автоматически выбрана папка: {folder}" + Style.RESET_ALL)
        return folder
    if system == "windows" and tk is not None and filedialog is not None:
        try:
            # Сохраняем хэндл активного окна
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            current_thread_id = kernel32.GetCurrentThreadId()
            foreground_window = user32.GetForegroundWindow()
            user32.AttachThreadInput(user32.GetWindowThreadProcessId(foreground_window, None), current_thread_id, True)

            root = tk.Tk()
            root.withdraw()
            folder = filedialog.askdirectory(title="Выберите папку")
            root.destroy()

            # Возвращаем фокус обратно к окну
            user32.SetForegroundWindow(foreground_window)
            if folder:
                return Path(folder).resolve()
            else:
                print(Fore.YELLOW + "Папка не выбрана. Попробуйте снова." + Style.RESET_ALL)
        except Exception as e:
            print(Fore.YELLOW + f"Ошибка при открытии диалога выбора папки: {e}" + Style.RESET_ALL)
            log_debug(f"Ошибка выбора папки через tkinter: {e}")
    # Fallback для не-Windows или если tkinter не работает
    while True:
        if auto_mode:
            folder = Path(InitialDir).resolve()
            folder.mkdir(exist_ok=True)
            print(Fore.GREEN + f"Автоматически выбрана папка: {folder}" + Style.RESET_ALL)
            return folder
        print(Fore.CYAN + f"Введите путь к папке для сохранения (Enter — использовать папку по умолчанию: {InitialDir}): " + Style.RESET_ALL)
        folder = input().strip()
        if not folder:
            folder_path = Path(InitialDir).resolve()
            print(Fore.GREEN + f"Используется папка по умолчанию: {folder_path}" + Style.RESET_ALL)
        else:
            folder_path = Path(folder).resolve()
        # Проверка на запрещённые символы
        if any(s in folder_path.name for s in ['*', '?', '<', '>', '|', '"', ':']):
            print(Fore.RED + "Путь содержит запрещённые символы. Попробуйте снова." + Style.RESET_ALL)
            continue
        if not folder_path.is_dir():
            print(Fore.RED + f"Папка '{folder_path}' не существует." + Style.RESET_ALL)
            create_ans = input(Fore.CYAN + "Создать эту папку? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
            if create_ans in ("", "1"):
                try:
                    folder_path.mkdir(parents=True, exist_ok=True)
                    print(Fore.GREEN + f"Папка '{folder_path}' создана." + Style.RESET_ALL)
                    return folder_path
                except Exception as e:
                    print(Fore.RED + f"Не удалось создать папку: {e}" + Style.RESET_ALL)
                    continue
            else:
                print(Fore.YELLOW + "Введите путь к существующей папке." + Style.RESET_ALL)
                continue
        return folder_path

def ask_output_filename(default_name, output_path, output_format, auto_mode=False):
    """
    Запрашивает имя файла, проверяет существование и предлагает варианты при совпадении.
    Поддержка: Windows, MacOS, Linux.
    """
    current_name = default_name
    log_debug(f"Предлагаемое имя файла (по умолчанию): {default_name}")

    clipboard_copied = False

    # --- Копируем имя файла в буфер обмена Windows ---
    if platform.system().lower() == "windows":
        try:
            clipboard_text = f"{current_name}"
            # Используем UTF-16LE для корректной работы clip с кириллицей
            subprocess.run('clip', input=clipboard_text.encode('utf-16le'), check=True)
            clipboard_copied = True
        except Exception as e:
            log_debug(f"Не удалось скопировать имя файла в буфер обмена: {e}")

    while True:
        proposed_full_path = Path(output_path) / f"{current_name}.{output_format}"
        log_debug(f"Проверка имени файла: {proposed_full_path}")

        print(f"\n{Fore.MAGENTA}Предлагаемое имя файла: {Fore.GREEN}{current_name}.{output_format}{Style.RESET_ALL}")
        if clipboard_copied:
            print(Fore.YELLOW + f"(Имя файла скопировано в буфер обмена)" + Style.RESET_ALL)
            clipboard_copied = False  # Показываем только один раз

        if auto_mode:
            # Если файл существует — добавить индекс, иначе использовать текущее имя
            if Path(proposed_full_path).exists():
                idx = 1
                while True:
                    indexed_name = f"{current_name}_{idx}"
                    indexed_full_path = Path(output_path) / f"{indexed_name}.{output_format}"
                    if not indexed_full_path.exists():
                        return indexed_name
                    idx += 1
            else:
                return current_name

        name_input = input(Fore.CYAN + "Введите имя файла (Enter — оставить по умолчанию): " + Style.RESET_ALL).strip()

        if not name_input:  # Пользователь нажал Enter, использует предложенное имя
            if Path(proposed_full_path).exists():
                print(Fore.YELLOW + f"Файл '{current_name}.{output_format}' уже существует." + Style.RESET_ALL)
                log_debug(f"Файл '{proposed_full_path}' существует. Запрос действия.")
                choice = input(Fore.CYAN + "Перезаписать (0), выбрать другое имя (1), или добавить индекс (2)? (по умолчанию: 2): " + Style.RESET_ALL).strip()

                if choice == '0':
                    print(Fore.RED + f"ВНИМАНИЕ: Файл '{current_name}.{output_format}' будет перезаписан." + Style.RESET_ALL)
                    log_debug(f"Выбрано: перезаписать файл '{proposed_full_path}'.")
                    return current_name  # Возвращаем текущее имя для перезаписи
                elif choice == '1':
                    # Предлагаем пользователю ввести новое имя
                    print(Fore.CYAN + "Введите новое имя файла: " + Style.RESET_ALL)
                    new_name = input().strip()
                    log_debug(f"Выбрано: ввести новое имя. Введено: '{new_name}'.")
                    if new_name:
                        current_name = new_name
                    else:  # Если пользователь ничего не ввел, возвращаемся к началу цикла
                        print(Fore.YELLOW + "Имя файла не было введено. Попробуйте снова." + Style.RESET_ALL)
                        log_debug("Новое имя файла не введено. Повторный запрос.")
                        continue
                else:  # '2' или любой другой некорректный ввод - добавляем индекс
                    idx = 1
                    while True:
                        indexed_name = f"{current_name}_{idx}"
                        indexed_full_path = Path(output_path) / f"{indexed_name}.{output_format}"
                        log_debug(f"Выбрано: добавить индекс. Проверка индексированного имени: {indexed_full_path}")
                        if not indexed_full_path.exists():
                            print(Fore.GREEN + f"Файл будет сохранен как '{indexed_name}.{output_format}'." + Style.RESET_ALL)
                            log_debug(f"Выбрано: использовать индексированное имя '{indexed_name}'.")
                            return indexed_name
                        idx += 1
            else:
                log_debug(f"Файл '{proposed_full_path}' не существует. Используем это имя.")
                return current_name  # Файл не существует, можно использовать это имя
        else:  # Пользователь ввел новое имя
            new_name = name_input
            new_full_path = Path(output_path) / f"{new_name}.{output_format}"
            log_debug(f"Пользователь ввел новое имя: '{new_name}'. Проверка: {new_full_path}")
            if new_full_path.exists():
                print(Fore.YELLOW + f"Файл '{new_full_path}' уже существует." + Style.RESET_ALL)
                log_debug(f"Новое имя '{new_full_path}' уже существует. Запрос действия.")
                choice = input(Fore.CYAN + "Перезаписать (0), выбрать другое имя (1), или добавить индекс (2)? (по умолчанию: 2): " + Style.RESET_ALL).strip()

                if choice == '0':
                    print(Fore.RED + f"ВНИМАНИЕ: Файл '{new_full_path}' будет перезаписан." + Style.RESET_ALL)
                    log_debug(f"Выбрано: перезаписать файл '{new_full_path}'.")
                    return new_name
                elif choice == '1':
                    current_name = new_name  # Устанавливаем новое имя для следующей итерации
                    log_debug(f"Выбрано: ввести другое имя. Переход к следующей итерации.")
                    continue  # Возвращаемся к началу цикла, чтобы запросить новое имя
                else:  # '2' или любой другой некорректный ввод - добавляем индекс
                    idx = 1
                    while True:
                        indexed_name = f"{new_name}_{idx}"
                        indexed_full_path = Path(output_path) / f"{indexed_name}.{output_format}"
                        log_debug(f"Выбрано: добавить индекс. Проверка индексированного имени: {indexed_full_path}")
                        if not indexed_full_path.exists():
                            print(Fore.GREEN + f"Файл будет сохранен как '{indexed_name}.{output_format}'." + Style.RESET_ALL)
                            log_debug(f"Выбрано: использовать индексированное имя '{indexed_name}'.")
                            return indexed_name
                        idx += 1
            else:
                log_debug(f"Введенное имя '{new_full_path}' не существует. Используем его.")
                return new_name  # Введенное имя не существует, используем его
            
def ask_output_format(default_format, auto_mode=False, subtitle_options=None, has_chapters=False):
    """
    Запрашивает у пользователя желаемый выходной формат файла.
    Если выбраны встроенные субтитры или главы, по умолчанию предлагается mkv.
    Поддержка: Windows, MacOS, Linux.
    """
    formats = ['mp4', 'mkv', 'avi', 'webm']
    
    # Явная проверка типов и значений по умолчанию
    if subtitle_options is None:
        subtitle_options = {}
    
    # --- Определяем дефолтный формат ---
    mkv_needed = False
    if subtitle_options:
        # Если выбраны встроенные субтитры
        if subtitle_options.get('writesubtitles') or subtitle_options.get('writeautomaticsub'):
            mkv_needed = True
    
    # Явная проверка has_chapters
    if has_chapters and isinstance(has_chapters, bool):
        mkv_needed = True
    
    if mkv_needed:
        default_format = 'mkv'
        
    print("\n" + Fore.MAGENTA + "Выберите выходной формат:" + Style.RESET_ALL)
    for i, f in enumerate(formats):
        print(f"{i}: {f}")
    try:
        default_format_index = formats.index(default_format)
    except ValueError:
        default_format = 'mp4'
        default_format_index = formats.index(default_format)
    log_debug(f"Начальный/дефолтный выходной формат: {default_format} (индекс {default_format_index})")
    
    if auto_mode:
        print(Fore.GREEN + f"Использование формата по умолчанию: {default_format}" + Style.RESET_ALL)
        log_debug(f"Выбран формат по умолчанию: {default_format} (auto_mode)")
        return default_format
        
    choice = input(Fore.CYAN + f"Номер формата (по умолчанию {default_format_index}: {default_format}): " + Style.RESET_ALL).strip()
    if not choice:
        print(Fore.GREEN + f"Использование формата по умолчанию: {default_format}" + Style.RESET_ALL)
        log_debug(f"Выбран формат по умолчанию: {default_format}")
        return default_format
    elif choice.isdigit() and 0 <= int(choice) < len(formats):
        selected_format = formats[int(choice)]
        print(Fore.GREEN + f"Выбран формат: {selected_format}" + Style.RESET_ALL)
        log_debug(f"Выбран формат: {selected_format}")
        return selected_format
    else:
        print(Fore.YELLOW + "Неверный выбор формата. Использование формата по умолчанию." + Style.RESET_ALL)
        log_debug(f"Неверный выбор формата. Используется дефолтный: {default_format}")
        return default_format

# -*- coding: utf-8 -*-
# Чистые хелперы: разбор выбора позиций, уникальные имена, пути
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 1926-2083)

import platform
import re
import subprocess
from pathlib import Path

from .deps import Fore, Style


def open_in_file_manager(path):
    """
    Открывает папку в системном файловом менеджере: проводник Windows
    (os.startfile), Finder (open), Linux (xdg-open). Возвращает True,
    если команда запуска прошла, False — при ошибке (нет графической
    среды, менеджер не найден); вызывающая сторона тогда печатает путь.
    """
    folder = str(Path(path))
    system = platform.system().lower()
    try:
        if system == 'windows':
            import os
            os.startfile(folder)  # есть только в Windows
        elif system == 'darwin':
            subprocess.Popen(['open', folder])
        else:
            subprocess.Popen(['xdg-open', folder])
        return True
    except Exception:
        return False


def parse_selection(selection, total):
    """
    Расширенный парсер выбора номеров видео:
    - Поддержка диапазонов (1-5, 3-)
    - Открытый конец (7-), в середине списка трактуется как диапазон до следующего числа
    - Проверка на ошибки диапазонов и номеров
    - Вывод предупреждений при ошибках
    """
    result = set()
    errors = []
    if not selection or selection.strip() == '0':
        return set(range(1, total + 1))
    parts = [p.strip() for p in re.split(r'[ ,;]+', selection) if p.strip()]
    i = 0
    while i < len(parts):
        part = parts[i]
        if '-' in part:
            # Диапазон N-M
            if re.fullmatch(r'\d+-\d+', part):
                start, end = map(int, part.split('-', 1))
                if start > end:
                    errors.append(f"Диапазон '{part}': начало больше конца")
                elif not (1 <= start <= total) or not (1 <= end <= total):
                    errors.append(f"Диапазон '{part}' вне диапазона 1-{total}")
                else:
                    result.update(range(start, end + 1))
                i += 1
                continue
            # Открытый диапазон N-
            elif re.fullmatch(r'\d+-', part):
                start = int(part[:-1])
                # Если это не последний элемент и следующий — число, трактуем как диапазон N-M
                if i + 1 < len(parts) and parts[i + 1].isdigit():
                    end = int(parts[i + 1])
                    if start > end:
                        errors.append(f"Диапазон '{start}-{end}': начало больше конца")
                    elif not (1 <= start <= total) or not (1 <= end <= total):
                        errors.append(f"Диапазон '{start}-{end}' вне диапазона 1-{total}")
                    else:
                        result.update(range(start, end + 1))
                    i += 2
                    continue
                else:
                    # Открытый диапазон до конца
                    if 1 <= start <= total:
                        result.update(range(start, total + 1))
                    else:
                        errors.append(f"Открытый диапазон '{part}' вне диапазона 1-{total}")
                    i += 1
                    continue
            else:
                errors.append(f"Некорректный диапазон: '{part}'")
                i += 1
                continue
        else:
            # Одиночное число
            if part.isdigit():
                num = int(part)
                if 1 <= num <= total:
                    result.add(num)
                else:
                    errors.append(f"Номер '{num}' вне диапазона 1-{total}")
            else:
                errors.append(f"Некорректный номер: '{part}'")
            i += 1
    if errors:
        print(Fore.YELLOW + "Внимание! Обнаружены ошибки в выборе номеров:")
        for err in errors:
            print(f"  - {err}")
        print(Style.RESET_ALL)
    return sorted(result)

def get_unique_filename(base_name, output_path, output_format):
    """
    Генерирует уникальное имя файла, если файл уже существует.
    """
    candidate = Path(output_path) / f"{base_name}.{output_format}"
    if not candidate.exists():
        return base_name
    idx = 2
    while True:
        candidate_path = Path(output_path) / f"{base_name}_{idx}.{output_format}"
        if not candidate_path.exists():
            return f"{base_name}_{idx}"
        idx += 1

def safe_join(base, *paths):
    """
    Безопасно объединяет пути, защищает от path-injection.
    """
    # Собирает путь и проверяет, что он внутри base
    joined = Path(base).resolve().joinpath(*paths).resolve()
    if not str(joined).startswith(str(Path(base).resolve())):
        raise ValueError(f"Попытка path-injection: {joined} вне {base}")
    return str(joined)

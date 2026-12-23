# -*- coding: utf-8 -*-
# Журнал отладки
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 62-125)
#
# Путь журнала: настройки читаются из config динамически (cfg.X), чтобы
# переопределение из settings.json (pip-режим) и смена значений на ходу
# всегда были видны. Расположение:
#   LOG_DIR задан              -> LOG_DIR/DEBUG_FILE;
#   LOG_DIR пуст (по умолчанию)-> legacy: как раньше - DEBUG_FILE в текущей
#                                папке запуска (при запуске из папки скрипта
#                                это рядом с vdl.py);
#                                pip: config сам подставляет LOG_DIR = папка
#                                настроек rex.vdl, писать в site-packages
#                                нельзя.
# Фактический путь печатается при старте (main.py), чтобы пользователь всегда
# знал, куда пишется журнал (репорт 2026-12-23).

from datetime import datetime
from pathlib import Path

from . import config as cfg

debug_file_initialized = False  # Флаг инициализации файла журнала отладки


def log_file_path() -> Path:
    """Фактический абсолютный путь к файлу журнала debug.log.
    Поддержка: Windows, MacOS, Linux."""
    if cfg.LOG_DIR:
        return Path(cfg.LOG_DIR).expanduser() / cfg.DEBUG_FILE
    return Path(cfg.DEBUG_FILE)


def log_debug(message):
    """
    Записывает сообщение в файл журнала отладки, если DEBUG включён.
    Поддержка: Windows, MacOS, Linux.
    """
    global debug_file_initialized

    # Если отладка выключена — ничего не делаем
    if not cfg.DEBUG:
        return

    # Формируем строку для записи в лог
    log_line = f"[{datetime.now()}] {message}\n"

    log_file = log_file_path()
    try:
        if log_file.parent and str(log_file.parent):
            log_file.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass  # не можем создать папку журнала - при записи получим ошибку и покажем её

    # Если файл ещё не инициализирован — открываем в нужном режиме
    if not debug_file_initialized:
        mode = 'a' if cfg.DEBUG_APPEND else 'w'
        try:
            with open(log_file, mode, encoding='utf-8') as f:
                if cfg.DEBUG_APPEND:
                    # В режиме дописывания — добавляем разделитель и заголовок нового сеанса
                    f.write(f"\n{'='*60}\n--- Начинается новый сеанс отладки [{datetime.now()}] ---\n")
                # В режиме 'w' — просто записываем первую строку
                f.write(log_line)
            debug_file_initialized = True
        except OSError as e:
            print(f"[!] Не удалось открыть журнал {log_file}: {e}")
            debug_file_initialized = True  # не пытаемся снова на каждой строке
    else:
        # Если файл уже инициализирован — просто дописываем строку
        try:
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(log_line)
        except OSError:
            pass  # журнал недоступен, но работу не прерываем

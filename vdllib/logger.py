# -*- coding: utf-8 -*-
# Журнал отладки
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 62-125)

from datetime import datetime

from .config import DEBUG, DEBUG_APPEND, DEBUG_FILE

debug_file_initialized = False  # Флаг инициализации файла журнала отладки

def log_debug(message):
    """
    Записывает сообщение в файл журнала отладки, если DEBUG включён.
    Поддержка: Windows, MacOS, Linux.
    """
    global debug_file_initialized

    # Если отладка выключена — ничего не делаем
    if not DEBUG:
        return

    # Формируем строку для записи в лог
    log_line = f"[{datetime.now()}] {message}\n"

    # Если файл ещё не инициализирован — открываем в нужном режиме
    if not debug_file_initialized:
        mode = 'a' if DEBUG_APPEND else 'w'
        with open(DEBUG_FILE, mode, encoding='utf-8') as f:
            if DEBUG_APPEND:
                # В режиме дописывания — добавляем разделитель и заголовок нового сеанса
                f.write(f"\n{'='*60}\n--- Начинается новый сеанс отладки [{datetime.now()}] ---\n")
            # В режиме 'w' — просто записываем первую строку
            f.write(log_line)
        debug_file_initialized = True
    else:
        # Если файл уже инициализирован — просто дописываем строку
        with open(DEBUG_FILE, 'a', encoding='utf-8') as f:
            f.write(log_line)

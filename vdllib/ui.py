# -*- coding: utf-8 -*-
# Интерактивный ввод: ожидание Enter/клавиш с таймаутом
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 2250-2314)
#
# 1.11.8: центральный ask() — все вопросы пользователю идут через него.
# В средах с закрытым stdin (PS Remoting/WinRM — даже без psutil, когда
# _detect_ps_remoting не распознал сеанс; перенаправленный ввод; пайп,
# кончившийся посреди работы) input() мгновенно поднимает EOFError и
# запрос «игнорируется». ask() ловит EOF: печатает одно пояснение,
# запоминает состояние (state.STDIN_DEAD) и возвращает ответ по умолчанию
# (обычно '' — как Enter); последующие вопросы не печатаются вовсе.

import platform
import sys
import time

from . import state
from .deps import Fore, Style
from .logger import log_debug


def stdin_dead():
    """True — ввод уже известен как недоступный (первый EOF пойман в ask())."""
    return state.STDIN_DEAD


def _report_stdin_dead():
    """Одноразовое пояснение при первом EOF на вопросе пользователю."""
    if not state.STDIN_DEAD:
        state.STDIN_DEAD = True
        log_debug("stdin закрыт (EOF на вопросе пользователю): дальнейшие вопросы "
                  "не задаются, применяются ответы по умолчанию (как Enter)")
        print(Fore.YELLOW + "[!] Ввод недоступен: stdin закрыт (удалённый сеанс PS / "
              "перенаправленный ввод). Дальнейшие вопросы не задаются — "
              "применяются ответы по умолчанию (как Enter)." + Style.RESET_ALL)


def ask(prompt='', default=''):
    """
    input() с защитой от закрытого stdin (1.11.8): WinRM, перенаправление,
    пайп. EOF/OSError -> одно пояснение, state.STDIN_DEAD запоминается,
    возвращается default (обычно '' — как Enter; у всех вопросов скрипта
    Enter — безопасный вариант: подтверждения удаления по умолчанию «нет»,
    меню — значения по умолчанию). KeyboardInterrupt НЕ глотается —
    обработка Ctrl+C остаётся на вызывающих, как и раньше.
    Уже известный закрытый stdin: сразу default, не печатая мёртвый вопрос.
    """
    if state.STDIN_DEAD:
        return default
    try:
        return input(prompt)
    except (EOFError, OSError, RuntimeError):
        _report_stdin_dead()
        return default

# Охрана платформенных импортов (перенос из начала vdl.py)
if state.system == "windows":
    import msvcrt
elif state.system == "darwin":
    # MacOS: msvcrt не нужен
    pass

def wait_keys(wait_only_enter, enter_pressed, timeout):
    """
    Ожидает нажатие клавиши Enter или таймаут, поддерживает паузу по Space.
    """
    system = platform.system().lower()
    try:
        if system == "windows":
            start_time = time.time()
            last_sec = -1
            while True:
                elapsed = time.time() - start_time
                left = int(timeout - elapsed)
                if not wait_only_enter[0] and left != last_sec and left >= 0:
                    print(f"\rОжидание... {left} сек. ", end='', flush=True)
                    last_sec = left
                if msvcrt.kbhit():
                    ch = msvcrt.getwch()
                    if ch == '\r' or ch == '\n':
                        print()
                        enter_pressed[0] = True
                        return
                    elif ch == ' ':
                        wait_only_enter[0] = True
                        print(Fore.CYAN + "\nПауза: нажмите Enter для продолжения..." + Style.RESET_ALL)
                        while True:
                            if msvcrt.kbhit():
                                ch2 = msvcrt.getwch()
                                if ch2 == '\r' or ch2 == '\n':
                                    print()
                                    enter_pressed[0] = True
                                    return
                            time.sleep(0.05)
                if not wait_only_enter[0] and elapsed >= timeout:
                    print()
                    return
                time.sleep(0.05)
        else:
            # POSIX (MacOS/Linux): select по stdin с таймаутом. Раньше здесь был
            # поток с input(): после таймаута поток оставался заблокированным на
            # stdin и «съедал» первую строку следующего запроса — ввод «пропадал».
            import select
            start_time = time.time()
            last_sec = -1
            while True:
                elapsed = time.time() - start_time
                left = int(timeout - elapsed)
                if not wait_only_enter[0] and left != last_sec and left >= 0:
                    print(f"\rОжидание... {left} сек. ", end='', flush=True)
                    last_sec = left
                ready, _, _ = select.select([sys.stdin], [], [], 0.1)
                if ready:
                    line = sys.stdin.readline()
                    if line == '':  # EOF на stdin
                        print()
                        return
                    text = line.strip()
                    if text.startswith(' '):
                        # Пауза: строка, начинающаяся с пробела (аналог Space в Windows)
                        wait_only_enter[0] = True
                        print(Fore.CYAN + "\nПауза: нажмите Enter для продолжения..." + Style.RESET_ALL)
                        continue
                    # Enter (пустая строка) или любой другой текст — продолжаем
                    print()
                    enter_pressed[0] = True
                    return
                if not wait_only_enter[0] and elapsed >= timeout:
                    print()
                    return
    except Exception:
        print()
        return

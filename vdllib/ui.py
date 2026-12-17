# -*- coding: utf-8 -*-
# Интерактивный ввод: ожидание Enter/клавиш с таймаутом
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 2250-2314)

import platform
import time

from . import state
from .deps import Fore, Style
from .logger import log_debug

# Охрана платформенных импортов (перенос из начала vdl.py)
if state.system == "windows":
    import msvcrt
    import ctypes
elif state.system == "darwin":
    # MacOS: msvcrt и ctypes не нужны
    pass

def wait_input(flag):
    """
    Ожидает нажатие Enter в отдельном потоке, устанавливает флаг при вводе.
    Используется для кроссплатформенного ожидания ввода с таймаутом.
    Поддержка: Windows, MacOS, Linux.
    """
    input()
    flag[0] = True

def wait_keys(wait_only_enter, enter_pressed, timeout):
    """
    Ожидает нажатие клавиши Enter или таймаут, поддерживает паузу по Space.
    Поддержка: Windows, MacOS, Linux.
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
            # Кроссплатформенный вариант: input с таймаутом через поток
            import threading
            flag = [False]
            input_thread = threading.Thread(target=wait_input, args=(flag,))
            input_thread.daemon = True
            input_thread.start()
            for left in range(timeout, 0, -1):
                print(f"\rОжидание... {left} сек. ", end='', flush=True)
                input_thread.join(1)
                if flag[0]:
                    print()
                    enter_pressed[0] = True
                    return
            print()
            return
    except Exception:
        print()
        return

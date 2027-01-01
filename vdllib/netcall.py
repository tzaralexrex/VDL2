# -*- coding: utf-8 -*-
# Сетевые вызовы с немедленной реакцией на Ctrl+C (1.11.5, репорт
# 2027-01-01: во время проверки куки-файла скрипт «не реагировал» на
# Ctrl+C, прерывание срабатывало, только пока пользователь держал кнопки).
#
# Причина: в Windows Ctrl+C не прерывает блокирующее чтение сокета на
# уровне C — KeyboardInterrupt поднимается лишь когда управление
# возвращается в байт-код Python. yt-dlp extract_info сидит в socket.read
# по несколько секунд на каждый запрос (проверка кук — до ~20 с с учётом
# собственных повторов), и всё это время главный поток «не видит» сигнал.
#
# Решение: вызов выполняется в фоновом потоке (daemon), а главный поток
# ждёт его короткими порциями time.sleep — такие ожидания прерываются
# Ctrl+C мгновенно. После прерывания брошенный поток дорабатывает сам:
# результат игнорируется, в консоль он ничего не печатает (в поток
# передаётся только сам сетевой вызов без вывода). До завершения
# брошенного вызова yt-dlp может перезаписывать куки-файл (save_cookies
# на выходе из контекстного менеджера), поэтому новый сетевой вызов
# сначала ждёт его окончание — не дольше NET_CALL_GRACE секунд; ожидание
# тоже порезано на короткие порции и прерывается Ctrl+C.

import threading
import time

from .logger import log_debug

NET_CALL_GRACE = 25.0   # сколько максимум ждать брошенный предыдущий вызов, с
_SLICE = 0.05            # порция ожидания результата/потока, с

_lock = threading.Lock()
_last_thread = None     # предыдущий вызов (мог быть брошен Ctrl+C)


def _join_alive(thread, timeout, why):
    """Ждёт живой поток порциями по _SLICE (Ctrl+C прерывает ожидание)."""
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        time.sleep(_SLICE)
    if thread.is_alive():
        log_debug(f"netcall: предыдущий вызов ({why}) ещё работает спустя {timeout:.0f} с — "
                  f"продолжаем параллельно")


def run_interruptible(fn, label="сетевой запрос"):
    """
    Выполняет fn() в фоновом потоке и возвращает его результат (или
    пробрасывает его исключение). KeyboardInterrupt пробрасывается
    немедленно, не дожидаясь завершения fn: брошенный вызов дорабатывает
    в фоне (daemon-поток), его результат отбрасывается. Перед новым
    вызовом дожидаем брошенный предыдущий (yt-dlp дописывает куки-файл
    на выходе — параллельная работа с тем же файлом нам не нужна).
    """
    global _last_thread
    with _lock:
        prev = _last_thread
    if prev is not None and prev.is_alive():
        _join_alive(prev, NET_CALL_GRACE, label)

    result = {}
    done = threading.Event()

    def _runner():
        try:
            result['value'] = fn()
        except BaseException as e:   # noqa: BLE001 — пробрасываем в главный поток
            result['exc'] = e
        finally:
            done.set()

    t = threading.Thread(target=_runner, name='vdl-netcall', daemon=True)
    with _lock:
        _last_thread = t
    t.start()
    try:
        while not done.is_set():
            time.sleep(_SLICE)
    except KeyboardInterrupt:
        # Поток дорабатает сам (daemon): yt-dlp закрыть файлы кук успеет,
        # результат уже никому не нужен. Не ждём — Ctrl+C должен быть
        # мгновенным (репорт 2027-01-01: «не реагировал, пока держал кнопки»).
        log_debug(f"netcall: прервано ожидание «{label}» (Ctrl+C); вызов дорабатает в фоне")
        raise
    if 'exc' in result:
        raise result['exc']
    return result.get('value')

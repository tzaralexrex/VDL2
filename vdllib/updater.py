# -*- coding: utf-8 -*-
# Самообновление скрипта: ключ -u/--update (1.9.0).
# pip-режим: последняя версия спрашивается с PyPI, пакет обновляется
# через pip (при отказе из-за прав - повтор с --user).
# legacy-режим: скачивается tar.gz main-ветки репозитория GitHub и
# перезаписываются ТОЛЬКО отличающиеся файлы проекта; технические
# файлы (settings.json, debug.log, last_dir.txt, cookies_last.json)
# в архив не входят и не трогаются. После обновления нужен перезапуск:
# запущенный процесс продолжает работать старым кодом.

import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from . import __version__
from .deps import Fore, Style, parse_version, requests
from .logger import log_debug
from .modes import APP_NAME, RUN_MODE

# Архив main-ветки репозитория проекта (tech/ и .git в архив не входят)
REPO_ARCHIVE_URL = 'https://codeload.github.com/tzaralexrex/VDL2/tar.gz/refs/heads/main'
_DOWNLOAD_TIMEOUT = 60  # секунд: архив репозитория может качаться небыстро


def _version_from_source(text):
    """Версия из исходника ('__version__ = '1.2.3'') или None."""
    m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
    return m.group(1) if m else None


def _print_network_error(err):
    """Единое сообщение при сетевом отказе обновления."""
    print(Fore.RED + f"Не удалось получить данные для обновления: {err}" + Style.RESET_ALL)
    print("Проверьте подключение к интернету (github.com / pypi.org) и попробуйте позже,\n"
          "либо обновите вручную: legacy — свежий архив репозитория GitHub,\n"
          "pip — pip install -U rex.vdl.")


def _update_pip():
    """pip-режим: проверка PyPI и обновление пакета через pip."""
    from .deps import _pypi_latest
    print(f"Проверяю обновления {APP_NAME} на PyPI…", end='', flush=True)
    try:
        latest = _pypi_latest(APP_NAME)
    except Exception as e:
        print()
        _print_network_error(e)
        log_debug(f"--update (pip): PyPI недоступен: {e}")
        return False
    if parse_version(__version__) >= parse_version(latest):
        print(f" уже актуальная версия: {__version__} (PyPI: {latest}).")
        log_debug(f"--update (pip): актуальная версия {__version__}, PyPI: {latest}")
        return False
    print(f"\nДоступна версия {latest} (у вас {__version__}). Обновляю пакет через pip…")
    log_debug(f"--update (pip): {__version__} -> {latest}")
    cmd = [sys.executable, '-m', 'pip', 'install', '-U', APP_NAME]
    result = subprocess.run(cmd)
    if result.returncode != 0:
        # Системный Python без прав записи в site-packages - пробуем в user-папку
        print(Fore.YELLOW + f"pip завершился с кодом {result.returncode}, пробую с --user…" + Style.RESET_ALL)
        result = subprocess.run(cmd + ['--user'])
    if result.returncode != 0:
        print(Fore.RED + f"Не удалось обновить {APP_NAME} автоматически (код {result.returncode}).\n"
              f"Команда для ручного запуска: {cmd}" + Style.RESET_ALL)
        log_debug(f"--update (pip): pip failed, rc={result.returncode}")
        return False
    print(Fore.GREEN + f"{APP_NAME} обновлён до {latest}. Перезапустите скрипт." + Style.RESET_ALL)
    return True


def _extract_repo_archive(tmp):
    """
    Скачивает и распаковывает архив main-ветки во временную папку;
    возвращает путь к корню проекта в архиве (папка с vdl.py и vdllib/).
    """
    resp = requests.get(REPO_ARCHIVE_URL, timeout=_DOWNLOAD_TIMEOUT)
    if not resp.ok:
        raise OSError(f"HTTP {resp.status_code}")
    arch = Path(tmp) / 'repo.tar.gz'
    arch.write_bytes(resp.content)
    # filter='data' (Python 3.12+) отсекает небезопасные пути в архиве
    # (выход за папку, абсолютные пути); на старом Python - обычное извлечение
    try:
        with tarfile.open(arch) as tf:
            tf.extractall(tmp, filter='data')
    except TypeError:
        with tarfile.open(arch) as tf:
            tf.extractall(tmp)
    for entry in Path(tmp).iterdir():
        if entry.is_dir() and (entry / 'vdl.py').is_file() and (entry / 'vdllib').is_dir():
            return entry
    raise OSError("в архиве репозитория не найден проект (vdl.py + vdllib/)")


def _update_legacy():
    """legacy-режим: скачивание main-ветки GitHub и замена изменившихся файлов."""
    script_dir = Path(__file__).resolve().parent.parent  # папка с vdl.py
    print("Проверяю обновления в репозитории проекта (GitHub, ветка main)…", end='', flush=True)
    with tempfile.TemporaryDirectory(prefix='vdl_upd_') as tmp:
        try:
            root = _extract_repo_archive(tmp)
        except Exception as e:
            print()
            _print_network_error(e)
            log_debug(f"--update (legacy): архив не получен: {e}")
            return False
        init_src = (root / 'vdllib' / '__init__.py').read_text(encoding='utf-8')
        remote_version = _version_from_source(init_src)
        if not remote_version:
            print(Fore.RED + " в архиве не найдена версия проекта - обновление отменено." + Style.RESET_ALL)
            log_debug("--update (legacy): __version__ не распознан в архиве")
            return False
        if parse_version(__version__) >= parse_version(remote_version):
            print(f" уже актуальная версия: {__version__} (в репозитории: {remote_version}).")
            log_debug(f"--update (legacy): актуальная версия {__version__}, в репозитории {remote_version}")
            return False
        print(f"\nДоступна версия {remote_version} (у вас {__version__}).")
        # Обновляем ТОЛЬКО отличающиеся файлы: одинаковые не трогаем
        # (не сбивается mtime, git-клон остаётся чистым, локальные
        # технические файлы в архив не входят и не затрагиваются)
        changed = []
        for f in sorted(root.rglob('*')):
            if not f.is_file():
                continue
            rel = f.relative_to(root)
            dst = script_dir / rel
            try:
                if dst.is_file() and dst.read_bytes() == f.read_bytes():
                    continue
            except OSError:
                pass
            changed.append(rel)
        if not changed:
            print("Файлы проекта не отличаются - обновление не требуется.")
            return False
        shown = ', '.join(str(c) for c in changed[:10]) + ('…' if len(changed) > 10 else '')
        print(f"Обновляю файлы ({len(changed)}): {shown}")
        log_debug(f"--update (legacy): {__version__} -> {remote_version}, файлы: "
                  f"{[str(c) for c in changed]}")
        for rel in changed:
            dst = script_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / rel, dst)
    print(Fore.GREEN + f"{APP_NAME} обновлён до {remote_version}. Перезапустите скрипт." + Style.RESET_ALL)
    print(Fore.YELLOW + "Локальные правки файлов проекта (если были) перезаписаны; "
          "settings.json, журнал и куки-файлы не тронуты." + Style.RESET_ALL)
    return True


def run_update():
    """
    Самообновление скрипта по ключу -u/--update: pip-режим обновляет
    пакет через pip, legacy скачивает архив main-ветки GitHub и меняет
    отличающиеся файлы. Печатает результат; возвращает True, если
    что-то обновилось (нужен перезапуск скрипта).
    """
    log_debug(f"--update: запуск, режим {RUN_MODE}, версия {__version__}")
    if RUN_MODE == 'pip':
        return _update_pip()
    return _update_legacy()

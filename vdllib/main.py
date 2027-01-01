# -*- coding: utf-8 -*-
# Точка входа: разбор аргументов и главный сценарий
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 1897-4052)

import argparse
import os
import platform
import re
import shutil
import signal
import sys
import time
import traceback
from pathlib import Path

from . import config as cfg
from . import journal, resume, state
from .config import COOKIES_FB, COOKIES_RT, COOKIES_TG, COOKIES_VI, COOKIES_VK, COOKIES_YT, DEBUG, MAX_RETRIES, PAGE_SIZE, PAGE_TIMEOUT
from .cookies import CookieAuthFatalError, get_platform_cookies
from .deps import DownloadError, Fore, Style, js_runtime_description, notify_pip_updates, yt_dlp
from .downloader import download_video, fallback_download
from .ffmpeg_utils import detect_ffmpeg_path
from .formats import choose_format, find_best_audio, find_best_video, find_by_format_id
from .fs_utils import get_unique_filename, open_in_file_manager, parse_selection
from .logger import log_debug, log_file_path
from .logs import LOG_SUBCOMMANDS, check_log_size_on_start, run_log_command
from .modes import APP_NAME, RUN_MODE, SETTINGS_FILE, TECH_DIR, app_version
from .muxing import check_mkv_integrity, mux_mkv_with_subs_and_chapters, save_chapters_to_file
from .output import ask_output_filename, ask_output_format, select_output_folder
from .playlists import (collect_playlists, collect_user_choices_for_playlists, download_tasks,
                        has_nested_playlists, print_playlist_paginated, print_playlists_tree)
from .settings import interactive_edit
from .subtitles import ask_and_select_subtitles
from .urlutils import (extract_platform_and_url, get_youtube_playlists_url,
                       is_youtube_channel_url, is_youtube_playlists_url)
from .video_info import get_video_info, is_video_unavailable_error, safe_get_video_info

# --- Темы расширенной справки (--help ТЕМА, задача 1.4.0): тема -> заголовок
# раздела README. Порядок кортежа = порядок вывода списка при опечатке. ---
_README_SECTIONS = (
    ('cookie',     'Куки и авторизация'),
    ('settings',   'Настройки'),
    ('install',    'Установка с нуля (для обычного пользователя)'),
    ('keys',       'Ключи запуска'),
    ('features',   'Возможности'),
    ('quickstart', 'Быстрый старт'),
    ('lang',       'Язык метаданных YouTube'),
    ('debug',      'Журнал отладки'),
    ('nys',        'Нормализатор субтитров nys'),
    ('ffmpeg',     'ffmpeg и JS-рантайм'),
    ('arch',       'Архитектура (для разработчика)'),
    ('known',      'Известные тонкости (уже обработаны скриптом)'),
    ('links',      'Ссылки'),
)
HELP_TOPICS = dict(_README_SECTIONS)
HELP_TOPICS.update({
    'full': None,  # весь README постранично
    # Синонимы: разные привычки написания
    'cookies': 'Куки и авторизация',
    'setup': 'Установка с нуля (для обычного пользователя)',
    'update': 'Установка с нуля (для обычного пользователя)',  # абзац «Обновление» внутри раздела
    'start': 'Быстрый старт',
    'youtube': 'Язык метаданных YouTube',
    'log': 'Журнал отладки',
    'dev': 'Архитектура (для разработчика)',
    'issues': 'Известные тонкости (уже обработаны скриптом)',
})


def _load_readme_text():
    """
    Текст README.md для --help ТЕМА: в исходниках/legacy — файл рядом с
    пакетом; в pip-установке — описание пакета из METADATA (readme из
    pyproject попадает в METADATA при сборке колеса). None — не найдено.
    """
    for cand in (Path(__file__).resolve().parent.parent / 'README.md',
                 Path(__file__).resolve().parent / 'README.md'):
        if cand.is_file():
            try:
                return cand.read_text(encoding='utf-8')
            except OSError:
                pass
    if RUN_MODE == 'pip':
        try:
            from importlib.metadata import metadata
            desc = metadata(APP_NAME).get('Description', '')
            if len(desc) > 200:  # полное описание (README), а не заглушка
                return desc
        except Exception:
            pass  # метаданные недоступны - скажем «README не найден»
    return None


def _extract_readme_section(text, title):
    """
    Строки раздела «## title» до следующего «## » (подразделы «### »
    остаются внутри раздела). None — раздел не найден.
    """
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if ln.strip() == f'## {title}':
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if lines[j].startswith('## '):
            end = j
            break
    return '\n'.join(lines[start:end]).rstrip()


def _highlight_readme(text):
    """Подсвечивает заголовки Markdown при выводе README в терминал."""
    out = []
    for ln in text.splitlines():
        if ln.startswith('### '):
            out.append(Fore.CYAN + ln + Style.RESET_ALL)
        elif ln.startswith('## '):
            out.append(Style.BRIGHT + Fore.CYAN + ln + Style.RESET_ALL)
        elif ln.startswith('# '):
            out.append(Style.BRIGHT + Fore.YELLOW + ln + Style.RESET_ALL)
        else:
            out.append(ln)
    return '\n'.join(out)


def _print_paginated(text):
    """
    Постраничный вывод с паузами «Enter — дальше, q — выход». Паузы только
    в интерактивном терминале; в пайпах/тестах (не-tty) — сразу всё.
    """
    lines = text.splitlines()
    try:
        page = max(10, shutil.get_terminal_size(fallback=(80, 24)).lines - 2)
    except (OSError, ValueError):
        page = 22
    total_pages = max(1, (len(lines) + page - 1) // page)
    interactive = sys.stdin.isatty() and sys.stdout.isatty()
    for num, start in enumerate(range(0, len(lines), page), 1):
        for ln in lines[start:start + page]:
            print(ln)
        if interactive and num < total_pages:
            try:
                ans = input(Fore.CYAN + f"— стр. {num}/{total_pages}: Enter — дальше, q — выход — " + Style.RESET_ALL)
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if ans.strip().lower() in ('q', 'й', 'quit', 'exit'):
                return


def _show_help_topic(topic, parser):
    """
    Расширенная справка (1.4.0): '' — краткая справка argparse; 'full' —
    весь README постранично; тема — раздел README (cookie, settings,
    install, ...); неизвестная тема — список доступных тем.
    Завершает процесс с кодом 0.
    """
    if not topic:
        parser.print_help()
        sys.exit(0)
    readme = _load_readme_text()
    if readme is None:
        print(Fore.YELLOW + "README не найден в этой установке — краткая справка:" + Style.RESET_ALL)
        parser.print_help()
        sys.exit(0)
    if topic == 'full':
        print(Fore.CYAN + f"{APP_NAME}: полный README (q — прервать вывод)" + Style.RESET_ALL)
        print()
        _print_paginated(_highlight_readme(readme))
        sys.exit(0)
    title = HELP_TOPICS.get(topic)
    section = _extract_readme_section(readme, title) if title else None
    if section is None:
        avail = ', '.join(t for t, _ in _README_SECTIONS)
        print(Fore.YELLOW + f"Нет темы справки «{topic}»." + Style.RESET_ALL)
        print(f"Доступные темы (vdl --help ТЕМА): {avail}, full (весь README).")
        print("Синонимы: cookies, setup, update, start, youtube, log, dev, issues.")
        sys.exit(0)
    print(Style.BRIGHT + Fore.CYAN + f"=== {APP_NAME}: {title} ===" + Style.RESET_ALL)
    print()
    _print_paginated(_highlight_readme(section))
    print(Fore.CYAN + "=== конец раздела; другие темы: vdl --help ТЕМА; весь README: vdl --help full ===" + Style.RESET_ALL)
    sys.exit(0)


def parse_args():
    """
    Парсит аргументы командной строки.
    """
    parser = argparse.ArgumentParser(
        prog='vdl',
        add_help=False,
        description=(
            "Универсальный загрузчик видео/аудио (обёртка над yt-dlp): качество\n"
            "и кодеки из меню, плейлисты с выбором позиций диапазонами,\n"
            "аудиодорожки (оригинал/автоперевод), субтитры с нормализацией,\n"
            "главы, интеграция субтитров и глав в MKV, куки для сайтов с\n"
            "авторизацией (YouTube, VK и др.)."
        ),
        epilog=(
            "обновление:  vdl -u — самообновление (движок: pip install -U yt-dlp)\n"
            "докачка:     vdl -r — продолжить последнюю незавершённую закачку («r» на запросе — то же)\n"
            "справка:     vdl --help ТЕМА — расширенная: full (весь README), cookie,\n"
            "             settings, install, keys, features, quickstart, lang, debug,\n"
            "             nys, ffmpeg, arch, links; без темы — этот экран\n"
            "прерывание:  Ctrl+C — прервать текущую операцию и вернуться к вводу ссылки;\n"
            "             на запросе ссылки Ctrl+C завершает скрипт;\n"
            "             Ctrl+Break (Windows) / Ctrl+\\ (Linux, macOS) — немедленный выход."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('url', nargs='?', help='Ссылка на видео или плейлист')
    parser.add_argument('--auto', '-a', action='store_true',
                        help='Автоматический режим: одиночное видео — без вопросов (формат/папка/имя по умолчанию, максимум качества); плейлист — параметры один раз для первого видео')
    parser.add_argument('--terminal', '-t', action='store_true', help='Все запросы только в терминале, без окон диалогов (для удалённой консоли; в удалённом сеансе PS Remoting включается автоматически)')
    parser.add_argument('--bestvideo', action='store_true', help='Использовать bestvideo')
    parser.add_argument('--bestaudio', action='store_true', help='Использовать bestaudio')
    parser.add_argument('--settings', action='store_true', help='Интерактивный редактор настроек: ваши значения пишутся в settings.json (pip - в папке настроек rex.vdl, legacy - рядом с vdl.py) и применяются поверх значений по умолчанию из vdllib/config.py. Самостоятельная операция: после редактора скрипт завершается, ссылка в той же команде не используется')
    parser.add_argument('--version', '-v', action='store_true', help='Показать версию и режим запуска')
    parser.add_argument('--update', '-u', action='store_true', help='Самообновление скрипта (pip — через pip, legacy — из репозитория GitHub); самостоятельная операция, после неё нужен перезапуск')
    parser.add_argument('--resume', '-r', action='store_true',
                        help='Продолжить последнюю незавершённую закачку с теми же параметрами; самостоятельная операция, как --settings')
    parser.add_argument('--verbose', action='store_true',
                        help='Расширенный вывод: подсказки при работе, подробные описания опций в --settings, полный README в --help')
    # Свой --help (add_help=False): понимает тему — «vdl --help cookie»,
    # «vdl --help full», «vdl --verbose --help» (= full)
    parser.add_argument('--help', '-h', dest='help_topic', nargs='?', const='', default=None,
                        help='Краткая справка; с темой — раздел: full (весь README), cookie, settings, install, keys, features, quickstart, lang, debug, nys, ffmpeg, arch, links; синонимы: cookies, setup, update, start, youtube, log, dev, issues')
    # Журнал отладки (1.5.0): nargs='*' - подкоманда и параметр после ключа
    parser.add_argument('--log', '--logs', dest='log_cmd', nargs='*', default=None,
                        help='Журнал отладки: без параметров - путь и размер; size [set], name [set], path [set], delete, clear, rename, view [N], open, help')
    # Для совместимости с одиночным тире и без тире
    # Собираем все sys.argv, ищем вручную
    args, unknown = parser.parse_known_args()
    # --log/--logs: ссылка внутри параметров - это ссылка на скачивание
    # («vdl --log https://...» = показать инфо журнала и качать дальше)
    if args.log_cmd:
        cleaned = []
        for tok in args.log_cmd:
            if re.match(r'^https?://', str(tok)):
                if not args.url:
                    args.url = tok
                continue
            cleaned.append(tok)
        args.log_cmd = cleaned
    # Поддержка ключей без тире (например, auto, bestvideo, terminal, settings, version)
    for arg in sys.argv[1:]:
        if arg.lower() == 'auto':
            args.auto = True
        if arg.lower() == 'terminal':
            args.terminal = True
        if arg.lower() == 'bestvideo':
            args.bestvideo = True
        if arg.lower() == 'bestaudio':
            args.bestaudio = True
        if arg.lower() == 'settings':
            args.settings = True
        if arg.lower() == 'version':
            args.version = True
        if arg.lower() == 'update':
            args.update = True
        if arg.lower() == 'resume':
            args.resume = True
        if arg.lower() == 'verbose':
            args.verbose = True
    # help без тире: «vdl help» — краткая справка, «vdl help cookie» — тема
    # (тема берётся только из известного списка, чтобы не путать со ссылкой)
    if args.help_topic is None:
        argv_rest = sys.argv[1:]
        for i, arg in enumerate(argv_rest):
            if arg.lower() == 'help':
                # «vdl --log help» / «vdl log help» — это подкоманда журнала,
                # а не вызов краткой справки: пропускаем help после log-ключа
                prev = argv_rest[i - 1].lower().lstrip('-') if i > 0 else ''
                if prev in ('log', 'logs'):
                    continue
                args.help_topic = ''
                nxt = argv_rest[i + 1:i + 2]
                if nxt and nxt[0].lower() in HELP_TOPICS:
                    args.help_topic = nxt[0].lower()
                break
    # log/logs без тире (1.5.0): «vdl log delete», «vdl log size set»,
    # «vdl log view 50» (подкоманда - только из известного списка)
    if args.log_cmd is None:
        argv_rest = sys.argv[1:]
        for i, arg in enumerate(argv_rest):
            if arg.lower() in ('log', 'logs'):
                params = []
                rest = argv_rest[i + 1:]
                if rest and rest[0].lower() in LOG_SUBCOMMANDS:
                    params.append(rest[0].lower())
                    nxt = rest[1:2]
                    if (params[0] in ('size', 'name', 'path')
                            and nxt and nxt[0].lower() == 'set'):
                        params.append('set')
                    elif params[0] == 'view' and nxt and nxt[0].isdigit():
                        params.append(nxt[0])
                args.log_cmd = params
                # само слово log/logs могло попасть позиционным в url
                if args.url and str(args.url).lower() in ('log', 'logs'):
                    args.url = None
                break
    # Слово-ключ в url - не ссылка; url ищем вручную, если его нет
    if args.url and str(args.url).lower() in ('log', 'logs'):
        args.url = None
    if not args.url:
        for arg in sys.argv[1:]:
            if re.match(r'^https?://', arg):
                args.url = arg
                break
    # --- Справка обрабатывается здесь: краткая, тема или полный README
    # (--help full и --verbose --help — полный README с постраничными паузами) ---
    if args.help_topic is not None:
        topic = args.help_topic.strip().lower()
        if not topic and args.verbose:
            topic = 'full'
        _show_help_topic(topic, parser)
    return args

def _hard_exit(signum, frame):
    """
    Обработчик Ctrl+Break (Windows) / Ctrl+\\ (Linux, MacOS): немедленный
    выход из любой точки работы. SystemExit — BaseException, обычные
    «except Exception» внутри vdllib его не перехватывают, finally-блоки
    при раскрутке стека выполняются.
    """
    print("\n" + Fore.YELLOW + "Работа прервана." + Style.RESET_ALL)
    sys.exit(0)


def _install_hard_exit():
    """
    Регистрирует немедленное прерывание работы: Ctrl+Break (Windows-терминал),
    Ctrl+\\ (Linux, MacOS). Дополняет Ctrl+C (см. _session_loop).
    """
    if hasattr(signal, 'SIGBREAK'):
        signal.signal(signal.SIGBREAK, _hard_exit)
    elif hasattr(signal, 'SIGQUIT'):
        signal.signal(signal.SIGQUIT, _hard_exit)


def _detect_ps_remoting():
    """
    Определяет запуск внутри PS Remoting — удалённого сеанса PowerShell поверх
    WinRM: в цепочке родительских процессов есть wsmprovhost.exe (хост
    удалённых сессий; winrshost.exe — то же семейство). В таких сеансах
    Windows не подключает нативным консольным программам настоящий stdin:
    поток ввода сразу закрыт, input() мгновенно получает EOF — это причина
    мгновенного «Работа прервана» без единой строки в журнале (репорт
    2026-12-29: три запуска на сервере 82.208.122.150 упали с разу).
    Лучшее-усилие: psutil нет или цепочка не читается — считаем сессию
    обычной (ложное срабатывание хуже молчания только сообщением, а
    ложный «ноль» хуже тем, что скроет причину; при невозможности
    проверить честно считаем обычной консолью).
    """
    if not state.system.startswith('win'):
        return False
    try:
        import psutil
    except Exception:
        return False
    try:
        proc = psutil.Process()
        for _ in range(8):  # python -> vdl.exe -> powershell -> wsmprovhost
            proc = proc.parent()
            if proc is None:
                break
            name = (proc.name() or '').lower()
            if name in ('wsmprovhost.exe', 'winrshost.exe'):
                return True
    except Exception:
        pass
    return False


def _report_ps_remoting_notice():
    """
    Подсказка при запуске в удалённом сеансе PS (WinRM): терминальный режим
    включён автоматически, интерактивный ввод недоступен, правильный способ
    запуска — ссылка аргументом с -a. Отдельная функция — для теста текста.
    """
    print(Fore.YELLOW + "\nОбнаружен удалённый сеанс PowerShell (WinRM)." + Style.RESET_ALL)
    print("Интерактивный ввод в нём не передаётся консольным программам: stdin закрыт (EOF),")
    print("GUI-диалоги недоступны. Терминальный режим (-t) включён автоматически.")
    print("Ссылку вводить некуда — передайте её аргументом в автоматическом режиме:")
    print(Fore.CYAN + "  vdl <ссылка> -a" + Style.RESET_ALL)
    print("Полное меню выбора работает в локальной консоли или при подключении по SSH"
          + Style.RESET_ALL)


def _report_url_prompt_eof(exc):
    """
    Сообщение при EOF/ошибке stdin на запросе ссылки. Локально это Ctrl+D —
    обычный выход. В распознанном PS Remoting (WinRM) сюда не попадаем:
    сеанс определяется при старте и запрос ссылки не выполняется вовсе
    (см. _session_loop); это страховка для нераспознанного WinRM
    (например, без psutil) и для перенаправленного ввода.
    """
    log_debug(f"EOF на запросе ссылки (stdin закрыт): {type(exc).__name__}"
              + (f": {exc}" if str(exc) else ""))
    print("\nРабота прервана.")
    print("(stdin закрыт: Ctrl+D в терминале или перенаправленный ввод)")


def main():
    """
    Главная функция: запускает обработку, парсинг, скачивание.
    Весь пользовательский ввод и основной цикл работы.
    """

    # Жёсткое прерывание Ctrl+Break/Ctrl+\ из любой точки (задача 2026-12-26)
    _install_hard_exit()

    print(Fore.YELLOW + "Universal Video Downloader")

    args = parse_args()

    # --- Ключ --version: версия и режим запуска ---
    if getattr(args, 'version', False):
        mode_text = 'pip-установка' if RUN_MODE == 'pip' else 'legacy (запуск из исходников)'
        print(f"{APP_NAME} {app_version()} — режим: {mode_text}")
        return

    # --- Ключ --update/-u: самообновление скрипта (1.9.0). Самостоятельная
    # операция (как --settings): обновляет файлы/пакет и завершается —
    # запущенный процесс продолжает работать старым кодом, нужен перезапуск;
    # ссылка в той же команде не используется ---
    if getattr(args, 'update', False):
        from .updater import run_update
        run_update()
        return

    # --- Ключ --settings: интерактивный редактор настроек (оба режима;
    # унификация 1.1.0: дефолты в config.py, пользовательские правки - в
    # settings.json поверх) ---
    if getattr(args, 'settings', False):
        interactive_edit(verbose=bool(getattr(args, 'verbose', False)))
        # Редактор - самостоятельная операция: после него всегда выходим,
        # НЕ продолжая в режим загрузки (репорт 2026-12-23: слово settings
        # без тире argparse кладёт в позиционный url, и оно уходило дальше
        # как «ссылка из командной строки»; ссылка в той же команде тоже
        # игнорируется - настройки отдельная операция).
        return

    # --- Ключ --log/--logs: команды работы с журналом отладки (1.5.0).
    # Самостоятельная операция (как --settings): печатает результат и
    # завершается; если в той же команде задана ссылка - после команд
    # продолжится обычный сценарий загрузки ---
    if getattr(args, 'log_cmd', None) is not None:
        run_log_command(args.log_cmd, terminal=bool(getattr(args, 'terminal', False)))
        if not getattr(args, 'url', None):
            return

    # Строка режима: откуда запущен пакет и куда пишется журнал отладки
    # (репорт 2026-12-23: пользователь должен видеть путь журнала)
    mode_text = 'pip-установка' if RUN_MODE == 'pip' else 'legacy (запуск из исходников)'
    print(Fore.CYAN + f"Режим: {mode_text}, {APP_NAME} {app_version()}" + Style.RESET_ALL)

    # --- PS Remoting (репорт 2026-12-29): запуск в удалённом сеансе PowerShell
    # поверх WinRM (Enter-PSSession). Нативным консольным программам stdin там
    # не подключается — input() сразу получает EOF, GUI-диалоги не открываются.
    # Вопрос «перейти в терминальный режим?» не задаётся намеренно: при
    # сломанном вводе упал бы и сам вопрос (на сервере три запуска подряд
    # завершались мгновенным «Работа прервана»). Вместо вопроса терминальный
    # режим включается автоматически + печатается подсказка правильного
    # запуска. Определение стоит до всех интерактивных вопросов
    # (check_log_size_on_start и др.), чтобы подсказка была видна раньше них. ---
    state.PS_REMOTING = _detect_ps_remoting()
    if state.PS_REMOTING:
        if not state.USER_TERMINAL_MODE:
            state.USER_TERMINAL_MODE = True
            log_debug("PS Remoting: терминальный режим включён автоматически "
                      "(wsmprovhost/winrshost в цепочке родительских процессов)")
        _report_ps_remoting_notice()
        log_debug("PS Remoting: удалённый сеанс PowerShell (WinRM) — stdin закрыт, "
                  "интерактивный ввод недоступен")
        # Докачка (1.11.3): интерактивное меню здесь невозможно — предлагаем
        # ключ -r, который работает без stdin
        unfinished = journal.resumable()
        if unfinished:
            u = unfinished[0]
            print(Fore.YELLOW + f"Найдена незавершённая закачка: «{u.get('title') or u.get('output_name')}» "
                  f"(папка {u.get('output_path')})." + Style.RESET_ALL)
            print("Докачать её с прежними параметрами: " + Fore.CYAN + "vdl -r" + Style.RESET_ALL)
            log_debug("PS Remoting: подсказка о незавершённой закачке (vdl -r)")
    # Расширенный вывод (--verbose, 1.4.0): подсказки при работе и больше
    # служебной информации; см. также state.USER_VERBOSE ниже
    verbose = bool(getattr(args, 'verbose', False))
    state.USER_VERBOSE = verbose
    if verbose:
        print(Fore.CYAN + "Расширенный вывод (--verbose): подсказки включены" + Style.RESET_ALL)
        print(Fore.CYAN + f"Настройки: {SETTINGS_FILE} (vdl --settings)" + Style.RESET_ALL)
    if DEBUG or verbose:
        print(Fore.CYAN + f"Журнал отладки: {log_file_path().resolve()}" + Style.RESET_ALL)

    # Стартовая проверка размера журнала (1.5.0): файл больше лимита
    # LOG_MAX_SIZE МБ - предупреждение и выбор (d - удалить, r - переименовать,
    # Enter - оставить; в --auto - только предупреждение)
    check_log_size_on_start(auto=bool(getattr(args, 'auto', False)))

    # Уведомление об обновлениях rex.vdl/yt-dlp (только pip-режим и CHECK_VER=1;
    # сеть опрашивается раз в сутки, автообновления нет - см. deps.py)
    notify_pip_updates()

    # Проверка наличия ffmpeg
    ffmpeg_path = detect_ffmpeg_path()
    if not ffmpeg_path:
        print(
            "\nДля работы необходима утилита ffmpeg.\n"
            "Скачайте архив отсюда:\n"
            "  https://www.gyan.dev/ffmpeg/builds/\n"
            "или отсюда:\n"
            "  https://github.com/BtbN/FFmpeg-Builds/releases\n"
            "Извлеките из подпапки \\bin\\ ffmpeg.exe в папку рядом со скриптом\n"
            "или поместите ffmpeg в системный путь PATH.\n"
        )
        sys.exit(1)
    if verbose:
        print(Fore.CYAN + f"ffmpeg: {ffmpeg_path}" + Style.RESET_ALL)

    auto_mode = args.auto
    raw_url = args.url
    # Терминальный режим: все запросы в консоли, без GUI-диалогов
    # (удалённая консоль PowerShell, сервер без рабочего стола и т.п.).
    # PS Remoting выше мог уже включить его сам — ключ только подтверждает.
    if bool(getattr(args, 'terminal', False)):
        log_debug("Режим --terminal: диалоги отключены, все запросы в терминале")
    state.USER_TERMINAL_MODE = bool(getattr(args, 'terminal', False)) or state.USER_TERMINAL_MODE

    # Шапка сеанса в журнале отладки (1.7.0): версия, режим, окружение
    # и действующие настройки (репорт 2026-12-27 - пользователь просил
    # больше стартовой информации для отладки)
    _log_session_header(args, ffmpeg_path)

    # --- Ключ -r/--resume (1.11.3): докачать последнюю незавершённую закачку
    # с прежними параметрами. Самостоятельная операция (как --settings):
    # ссылка в той же команде не используется. Работает и в удалённом сеансе
    # PS (WinRM), где интерактивный выбор невозможен. ---
    if getattr(args, 'resume', False):
        try:
            resume.resume_latest(auto_mode)
        except CookieAuthFatalError as e:
            print("\n" + Fore.YELLOW + str(e) + Style.RESET_ALL + "\n")
            log_debug(f"CookieAuthFatalError: завершение с подсказкой:\n{e}")
        except (KeyboardInterrupt, EOFError):
            # Ctrl+C во время докачки -r (репорт 2027-01-01: вылетал питоновский
            # трейсбек) — чистое завершение; запись в журнале сохранена,
            # следующий запуск снова предложит докачку
            try:
                print("\n" + Fore.YELLOW + "Работа прервана." + Style.RESET_ALL)
                print(Fore.YELLOW + "Запись о закачке сохранена: «vdl -r» продолжит её при следующем запуске." + Style.RESET_ALL)
                log_debug("Докачка (-r): прервана пользователем, запись сохранена")
            except KeyboardInterrupt:
                pass
        _offer_open_outputs(auto_mode)
        return

    # --- Прерывания (задача 2026-12-26): Ctrl+C во время обработки — прервать
    # текущую операцию и вернуться к вводу ссылки; Ctrl+C/Ctrl+D на самом
    # запросе ссылки — выход («Работа прервана»). После Ctrl+C во время
    # обработки сеанс перезапускается этим внешним циклом. ---
    resume_offer_shown = False
    while True:
        try:
            if not resume_offer_shown:
                resume_offer_shown = True
                # Докачка незавершённых закачек (1.11.3): предложение до
                # первого запроса ссылки; только в интерактивном сеансе
                # (без --auto, без ссылки аргументом, не в PS Remoting —
                # там выше напечатана подсказка про vdl -r)
                if resume.offer_startup(args, auto_mode):
                    _offer_open_outputs(auto_mode)
                    break
            _session_loop(args, auto_mode, raw_url)
            failed_download = state.SESSION_FAILED_DOWNLOAD
            state.SESSION_FAILED_DOWNLOAD = False
            if failed_download and not auto_mode:
                # Фатальная ошибка скачивания (1.11.3): параметры сохранены
                # в журнале докачки — вместо выхода возвращаемся к вводу
                # ссылки (при следующем запуске будет предложена докачка)
                print(Fore.YELLOW + "\nПараметры недокачанного видео сохранены. Возврат к вводу ссылки: "
                      "r — продолжить докачку сейчас, или введите новую ссылку "
                      "(при следующем запуске докачка будет предложена автоматически)." + Style.RESET_ALL)
                log_debug("Ошибка скачивания: возврат к вводу ссылки (запись в журнале докачки)")
                raw_url = None
                continue
            # Успешное завершение сеанса — вопрос об открытии папки с
            # результатами (репорт 2026-12-27: в 1.6.0 вопрос стоял только
            # на выходе через Ctrl+C/Ctrl+D у запросе ссылки, а обычный
            # сценарий «скачал — сеанс завершился — выход» шёл мимо него:
            # _session_loop обрабатывает один URL и возвращается, обёртка
            # ниже молча выходила. Хук здесь ловит ВСЕ пути завершения:
            # и возврат после обработанной ссылки, и «Работа прервана».)
            _offer_open_outputs(auto_mode)
            break
        except CookieAuthFatalError as e:
            # Рабочих кук нет, авторизация обязательна: чистое завершение с
            # подсказкой вместо трейсбека в терминал (репорт 2026-12-27:
            # Python печатал стек вызовов поверх инструкции по кукам);
            # скачанное ранее по-прежнему предлагаем открыть
            print("\n" + Fore.YELLOW + str(e) + Style.RESET_ALL + "\n")
            log_debug(f"CookieAuthFatalError: завершение с подсказкой:\n{e}")
            _offer_open_outputs(auto_mode)
            break
        except (KeyboardInterrupt, EOFError):
            # Повторный Ctrl+C, пришедший пока печатается это сообщение, не
            # должен вылетать трейсбеком наверх (репорт 2027-01-01)
            try:
                print("\n" + Fore.YELLOW + "Прервано — возврат к вводу ссылки (Ctrl+C на запросе ссылки — выход)." + Style.RESET_ALL)
                log_debug("Прерывание Ctrl+C во время обработки: возврат к вводу ссылки")
            except KeyboardInterrupt:
                pass
            raw_url = None


def _note_completed_output():
    """
    Фиксирует успешно скачанное видео за сеанс (1.6.0): папка попадает
    в state.COMPLETED_OUTPUTS — по этому списку _offer_open_outputs
    при завершении работы предлагает открыть папку с результатами.
    """
    if state.USER_SELECTED_OUTPUT_PATH:
        state.COMPLETED_OUTPUTS.append(state.USER_SELECTED_OUTPUT_PATH)


def _offer_open_outputs(auto_mode=False):
    """
    Вопрос при завершении сеанса (1.6.0): открыть папку со скачанными
    видео (Enter/y/1 — открыть, любое другое — просто выйти). Задаётся
    только в интерактивном режиме: с --terminal (удалённая консоль) и
    в --auto (режим без вопросов) скрипт завершается сразу, как раньше.
    """
    if auto_mode or state.USER_TERMINAL_MODE or not state.COMPLETED_OUTPUTS:
        return
    folder = state.COMPLETED_OUTPUTS[-1]
    n = len(state.COMPLETED_OUTPUTS)
    tail = f" ({n} видео за сеанс)" if n > 1 else ""
    try:
        ans = input(
            Fore.CYAN
            + f"\nОткрыть папку со скачанным видео{tail}?\n{folder}\n"
            + "(Enter/y/1 — открыть, любое другое — выйти): "
            + Style.RESET_ALL
        ).strip().lower()
    except (KeyboardInterrupt, EOFError):
        return
    if ans in ('', 'y', 'yes', 'д', 'да', '1'):
        open_in_file_manager(folder)


def _log_session_header(args, ffmpeg_path):
    """
    Шапка сеанса в журнале отладки (1.7.0, репорт 2026-12-27): версия,
    режим установки, окружение и действующие настройки - чтобы по одному
    журналу было видно, какая сборка и с какими настройками его создала,
    без вопроса «а что у пользователя было запущено».
    """
    env_mode = (os.environ.get('VDL_MODE') or '').strip()
    mode_src = f", VDL_MODE={env_mode}" if env_mode else ""
    log_debug(f"Сеанс rex.vdl {app_version()}: режим "
              f"{'pip-установка' if RUN_MODE == 'pip' else 'legacy (запуск из исходников)'}{mode_src}")
    py = '{}.{}.{}'.format(*sys.version_info[:3])
    yt_dlp_ver = getattr(getattr(yt_dlp, 'version', None), '__version__', '?')
    log_debug(f"Окружение: Python {py}, {platform.system()} {platform.release()}, yt-dlp {yt_dlp_ver}")
    try:
        # find_js_runtime осознанно возвращает None и когда рантаймов нет, и
        # когда deno в PATH (yt-dlp находит его сам) - для журнала отдельный
        # обход (репорт 2026-12-27: шапка писала «не найден» при работающем deno)
        js_txt = js_runtime_description()
    except Exception:
        js_txt = 'не найден'
    log_debug(f"JS-рантайм: {js_txt}; ffmpeg: {ffmpeg_path}")
    log_debug(f"Ключи: auto={int(bool(args.auto))}, terminal={int(state.USER_TERMINAL_MODE)}, "
              f"verbose={int(state.USER_VERBOSE)}")
    # Действующие настройки: cfg._APPLIED - ключи, перекрытые settings.json
    # пользователя (apply_settings_file возвращает их при импорте config)
    user_keys = set(getattr(cfg, '_APPLIED', []) or [])
    parts = [f"{key}={getattr(cfg, key)!r}"
             + (' (пользователь)' if key in user_keys else ' (дефолт)')
             for key in cfg.EDITABLE_SETTINGS]
    log_debug("Настройки: " + '; '.join(parts))
    log_debug(f"Папка данных: {TECH_DIR}; файл настроек: {SETTINGS_FILE}"
              + (f" (пользовательских ключей: {len(user_keys)})" if user_keys
                 else " (нет пользовательских ключей)"))


def _session_loop(args, auto_mode, raw_url):
    """
    Один интерактивный сеанс: запрос ссылки у пользователя и полный цикл
    её обработки. Самостоятельно завершается по Ctrl+C/Ctrl+D на запросе
    ссылки («Работа прервана»); в PS Remoting (WinRM) без ссылки
    аргументом завершается тихо, без запроса (stdin закрыт — см.
    _detect_ps_remoting, репорт 2026-12-29). Ctrl+C во время обработки
    выкидывает KeyboardInterrupt наверх — обёртка в main() перезапускает
    сеанс со сбросом ссылки.
    """
    if state.USER_VERBOSE:
        print(Fore.CYAN + "Подсказка: YouTube, VK, Rutube, Vimeo, Facebook, Telegram и другие сайты yt-dlp; пустой ввод — переспросить; Ctrl+C — выход." + Style.RESET_ALL)
    while True:
        if not raw_url:
            if state.PS_REMOTING:
                # stdin в WinRM-сеансе закрыт всегда: input() упал бы
                # мгновенно с EOF, а пояснение после него лишь дублировало
                # стартовую подсказку (репорт 2026-12-29: между двумя
                # одинаковыми подсказками запрашивалась ссылка) — не
                # спрашиваем вовсе, сеанс завершается тихо
                log_debug("PS Remoting: ссылка не передана аргументом — интерактивный "
                          "запрос не выполняется (stdin закрыт), завершение")
                return
            try:
                # Мягкая подсказка (1.11.5, репорт 2027-01-01): пользователь
                # вернулся к вводу ссылки, а незавершённая закачка осталась
                # (прервал ради срочного другого видео / сбой докачки).
                # Однострочное напоминание + команда «r»: стартовое меню
                # показывается лишь один раз за сеанс и легко забывается
                if not auto_mode:
                    hint = resume.resumable_hint()
                    if hint:
                        print(Fore.YELLOW + f"Подсказка: {hint}." + Style.RESET_ALL)
                raw_url = input(Fore.CYAN + "Введите ссылку: " + Style.RESET_ALL).strip()
            except KeyboardInterrupt:
                # Прерывание на запросе ссылки = выход из скрипта. Повторные
                # Ctrl+C не должны прерывать САМ выход (репорт 2027-01-01:
                # серия нажатий гоняла цикл «Введите ссылку -> Работа прервана
                # -> Прервано — возврат» по кругу, скрипт не выходил): после
                # первого Ctrl+C глушим SIGINT до конца процесса — мы выходим
                try:
                    signal.signal(signal.SIGINT, signal.SIG_IGN)
                except (ValueError, OSError):
                    pass  # не главный поток и т.п. — выходим как получится
                print("\nРабота прервана.")
                log_debug("Выход: Ctrl+C на запросе ссылки")
                return
            except (EOFError, OSError) as e:
                # EOF на вводе ссылки: локально Ctrl+D или перенаправленный
                # ввод; нераспознанный WinRM-сеанс тоже попадает сюда —
                # печатаем причину, а не немое «Работа прервана»
                _report_url_prompt_eof(e)
                return
            if not raw_url:
                continue
            # --- Команда докачки на запросе ссылки (1.11.5): «r»/«resume»/
            # «докачка» — продолжить последнюю незавершённую закачку прямо
            # в сеансе, без перезапуска скрипта ---
            if raw_url.lower() in resume.RESUME_PROMPT_TOKENS:
                log_debug(f"Команда докачки на запросе ссылки: {raw_url!r}")
                token = raw_url.lower()
                raw_url = None   # команда отработана — дальше обычный запрос ссылки
                try:
                    resume.run_prompt_command(token, auto_mode)
                except CookieAuthFatalError as e:
                    # Куки обязательны и не получились: сообщаем с подсказкой,
                    # но сеанс не завершаем — пользователь может ввести другую
                    # ссылку (прерывать его работу было бы слишком жёстко)
                    print("\n" + Fore.YELLOW + str(e) + Style.RESET_ALL + "\n")
                    log_debug(f"CookieAuthFatalError при команде докачки r:\n{e}")
                continue
        else:
            print(Fore.CYAN + f"Ссылка получена из командной строки: {raw_url}" + Style.RESET_ALL)
        log_debug(f"Введена ссылка: {raw_url}")

        # --- Сохранение исходной ссылки в «Комментарий» файла (один вопрос за сеанс,
        # задаётся ПОСЛЕ ввода ссылки) ---
        if not auto_mode and state.USER_SAVE_SOURCE_URL is None:
            ans = input(Fore.CYAN + "Сохранять исходную ссылку в поле «Комментарий» файла? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
            state.USER_SAVE_SOURCE_URL = ans != "0"
            log_debug(f"Сохранение исходной ссылки в «Комментарий»: {state.USER_SAVE_SOURCE_URL}")
        elif auto_mode:
            state.USER_SAVE_SOURCE_URL = True

        platform, url = extract_platform_and_url(raw_url)
        log_debug(f"Определена платформа: {platform}, очищенный URL: {url}")

        # --- Единоразовая проверка куки и ссылки с повторными попытками ---
        # 1.11.6 (репорт 2027-01-01, сеанс 22:46): куки ищутся для ЛЮБОЙ
        # платформы, вплоть до generic - универсальным поиском по домену
        # ссылки (см. cookies.get_platform_cookies). Карта ниже осталась
        # только для канонических имён файлов известных платформ; сайтам
        # вне списка она не нужна (их файлы находятся по домену ссылки).
        canonical_cookie_map = {
            "youtube":  COOKIES_YT,
            "facebook": COOKIES_FB,
            "vimeo":    COOKIES_VI,
            "rutube":   COOKIES_RT,
            "vk":       COOKIES_VK,
            "telegram": COOKIES_TG,
        }
        cookie_file_to_use = None
        info = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                cookie_file_to_use = get_platform_cookies(
                    platform, url, canonical=canonical_cookie_map.get(platform))

                info = get_video_info(url, platform, cookie_file_to_use)
                # Куки для скачивания: если извлечение реально использовало
                # куки-файл - берем его; если прошло без кук, но файл был
                # проверен - сохраняем его на случай бот-чека при скачивании
                # (YouTube требует авторизацию и для самих скачиваний,
                # журнал 2026-12-21 20:12: инфо без кук прошло, скачивание - нет)
                cookie_file_to_use = info.get('__cookiefile__') or cookie_file_to_use
                break  # если успешно, выходим из цикла
            except CookieAuthFatalError as e:
                # Куки обязательны и не получились (в т.ч. для сайтов вне
                # списка платформ, 1.11.6): подсказка жёлтым, сеанс живёт -
                # как у команды r, без пугающего «Ошибка загрузки видео»
                print("\n" + Fore.YELLOW + str(e) + Style.RESET_ALL + "\n")
                log_debug(f"CookieAuthFatalError при вводе ссылки:\n{e}")
                raw_url = None
                break
            except DownloadError as e:
                err_text = str(e).lower()
                if "not a valid url" in err_text or "is not a valid url" in err_text:
                    print(Fore.RED + "Введена некорректная ссылка. Попробуйте снова." + Style.RESET_ALL)
                    raw_url = None
                    break
                elif ("cannot parse data" in err_text or
                    "extractorerror" in err_text or
                    "unsupported site" in err_text or
                    "unsupported url" in err_text):
                    fallback_download(url)
                    raw_url = None
                    break
                if "network" in err_text or "timeout" in err_text or "connection" in err_text or "http error" in err_text:
                    print(Fore.RED + f"Ошибка сети при получении информации о видео (попытка {attempt}/{MAX_RETRIES}). Проверьте интернет и попробуйте снова." + Style.RESET_ALL)
                    if attempt < MAX_RETRIES:
                        time.sleep(5)
                        continue
                    else:
                        raw_url = None
                        break
                print(Fore.RED + f"Ошибка загрузки видео: {e}" + Style.RESET_ALL)
                raw_url = None
                break
            except Exception as e:
                print(Fore.RED + f"Непредвидённая ошибка: {e}" + Style.RESET_ALL)
                log_debug(f"main: ошибка при проверке ссылки/куки: {e}\n{traceback.format_exc()}")
                raw_url = None
                break

        if not info:
            continue  # если не удалось получить info, запрашиваем ссылку заново

        # После успешной проверки raw_url больше не нужен
        raw_url = None
        break

    # --- ИНИЦИАЛИЗАЦИЯ переменных для предотвращения ошибок ---
    subs_to_integrate_langs = []
    integrate_subs = False
    keep_sub_files = True
    integrate_chapters = False
    keep_chapter_file = False
    chapter_filename = None
    current_processing_file = None
    desired_ext = None
    video_ext = ''
    audio_ext = ''
    video_codec = ''
    audio_codec = ''
    saved_list_path = None
    journal_rec = None

#    try:
    # platform и url уже определены выше!
    if platform == "youtube" and (is_youtube_channel_url(url) or is_youtube_playlists_url(url)):
        selected_video_ids = {}

        channel_url = url
        if is_youtube_playlists_url(url):
            channel_url = re.sub(r'/playlists/?$', '', url)
        print(Fore.YELLOW + "Получаем информацию по разделам канала..." + Style.RESET_ALL)
        info_channel = safe_get_video_info(channel_url, platform, cookie_file_to_use)
        channel_entries = info_channel.get('entries', [])
        sections = []
        for idx, entry in enumerate(channel_entries, 1):
            title = entry.get('title') or entry.get('id') or entry.get('url') or f"Раздел {idx}"
            sections.append((idx, title, entry))

        playlists_struct = []
        info_playlists = None
        section_playlists = []

        # --- Сперва плейлисты, если ссылка на /playlists ---
        if is_youtube_playlists_url(url):
            print(Fore.YELLOW + "\nОбнаружена ссылка на раздел плейлистов канала YouTube." + Style.RESET_ALL)
            playlists_url = get_youtube_playlists_url(channel_url)
            print(Fore.YELLOW + "Получаем информацию по плейлистам канала..." + Style.RESET_ALL)
            info_playlists = safe_get_video_info(playlists_url, platform, cookie_file_to_use)
            playlists_entries = info_playlists.get('entries', [])
            # Выводим список плейлистов
            playlist_infos = []
            for idx, pl in enumerate(playlists_entries, 1):
                pl_title = pl.get('title') or pl.get('id') or pl.get('url') or f"Плейлист {idx}"
                pl_url = pl.get('url') or pl.get('webpage_url')
                count = 0
                if pl_url:
                    try:
                        pl_info = safe_get_video_info(pl_url, platform, cookie_file_to_use)
                        count = len(pl_info.get('entries', []))
                    except Exception:
                        count = 0
                playlist_infos.append((idx, pl_title, count))
            print(Fore.MAGENTA + "\nПлейлисты канала:" + Style.RESET_ALL)
            for idx, pl_title, count in playlist_infos:
                print(f"{idx}: {pl_title} ({count} видео)")
            sel_pl = input(Fore.CYAN + "Введите номера плейлистов для скачивания (через пробел, запятую, диапазоны через тире; Enter — все): " + Style.RESET_ALL).strip()
            if not sel_pl:
                selected_playlists = playlists_entries
            else:
                selected_pl_indexes = parse_selection(sel_pl, len(playlists_entries))
                selected_playlists = [pl for idx, pl in enumerate(playlists_entries, 1) if idx in selected_pl_indexes]
            playlists_struct = collect_playlists(selected_playlists, platform, info_playlists.get('__cookiefile__') or cookie_file_to_use)

            # После выбора плейлистов спрашиваем про разделы
            answer = input(Fore.CYAN + "\nХотите также скачать видео из других разделов канала (Видео, Shorts и т.д.), которые не входят в плейлисты? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip()
            want_sections = (answer == "1")
            if want_sections:
                print(Fore.MAGENTA + "\nРазделы канала:" + Style.RESET_ALL)
                for idx, title, entry in sections:
                    count = len(entry.get('entries', [])) if entry.get('entries') else 0
                    print(f"{idx}: {title} ({count} видео)")
                sel = input(Fore.CYAN + "Введите номера разделов для скачивания (через запятую, Enter — все): " + Style.RESET_ALL).strip()
                if not sel:
                    selected_sections = [entry for _, _, entry in sections]
                else:
                    selected_indexes = [int(s) for s in re.split(r'[ ,;]+', sel) if s.strip().isdigit()]
                    selected_sections = [entry for idx, _, entry in sections if idx in selected_indexes]
                for idx, section in enumerate(selected_sections, 1):
                    title = section.get('title') or section.get('id') or section.get('url') or f"Раздел {idx}"
                    section_entries = section.get('entries', [])
                    section_playlists.append({
                        "title": title,
                        "videos": section_entries,
                        "sub_playlists": []
                    })
        else:
            # Ссылка на канал, сперва разделы
            print(Fore.YELLOW + "\nОбнаружена ссылка на канал YouTube." + Style.RESET_ALL)
            print(Fore.MAGENTA + "\nРазделы канала:" + Style.RESET_ALL)
            for idx, title, entry in sections:
                count = len(entry.get('entries', [])) if entry.get('entries') else 0
                print(f"{idx}: {title} ({count} видео)")
            sel = input(Fore.CYAN + "Введите номера разделов для скачивания (через запятую, Enter — все): " + Style.RESET_ALL).strip()
            if not sel:
                selected_sections = [entry for _, _, entry in sections]
            else:
                selected_indexes = [int(s) for s in re.split(r'[ ,;]+', sel) if s.strip().isdigit()]
                selected_sections = [entry for idx, _, entry in sections if idx in selected_indexes]
            for idx, section in enumerate(selected_sections, 1):
                title = section.get('title') or section.get('id') or section.get('url') or f"Раздел {idx}"
                section_entries = section.get('entries', [])
                section_playlists.append({
                    "title": title,
                    "videos": section_entries,
                    "sub_playlists": []
                })
            # После выбора разделов спрашиваем про плейлисты
            answer = input(Fore.CYAN + "\nХотите также скачать видео из плейлистов этого канала? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
            want_playlists = (answer != "0")
            if want_playlists:
                playlists_url = get_youtube_playlists_url(channel_url)
                print(Fore.YELLOW + "Получаем информацию по плейлистам канала..." + Style.RESET_ALL)
                info_playlists = safe_get_video_info(playlists_url, platform, cookie_file_to_use)
                playlists_entries = info_playlists.get('entries', [])
                playlist_infos = []
                for idx, pl in enumerate(playlists_entries, 1):
                    pl_title = pl.get('title') or pl.get('id') or pl.get('url') or f"Плейлист {idx}"
                    pl_url = pl.get('url') or pl.get('webpage_url')
                    count = 0
                    if pl_url:
                        try:
                            pl_info = safe_get_video_info(pl_url, platform, cookie_file_to_use)
                            count = len(pl_info.get('entries', []))
                        except Exception:
                            count = 0
                    playlist_infos.append((idx, pl_title, count))
                print(Fore.MAGENTA + "\nПлейлисты канала:" + Style.RESET_ALL)
                for idx, pl_title, count in playlist_infos:
                    print(f"{idx}: {pl_title} ({count} видео)")
                sel_pl = input(Fore.CYAN + "Введите номера плейлистов для скачивания (через пробел, запятую, диапазоны через тире; Enter — все): " + Style.RESET_ALL).strip()
                if not sel_pl:
                    selected_playlists = playlists_entries
                else:
                    selected_pl_indexes = parse_selection(sel_pl, len(playlists_entries))
                    selected_playlists = [pl for idx, pl in enumerate(playlists_entries, 1) if idx in selected_pl_indexes]
                playlists_struct = collect_playlists(selected_playlists, platform, info_playlists.get('__cookiefile__') or cookie_file_to_use)

        # Собираем задачи
        all_tasks = []
        output_path = select_output_folder(auto_mode=False)
        if section_playlists:
            all_tasks += collect_user_choices_for_playlists(
                section_playlists, output_path, auto_mode, platform, args, info_channel.get('__cookiefile__') or cookie_file_to_use, selected_video_ids=selected_video_ids
            )
        if playlists_struct:
            all_tasks += collect_user_choices_for_playlists(
                playlists_struct, output_path, auto_mode, platform, args, info_playlists.get('__cookiefile__') or cookie_file_to_use, selected_video_ids=selected_video_ids
            )
        if all_tasks:
            print(Fore.YELLOW + "\nВсе параметры выбраны. Начинается скачивание всех выбранных видео..." + Style.RESET_ALL)
            download_tasks(all_tasks)
            print(Fore.CYAN + "\nВсе выбранные видео обработаны." + Style.RESET_ALL)
        else:
            print(Fore.YELLOW + "Нет выбранных видео для скачивания." + Style.RESET_ALL)
        return

    info = safe_get_video_info(url, platform, cookie_file_to_use)
    cookie_file_to_use = info.get('__cookiefile__') or cookie_file_to_use

    # --- Обработка плейлиста ---
    if info.get('_type') == 'playlist' or 'entries' in info:
        entries = info.get('entries', [])
        log_debug(f"main: entries (type={type(entries)}, len={len(entries) if hasattr(entries, '__len__') else 'N/A'}): {str(entries)[:500]}")
        # --- Строим структуру плейлистов ---
        print(Fore.YELLOW + "\nАнализируем структуру канала/плейлиста, ищем вложенные плейлисты..." + Style.RESET_ALL)
        playlists_struct = collect_playlists(info.get('entries', []), platform, cookie_file_to_use)
        log_debug(f"main: playlists_struct (type={type(playlists_struct)}, len={len(playlists_struct) if hasattr(playlists_struct, '__len__') else 'N/A'}): {str(playlists_struct)[:500]}")

        if playlists_struct and all(
            pl.get("videos") == [] and pl.get("sub_playlists") == [] and pl.get("url")
            for pl in playlists_struct
        ):
            log_debug("main: Ветка — только плейлисты верхнего уровня (страница /playlists)")
            print(Fore.YELLOW + "\nОбнаружены плейлисты канала! Будет произведён обход по каждому из них." + Style.RESET_ALL)
            output_path = select_output_folder(auto_mode=False)
            state.USER_SELECTED_OUTPUT_PATH = output_path
            print(Fore.YELLOW + "\nНайдены плейлисты:" + Style.RESET_ALL)
            print_playlists_tree(playlists_struct)
            tasks = collect_user_choices_for_playlists(playlists_struct, output_path, auto_mode, platform, args, cookie_file_to_use, selected_video_ids={})
            print(Fore.YELLOW + "\nВсе параметры выбраны. Начинается скачивание всех выбранных видео..." + Style.RESET_ALL)
            download_tasks(tasks)
            print(Fore.CYAN + "\nВсе выбранные видео из всех плейлистов обработаны." + Style.RESET_ALL)
            return

        if not has_nested_playlists(playlists_struct) and len(playlists_struct) == 1:
            log_debug("main: Ветка — один плейлист, без вложенных")
            pl = playlists_struct[0]
            # Обычный режим, когда videos — это видео
            all_videos = []
            for pl in playlists_struct:
                all_videos.extend(pl["videos"])
            log_debug(f"main: all_videos (len={len(all_videos)}): {str(all_videos)[:500]}")
            print(Fore.YELLOW + f"\nВсего найдено видео: {len(all_videos)}" + Style.RESET_ALL)
            if not all_videos:
                print(Fore.RED + "В канале не найдено ни одного видео." + Style.RESET_ALL)
                return
            playlist_title = info.get('title') or "playlist"
            saved_list_path = print_playlist_paginated(all_videos, page_size=PAGE_SIZE, timeout=PAGE_TIMEOUT, playlist_title=playlist_title)
        else:
            # Есть вложенные плейлисты
            log_debug("main: Ветка — есть вложенные плейлисты")
            log_debug(f"main: playlists_struct (подробно): {str(playlists_struct)[:1000]}")
            print(Fore.YELLOW + "\nОбнаружены вложенные плейлисты! Будет произведён обход по каждому из них." + Style.RESET_ALL)
            output_path = select_output_folder(auto_mode=False)
            state.USER_SELECTED_OUTPUT_PATH = output_path

            # Выводим список всех плейлистов с количеством видео
            print(Fore.YELLOW + "\nНайдены вложенные плейлисты:" + Style.RESET_ALL)

            print_playlists_tree(playlists_struct)

            # process_playlists(playlists_struct, output_path, auto_mode, platform, args, cookie_file_to_use)
            # --- Сначала собираем все задачи, потом скачиваем ---
            tasks = collect_user_choices_for_playlists(playlists_struct, output_path, auto_mode, platform, args, cookie_file_to_use, selected_video_ids={})
            print(Fore.YELLOW + "\nВсе параметры выбраны. Начинается скачивание всех выбранных видео..." + Style.RESET_ALL)
            download_tasks(tasks)
            print(Fore.CYAN + "\nВсе выбранные видео из всех плейлистов обработаны." + Style.RESET_ALL)
            return
        # --- Спрашиваем про добавление индекса к имени файла ---
        add_index_prefix = True
        answer = input(Fore.CYAN + "\nДобавлять номер видео в начале имени файла? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
        if answer == "0":
            add_index_prefix = False
        log_debug(f"add_index_prefix = {add_index_prefix}")

        print(Fore.CYAN + "\nВведите номера видео для скачивания (через запятую, пробелы, диапазоны через тире).\nEnter или 0 — скачать все:" + Style.RESET_ALL)
        sel = input(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL)
        selected_indexes = parse_selection(sel, len(entries))
        selected_indexes = sorted(selected_indexes)  # всегда список, чтобы можно было обращаться по индексу
        if not selected_indexes:
            print(Fore.YELLOW + "Не выбрано ни одного видео. Завершение." + Style.RESET_ALL)
            return
        print(Fore.GREEN + f"Будут скачаны видео: {', '.join(str(i) for i in selected_indexes)}" + Style.RESET_ALL)
        log_debug(f"Выбраны номера видео для скачивания: {selected_indexes}")

        cmdline_auto_mode = auto_mode  # сохраняем, что было в аргументах
        if not cmdline_auto_mode:
            user_auto = input(Fore.CYAN + "\nВыбрать параметры вручную для каждого видео? (1 — вручную, 0 — автоматически, Enter = 0): " + Style.RESET_ALL).strip()
            auto_mode = False if user_auto == '1' else True
        # если был --auto, auto_mode уже True и не спрашиваем пользователя

        # --- Если автоматический режим, запрашиваем параметры только для первого видео ---
        if auto_mode:
            first_idx = selected_indexes[0]
            entry = entries[first_idx - 1]
            entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
            if not entry_url:
                print(Fore.RED + "Не удалось получить ссылку для первого видео. Прерывание." + Style.RESET_ALL)
                log_debug(f"Нет ссылки для первого видео {first_idx}")
                return
            print(Fore.YELLOW + f"\n=== Видео {first_idx} из плейлиста (выбор параметров) ===" + Style.RESET_ALL)
            entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
            cookie_file_to_use = entry_info.get('__cookiefile__') or cookie_file_to_use
            chapters = entry_info.get("chapters")
            has_chapters = isinstance(chapters, list) and len(chapters) > 0
            # ВАЖНО: auto_mode=False для первого видео!
            video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(entry_info['formats'], auto_mode=False, bestvideo=args.bestvideo, bestaudio=args.bestaudio)                
            state.USER_SELECTED_VIDEO_CODEC = video_codec
            state.USER_SELECTED_AUDIO_CODEC = audio_codec
            if video_id == "bestvideo+bestaudio/best":
                quality_map = {
                    "0": ("bestvideo+bestaudio/best", "Максимальное"),
                    "1": ("bestvideo[height<=1080]+bestaudio/best", "≤ 1080p"),
                    "2": ("bestvideo[height<=720]+bestaudio/best",  "≤ 720p"),
                    "3": ("bestvideo[height<=480]+bestaudio/best",  "≤ 480p"),
                    "4": ("bestvideo[height<=360]+bestaudio/best",  "≤ 360p"),
                }
                print(Fore.CYAN + "\nВыберите желаемое качество DASH/HLS:" + Style.RESET_ALL)
                for key, (_, label) in quality_map.items():
                    print(f"{key}: {label}")
                choice = input(Fore.CYAN + "Номер (Enter = 0): " + Style.RESET_ALL).strip() or "0"
                selected = quality_map.get(choice, quality_map["0"])
                video_id = selected[0]
                log_debug(f"Пользователь выбрал профиль DASH: {video_id}")
            subtitle_download_options = ask_and_select_subtitles(entry_info, auto_mode=False)
            save_chapter_file = False
            integrate_chapters = False
            keep_chapter_file = False
            chapter_filename = None
            state.USER_INTEGRATE_CHAPTERS = integrate_chapters
            state.USER_KEEP_CHAPTER_FILE = keep_chapter_file
            state.USER_SELECTED_CHAPTER_FILENAME = chapter_filename
            if has_chapters:
                ask_chaps = input(Fore.CYAN + "Видео содержит главы. Сохранить главы в файл? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
                save_chapter_file = ask_chaps != "0"
                log_debug(f"Пользователь выбрал сохранить главы: {save_chapter_file}")
            output_path = select_output_folder(auto_mode=False)
            state.USER_SELECTED_OUTPUT_PATH = output_path
            if saved_list_path and Path(saved_list_path).is_file():
                try:
                    dest_path = Path(output_path) / Path(saved_list_path).name
                    Path(saved_list_path).replace(dest_path)
                    print(Fore.GREEN + f"Список видео перемещён в папку сохранения: {dest_path}" + Style.RESET_ALL)
                except Exception as e:
                    print(Fore.RED + f"Не удалось переместить файл списка: {e}" + Style.RESET_ALL)
            output_format = ask_output_format(
                desired_ext,
                auto_mode=False,
                subtitle_options=subtitle_download_options,
                has_chapters=has_chapters
            )
            state.USER_SELECTED_OUTPUT_FORMAT = output_format
            integrate_subs = False
            keep_sub_files = True
            subs_to_integrate_langs = []
            state.USER_SELECTED_SUB_LANGS = subs_to_integrate_langs.copy()
            state.USER_SELECTED_SUB_FORMAT = subtitle_download_options.get('subtitlesformat') if subtitle_download_options else None
            state.USER_INTEGRATE_SUBS = integrate_subs
            state.USER_KEEP_SUB_FILES = keep_sub_files
            if output_format.lower() == 'mkv' and subtitle_download_options and subtitle_download_options.get('subtitleslangs'):
                available_langs = subtitle_download_options['subtitleslangs']
                print(Fore.CYAN + "\nКакие субтитры интегрировать в итоговый MKV?"
                        "\n  Введите номера или коды языков (через запятую или пробел)."
                        "\n  Enter, 0 или all — интегрировать ВСЕ."
                        "\n  «-» (минус) — не интегрировать ничего." + Style.RESET_ALL)
                for sidx, lang in enumerate(available_langs, 1):
                    print(f"{sidx}: {lang}")
                sel = input(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL).strip()
                if sel in ("", "0", "all"):
                    integrate_subs = True
                    subs_to_integrate_langs = available_langs.copy()
                elif sel == "-":
                    integrate_subs = False
                else:
                    parts = [s.strip() for s in re.split(r"[\s,]+", sel) if s.strip()]
                    for p in parts:
                        if p.isdigit() and 1 <= int(p) <= len(available_langs):
                            subs_to_integrate_langs.append(available_langs[int(p) - 1])
                        elif p in available_langs:
                            subs_to_integrate_langs.append(p)
                    subs_to_integrate_langs = sorted(set(subs_to_integrate_langs))
                    integrate_subs = bool(subs_to_integrate_langs)
                log_debug(f"Выбраны языки для интеграции: {subs_to_integrate_langs}")
                if integrate_subs:
                    keep_input = input(Fore.CYAN + "Сохранять субтитры отдельными файлами? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
                    keep_sub_files = (keep_input != "0")
                    log_debug(f"keep_sub_files = {keep_sub_files}")
            log_debug(f"Интеграция субтитров: {integrate_subs}, языки: {subs_to_integrate_langs}, keep files: {keep_sub_files}")
            if output_format.lower() == 'mkv' and has_chapters:
                chaps = input(Fore.CYAN + "Интегрировать главы в MKV? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
                integrate_chapters = chaps != "0"
                log_debug(f"Интеграция глав: {integrate_chapters}")
                if integrate_chapters:
                    keep = input(Fore.CYAN + "Сохранять файл с главами отдельно? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip()
                    keep_chapter_file = keep == "1"
                    log_debug(f"Сохраняем ли файл глав отдельно: {keep_chapter_file}")
            default_title = entry_info.get('title', f'video_{first_idx}')
            safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
            if add_index_prefix:
                safe_title = f"{first_idx:02d} {safe_title}"
            log_debug(f"Оригинальное название видео: '{default_title}', Безопасное название: '{safe_title}'")
            output_name = ask_output_filename(safe_title, output_path, output_format, auto_mode=False)
            state.USER_SELECTED_OUTPUT_NAME = output_name
            log_debug(f"Финальное имя файла, выбранное пользователем: '{output_name}'")
            if (save_chapter_file or integrate_chapters) and has_chapters:
                chapter_filename = Path(output_path) / f"{output_name}.ffmeta"
                save_chapters_to_file(chapters, str(chapter_filename))
            log_debug(f"subtitle_options переданы: {subtitle_download_options}")
            try:
                downloaded_file = download_video(
                    entry_url, video_id, audio_id, output_path, output_name, output_format,
                    platform, cookie_file_to_use, subtitle_options=subtitle_download_options,
                    comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
                )
            except DownloadError as e:
                # Fatal-ошибка авторизации — гейт сеанса/IP: дальше всех
                # соседних видео ждёт то же, не глотаем (как в плейлистах).
                if isinstance(e, CookieAuthFatalError):
                    raise
                log_debug(f"download_video упал (одиночное видео): {e}")
                print(Fore.RED + f"Ошибка при скачивании видео {first_idx}: {str(e)[:300]}" + Style.RESET_ALL)
                downloaded_file = None
            if downloaded_file:
                print(Fore.GREEN + f"Видео {first_idx} успешно скачано: {downloaded_file}" + Style.RESET_ALL)
                _note_completed_output()
            else:
                print(Fore.RED + f"Ошибка при скачивании видео {first_idx}." + Style.RESET_ALL)

            if output_format.lower() == 'mkv' and (integrate_subs or integrate_chapters):
                if downloaded_file and Path(downloaded_file).is_file():
                    mux_mkv_with_subs_and_chapters(
                        downloaded_file, output_name, output_path,
                        subs_to_integrate_langs, subtitle_download_options,
                        integrate_subs, keep_sub_files,
                        integrate_chapters, keep_chapter_file, chapter_filename,
                        comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
                    )
                else:
                    print(Fore.RED + "Ошибка: итоговый файл для интеграции не найден." + Style.RESET_ALL)
                    log_debug("Ошибка: итоговый файл для интеграции не найден.")
            # --- Для остальных видео применяем те же параметры ---
            for idx in selected_indexes[1:]:
                entry = entries[idx - 1]
                entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                if not entry_url:
                    print(Fore.RED + f"Не удалось получить ссылку для видео {idx}. Пропуск." + Style.RESET_ALL)
                    log_debug(f"Нет ссылки для видео {idx}")
                    continue
                print(Fore.YELLOW + f"\n=== Видео {idx} из плейлиста (автоматический режим) ===" + Style.RESET_ALL)
                try:
                    entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                    cookie_file_to_use = entry_info.get('__cookiefile__') or cookie_file_to_use
                    chapters = entry_info.get("chapters")
                    has_chapters = isinstance(chapters, list) and len(chapters) > 0
                    video_fmt_auto = find_by_format_id(entry_info['formats'], video_id, is_video=True)
                    audio_fmt_auto = find_by_format_id(entry_info['formats'], audio_id, is_video=False) if audio_id else None

                    if not video_fmt_auto:
                        video_fmt_auto = find_best_video(entry_info['formats'], video_ext)
                    if audio_id and not audio_fmt_auto:
                        audio_fmt_auto = find_best_audio(entry_info['formats'], audio_ext)
                        video_id_auto = video_fmt_auto.get('format_id') if video_fmt_auto else None
                    video_id_auto = video_fmt_auto.get('format_id') if video_fmt_auto else None
                    audio_id_auto = audio_fmt_auto.get('format_id') if audio_fmt_auto else None
                    # ---
                    default_title = entry_info.get('title', f'video_{idx}')
                    safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
                    if add_index_prefix:
                        safe_title = f"{idx:02d} {safe_title}"
                    log_debug(f"Оригинальное название видео: '{default_title}', Безопасное название: '{safe_title}'")
                    output_name = get_unique_filename(safe_title, output_path, output_format)
                    log_debug(f"Финальное имя файла (автоматически): '{output_name}' (автоматический режим)")
                    if (save_chapter_file or integrate_chapters) and has_chapters:
                        chapter_filename = Path(output_path) / f"{output_name}.ffmeta"
                        save_chapters_to_file(chapters, str(chapter_filename))
                    log_debug(f"subtitle_options переданы: {subtitle_download_options}")
                    downloaded_file = download_video(
                        entry_url, video_id_auto, audio_id_auto, output_path, output_name, output_format,
                        platform, cookie_file_to_use, subtitle_options=subtitle_download_options,
                        comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
                    )
                    if downloaded_file:
                        print(Fore.GREEN + f"Видео {idx} успешно скачано: {downloaded_file}" + Style.RESET_ALL)
                        _note_completed_output()
                    else:
                        print(Fore.RED + f"Ошибка при скачивании видео {idx}." + Style.RESET_ALL)

                    if output_format.lower() == 'mkv' and (integrate_subs or integrate_chapters):
                        if downloaded_file and Path(downloaded_file).is_file():
                            mux_mkv_with_subs_and_chapters(
                                downloaded_file, output_name, output_path,
                                subs_to_integrate_langs, subtitle_download_options,
                                integrate_subs, keep_sub_files,
                                integrate_chapters, keep_chapter_file, chapter_filename
                            )
                        else:
                            print(Fore.RED + "Ошибка: итоговый файл для интеграции не найден." + Style.RESET_ALL)
                            log_debug("Ошибка: итоговый файл для интеграции не найден.")

                except KeyboardInterrupt:
                    print(Fore.YELLOW + "\nЗагрузка прервана пользователем." + Style.RESET_ALL)
                    log_debug("Загрузка прервана пользователем (KeyboardInterrupt) в плейлисте.")
                    return
                except DownloadError as e:
                    if isinstance(e, CookieAuthFatalError):
                        # Бот-чек/просроченные куки - гейт сессии/IP: все
                        # остальные видео упадут так же. Останавливаем пакет
                        # с подсказкой вместо перебора (репорт 2026-12-21).
                        print(f"\n{Fore.RED}{e}{Style.RESET_ALL}")
                        print(Fore.YELLOW + "Обработка плейлиста остановлена: без рабочих кук оставшиеся видео тоже не скачаются." + Style.RESET_ALL)
                        log_debug(f"Обработка плейлиста остановлена (CookieAuthFatalError) на видео {idx}")
                        return
                    if is_video_unavailable_error(e):
                        print(Fore.YELLOW + f"Видео {idx} ещё недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                        log_debug(f"Видео {idx} недоступно: {e}")
                        continue
                    else:
                        print(f"\n{Fore.RED}Ошибка загрузки видео {idx}: {e}{Style.RESET_ALL}")
                        log_debug(f"Ошибка загрузки видео {idx}: {e}")
                        continue
                except Exception as e:
                    print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
                    log_debug(f"Ошибка при скачивании видео {idx}: {e}\n{traceback.format_exc()}")
            print(Fore.CYAN + "\nВсе выбранные видео из плейлиста обработаны." + Style.RESET_ALL)
            return  # После плейлиста завершаем выполнение
        else:
            # --- Ручной режим: для каждого видео параметры запрашиваются отдельно ---
            for idx in selected_indexes:
                entry = entries[idx - 1]
                entry_url = entry.get('url') or entry.get('webpage_url') or entry.get('id')
                if not entry_url:
                    print(Fore.RED + f"Не удалось получить ссылку для видео {idx}. Пропуск." + Style.RESET_ALL)
                    log_debug(f"Нет ссылки для видео {idx}")
                    continue
                print(Fore.YELLOW + f"\n=== Видео {idx} из плейлиста ===" + Style.RESET_ALL)
                try:
                    try:
                        entry_info = safe_get_video_info(entry_url, platform, cookie_file_to_use)
                        cookie_file_to_use = entry_info.get('__cookiefile__') or cookie_file_to_use
                        chapters = entry_info.get("chapters")
                        has_chapters = isinstance(chapters, list) and len(chapters) > 0
                    except DownloadError as e:
                        if isinstance(e, CookieAuthFatalError):
                            # Бот-чек/просроченные куки - гейт сессии/IP:
                            # останавливаем пакет с подсказкой, а не перебираем.
                            print(f"\n{Fore.RED}{e}{Style.RESET_ALL}")
                            print(Fore.YELLOW + "Обработка плейлиста остановлена: без рабочих кук оставшиеся видео тоже не скачаются." + Style.RESET_ALL)
                            log_debug(f"Обработка плейлиста остановлена (CookieAuthFatalError) на видео {idx}")
                            return
                        if is_video_unavailable_error(e):
                            print(Fore.YELLOW + f"Видео {idx} ещё недоступно (премьера/скрыто/удалено). Пропуск." + Style.RESET_ALL)
                            log_debug(f"Видео {idx} недоступно: {e}")
                            continue
                        else:
                            print(f"\n{Fore.RED}Ошибка загрузки видео {idx}: {e}{Style.RESET_ALL}")
                            log_debug(f"Ошибка загрузки видео {idx}: {e}")
                            continue
                    except Exception as e:
                        print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
                        log_debug(f"Ошибка при скачивании видео {idx}: {e}\n{traceback.format_exc()}")
                        continue
                    video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(entry_info['formats'])
                    state.USER_SELECTED_VIDEO_CODEC = video_codec
                    state.USER_SELECTED_AUDIO_CODEC = audio_codec
                    if video_id == "bestvideo+bestaudio/best":
                        quality_map = {
                            "0": ("bestvideo+bestaudio/best", "Максимальное"),
                            "1": ("bestvideo[height<=1080]+bestaudio/best", "≤ 1080p"),
                            "2": ("bestvideo[height<=720]+bestaudio/best",  "≤ 720p"),
                            "3": ("bestvideo[height<=480]+bestaudio/best",  "≤ 480p"),
                            "4": ("bestvideo[height<=360]+bestaudio/best",  "≤ 360p"),
                        }
                        print(Fore.CYAN + "\nВыберите желаемое качество DASH/HLS:" + Style.RESET_ALL)
                        for key, (_, label) in quality_map.items():
                            print(f"{key}: {label}")
                        choice = input(Fore.CYAN + "Номер (Enter = 0): " + Style.RESET_ALL).strip() or "0"
                        selected = quality_map.get(choice, quality_map["0"])
                        video_id = selected[0]
                        log_debug(f"Пользователь выбрал профиль DASH: {video_id}")
                    subtitle_download_options = ask_and_select_subtitles(entry_info)
                    save_chapter_file = False
                    integrate_chapters = False
                    keep_chapter_file = False
                    chapter_filename = None
                    state.USER_INTEGRATE_CHAPTERS = integrate_chapters
                    state.USER_KEEP_CHAPTER_FILE = keep_chapter_file
                    state.USER_SELECTED_CHAPTER_FILENAME = chapter_filename
                    if has_chapters:
                        ask_chaps = input(Fore.CYAN + "Видео содержит главы. Сохранить главы в файл? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
                        save_chapter_file = ask_chaps != "0"
                        log_debug(f"Пользователь выбрал сохранить главы: {save_chapter_file}")
                    output_path = select_output_folder()
                    state.USER_SELECTED_OUTPUT_PATH = output_path
                    if saved_list_path and Path(saved_list_path).is_file():
                        try:
                            dest_path = Path(output_path) / Path(saved_list_path).name
                            Path(saved_list_path).replace(dest_path)
                            print(Fore.GREEN + f"Список видео перемещён в папку сохранения: {dest_path}" + Style.RESET_ALL)
                        except Exception as e:
                            print(Fore.RED + f"Не удалось переместить файл списка: {e}" + Style.RESET_ALL)
                    output_format = ask_output_format(
                        desired_ext,
                        auto_mode=False,
                        subtitle_options=subtitle_download_options,
                        has_chapters=has_chapters
                    )
                    state.USER_SELECTED_OUTPUT_FORMAT = output_format
                    integrate_subs = False
                    keep_sub_files = True
                    subs_to_integrate_langs = []
                    state.USER_SELECTED_SUB_LANGS = subs_to_integrate_langs.copy()
                    state.USER_SELECTED_SUB_FORMAT = subtitle_download_options.get('subtitlesformat') if subtitle_download_options else None
                    state.USER_INTEGRATE_SUBS = integrate_subs
                    state.USER_KEEP_SUB_FILES = keep_sub_files
                    if output_format.lower() == 'mkv' and subtitle_download_options and subtitle_download_options.get('subtitleslangs'):
                        available_langs = subtitle_download_options['subtitleslangs']
                        print(Fore.CYAN + "\nКакие субтитры интегрировать в итоговый MKV?"
                            "\n  Введите номера или коды языков (через запятую или пробел)."
                            "\n  Enter, 0 или all — интегрировать ВСЕ."
                            "\n  «-» (минус) — не интегрировать ничего." + Style.RESET_ALL)
                        for sidx, lang in enumerate(available_langs, 1):
                            print(f"{sidx}: {lang}")
                        sel = input(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL).strip()
                        if sel in ("", "0", "all"):
                            subs_to_integrate_langs = available_langs.copy()
                            integrate_subs = True
                        elif sel == "-":
                            integrate_subs = False
                        else:
                            parts = [s.strip() for s in re.split(r"[\s,]+", sel) if s.strip()]
                            for p in parts:
                                if p.isdigit() and 1 <= int(p) <= len(available_langs):
                                    subs_to_integrate_langs.append(available_langs[int(p) - 1])
                                elif p in available_langs:
                                    subs_to_integrate_langs.append(p)
                            subs_to_integrate_langs = sorted(set(subs_to_integrate_langs))
                            integrate_subs = bool(subs_to_integrate_langs)
                        log_debug(f"Выбраны языки для интеграции: {subs_to_integrate_langs}")
                        if integrate_subs:
                            keep_input = input(Fore.CYAN + "Сохранять субтитры отдельными файлами? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
                            keep_sub_files = (keep_input != "0")
                            log_debug(f"keep_sub_files = {keep_sub_files}")
                    log_debug(f"Интеграция субтитров: {integrate_subs}, языки: {subs_to_integrate_langs}, keep files: {keep_sub_files}")
                    if output_format.lower() == 'mkv' and has_chapters:
                        chaps = input(Fore.CYAN + "Интегрировать главы в MKV? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
                        integrate_chapters = chaps != "0"
                        log_debug(f"Интеграция глав: {integrate_chapters}")
                        if integrate_chapters:
                            keep = input(Fore.CYAN + "Сохранять файл с главами отдельно? (1 — да, 0 — нет, Enter = 0): " + Style.RESET_ALL).strip()
                            keep_chapter_file = keep == "1"
                            log_debug(f"Сохраняем ли файл глав отдельно: {keep_chapter_file}")
                    default_title = entry_info.get('title', f'video_{idx}')
                    safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
                    if add_index_prefix:
                        safe_title = f"{idx:02d} {safe_title}"
                    log_debug(f"Оригинальное название видео: '{default_title}', Безопасное название: '{safe_title}'")
                    # --- Автоматический подбор имени файла, если файл уже существует ---
                    output_name = get_unique_filename(safe_title, output_path, output_format)
                    log_debug(f"Финальное имя файла (автоматически): '{output_name}'")
                    if (save_chapter_file or integrate_chapters) and has_chapters:
                        chapter_filename = Path(output_path) / f"{output_name}.ffmeta"
                        save_chapters_to_file(chapters, str(chapter_filename))
                    log_debug(f"subtitle_options переданы: {subtitle_download_options}")
                    downloaded_file = download_video(
                        entry_url, video_id, audio_id, output_path, output_name, output_format,
                        platform, cookie_file_to_use, subtitle_options=subtitle_download_options,
                        comment_url=entry_url if state.USER_SAVE_SOURCE_URL else None
                    )
                    if downloaded_file:
                        print(Fore.GREEN + f"Видео {idx} успешно скачано: {downloaded_file}" + Style.RESET_ALL)
                        _note_completed_output()
                    else:
                        print(Fore.RED + f"Ошибка при скачивании видео {idx}." + Style.RESET_ALL)

                    if output_format.lower() == 'mkv' and (integrate_subs or integrate_chapters):
                        if downloaded_file and Path(downloaded_file).is_file():
                            mux_mkv_with_subs_and_chapters(
                                downloaded_file, output_name, output_path,
                                subs_to_integrate_langs, subtitle_download_options,
                                integrate_subs, keep_sub_files,
                                integrate_chapters, keep_chapter_file, chapter_filename
                            )
                        else:
                            print(Fore.RED + "Ошибка: итоговый файл для интеграции не найден." + Style.RESET_ALL)
                            log_debug("Ошибка: итоговый файл для интеграции не найден.")

                except KeyboardInterrupt:
                    print(Fore.YELLOW + "\nЗагрузка прервана пользователем." + Style.RESET_ALL)
                    log_debug("Загрузка прервана пользователем (KeyboardInterrupt) в плейлисте.")
                
                    return
                except DownloadError as e:
                    if isinstance(e, CookieAuthFatalError):
                        print(f"\n{Fore.RED}{e}{Style.RESET_ALL}")
                        print(Fore.YELLOW + "Обработка плейлиста остановлена: без рабочих кук оставшиеся видео тоже не скачаются." + Style.RESET_ALL)
                        log_debug(f"Обработка плейлиста остановлена (CookieAuthFatalError) на видео {idx}")
                        return
                    print(f"\n{Fore.RED}Ошибка загрузки видео {idx}: {e}{Style.RESET_ALL}")
                except Exception as e:
                    print(f"\n{Fore.RED}Непредвидённая ошибка при скачивании видео {idx}: {e}{Style.RESET_ALL}")
                    log_debug(f"Ошибка при скачивании видео {idx}: {e}\n{traceback.format_exc()}")
            print(Fore.CYAN + "\nВсе выбранные видео из плейлиста обработаны." + Style.RESET_ALL)
            return  # После плейлиста завершаем выполнение
    # --- Одиночное видео ---
    else:
        print(Fore.YELLOW + "\nОбнаружено одиночное видео." + Style.RESET_ALL)
        log_debug("Обнаружено одиночное видео.")
        chapters = info.get("chapters")
        has_chapters = isinstance(chapters, list) and len(chapters) > 0
        try:
            video_id, audio_id, desired_ext, video_ext, audio_ext, video_codec, audio_codec = choose_format(
                info['formats'], auto_mode=auto_mode)
        except DownloadError as e:
            err_text = str(e).lower()
            if is_video_unavailable_error(e):
                print(Fore.YELLOW + "Видео недоступно (премьера/скрыто/удалено). Завершение." + Style.RESET_ALL)
                log_debug(f"Одиночное видео недоступно: {e}")
                return
            elif ("cannot parse data" in err_text or
                "extractorerror" in err_text or
                "unsupported site" in err_text or
                "unsupported url" in err_text):
                fallback_download(url)
                return
            else:
                print(Fore.RED + f"Ошибка загрузки видео: {e}" + Style.RESET_ALL)
                log_debug(f"Ошибка загрузки видео: {e}")
                return
        except Exception as e:
            print(Fore.RED + f"Непредвидённая ошибка при скачивании видео: {e}" + Style.RESET_ALL)
            log_debug(f"Ошибка при скачивании видео: {e}\n{traceback.format_exc()}")
            return
        state.USER_SELECTED_VIDEO_CODEC = video_codec
        state.USER_SELECTED_AUDIO_CODEC = audio_codec
        if video_id == "bestvideo+bestaudio/best":
            quality_map = {
                "0": ("bestvideo+bestaudio/best", "Максимальное"),
                "1": ("bestvideo[height<=1080]+bestaudio/best", "≤ 1080p"),
                "2": ("bestvideo[height<=720]+bestaudio/best",  "≤ 720p"),
                "3": ("bestvideo[height<=480]+bestaudio/best",  "≤ 480p"),
                "4": ("bestvideo[height<=360]+bestaudio/best",  "≤ 360p"),
            }
            if auto_mode:
                # --auto: без вопроса, профиль по умолчанию — максимальное
                # качество (то же, что Enter в интерактивном меню)
                log_debug("Авто-режим: профиль DASH по умолчанию (максимальное качество)")
            else:
                print(Fore.CYAN + "\nВыберите желаемое качество DASH/HLS:" + Style.RESET_ALL)
                for key, (_, label) in quality_map.items():
                    print(f"{key}: {label}")
                choice = input(Fore.CYAN + "Номер (Enter = 0): " + Style.RESET_ALL).strip() or "0"
                selected = quality_map.get(choice, quality_map["0"])
                video_id = selected[0]
                log_debug(f"Пользователь выбрал профиль DASH: {video_id}")
        subtitle_download_options = ask_and_select_subtitles(info, auto_mode=auto_mode)
        save_chapter_file = False
        integrate_chapters = False
        keep_chapter_file = False
        chapter_filename = None
        state.USER_INTEGRATE_CHAPTERS = integrate_chapters
        state.USER_KEEP_CHAPTER_FILE = keep_chapter_file
        state.USER_SELECTED_CHAPTER_FILENAME = chapter_filename
        if has_chapters and not auto_mode:
            ask_chaps = input(Fore.CYAN + "Видео содержит главы. Сохранить главы в файл? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
            save_chapter_file = ask_chaps != "0"
            log_debug(f"Пользователь выбрал сохранить главы: {save_chapter_file}")
        output_path = select_output_folder(auto_mode=auto_mode)
        state.USER_SELECTED_OUTPUT_PATH = output_path
        if saved_list_path and Path(saved_list_path).is_file():
            try:
                dest_path = Path(output_path) / Path(saved_list_path).name
                Path(saved_list_path).replace(dest_path)
                print(Fore.GREEN + f"Список видео перемещён в папку сохранения: {dest_path}" + Style.RESET_ALL)
            except Exception as e:
                print(Fore.RED + f"Не удалось переместить файл списка: {e}" + Style.RESET_ALL)
        output_format = ask_output_format(
            desired_ext,
            auto_mode=auto_mode,
            subtitle_options=subtitle_download_options,
            has_chapters=has_chapters
        )
        state.USER_SELECTED_OUTPUT_FORMAT = output_format
        integrate_subs = False
        keep_sub_files = True
        subs_to_integrate_langs = []
        state.USER_SELECTED_SUB_LANGS = subs_to_integrate_langs.copy()
        state.USER_SELECTED_SUB_FORMAT = subtitle_download_options.get('subtitlesformat') if subtitle_download_options else None
        state.USER_INTEGRATE_SUBS = integrate_subs
        state.USER_KEEP_SUB_FILES = keep_sub_files
        if output_format.lower() == 'mkv' and subtitle_download_options and subtitle_download_options.get('subtitleslangs') and not auto_mode:
            available_langs = subtitle_download_options['subtitleslangs']
            print(Fore.CYAN + "\nКакие субтитры интегрировать в итоговый MKV?"
                    "\n  Введите номера или коды языков (через запятую или пробел)."
                    "\n  Enter, 0 или all — интегрировать ВСЕ."
                    "\n  «-» (минус) — не интегрировать ничего." + Style.RESET_ALL)
            for sidx, lang in enumerate(available_langs, 1):
                print(f"{sidx}: {lang}")
            sel = input(Fore.CYAN + "Ваш выбор: " + Style.RESET_ALL).strip()
            if sel in ("", "0", "all"):
                integrate_subs = True
                subs_to_integrate_langs = available_langs
            elif sel == "-":
                integrate_subs = False
            else:
                parts = [s.strip() for s in re.split(r'[,\s]+', sel) if s.strip()]
                for p in parts:
                    if p.isdigit():
                        i = int(p) - 1
                        if 0 <= i < len(available_langs):
                            subs_to_integrate_langs.append(available_langs[i])
                    elif p in available_langs:
                        subs_to_integrate_langs.append(p)
                integrate_subs = bool(subs_to_integrate_langs)
        log_debug(f"Интеграция субтитров: {integrate_subs}, языки: {subs_to_integrate_langs}, keep files: {keep_sub_files}")
        if output_format.lower() == 'mkv' and has_chapters and not auto_mode:
            ask_chaps = input(Fore.CYAN + "Интегрировать главы в MKV? (1 — да, 0 — нет, Enter = 1): " + Style.RESET_ALL).strip()
            integrate_chapters = ask_chaps != "0"
            log_debug(f"Пользователь выбрал интеграцию глав: {integrate_chapters}")
        default_title = info.get('title', 'video')
        safe_title = re.sub(r'[<>:"/\\|?*!]', '', default_title)
        log_debug(f"Оригинальное название видео: '{default_title}', Безопасное название: '{safe_title}'")
        output_name = ask_output_filename(safe_title, output_path, output_format, auto_mode=auto_mode)
        state.USER_SELECTED_OUTPUT_NAME = output_name            
        log_debug(f"Финальное имя файла, выбранное пользователем: '{output_name}'")
        if (save_chapter_file or integrate_chapters) and has_chapters:
            chapter_filename = Path(output_path) / f"{output_name}.ffmeta"
            save_chapters_to_file(chapters, str(chapter_filename))
        # Журнал докачки (1.11.3): все параметры сохраняются до запуска
        # скачивания; запись закрывается после успешного завершения. Обрыв
        # (Ctrl+C, фатальная ошибка, выключение) — при следующем запуске
        # будет предложена докачка с теми же параметрами (репорт 2027-01-01)
        journal_rec = journal.start({
            'url': url, 'platform': platform,
            'title': info.get('title') or safe_title,
            'video_id': video_id, 'audio_id': audio_id,
            'video_codec': video_codec, 'audio_codec': audio_codec,
            'output_path': str(output_path), 'output_name': str(output_name),
            'output_format': output_format,
            'subtitle_options': subtitle_download_options,
            'comment_url': url if state.USER_SAVE_SOURCE_URL else None,
            'integrate_subs': integrate_subs,
            'subs_to_integrate_langs': list(subs_to_integrate_langs or []),
            'keep_sub_files': keep_sub_files,
            'integrate_chapters': integrate_chapters,
            'keep_chapter_file': keep_chapter_file,
            'save_chapter_file': save_chapter_file,
            'chapters': chapters if has_chapters else None,
        })
        # Запуск загрузки видео
        try:
            downloaded_file = download_video(
                url, video_id, audio_id,
                output_path, output_name,
                output_format, platform,
                cookie_file_to_use,
                subtitle_download_options,
                comment_url=url if state.USER_SAVE_SOURCE_URL else None
            )
        except DownloadError as e:
            # Любая фатальная ошибка yt-dlp (например «unsafe file extension»
            # у субтитров, репорт 2026-12-21 23:03) не должна убивать всё
            # приложение — сообщаем и продолжаем как при обычном отказе.
            if isinstance(e, CookieAuthFatalError):
                raise
            log_debug(f"download_video упал (одиночное видео): {e}")
            print(Fore.RED + f"Ошибка загрузки видео: {str(e)[:300]}" + Style.RESET_ALL)
            downloaded_file = None
            state.SESSION_FAILED_DOWNLOAD = True
        if downloaded_file:
            print(Fore.GREEN + f"\nВидео успешно скачано: {downloaded_file}" + Style.RESET_ALL)
            _note_completed_output()
            # --- Переименование автоматических субтитров с .auto ---
            if subtitle_download_options:
                auto_suffix = subtitle_download_options.get('add_auto_suffix', True)
                auto_langs = subtitle_download_options.get('automatic_subtitles_langs', [])
                sub_format = subtitle_download_options.get('subtitlesformat', 'srt')
                output_name = state.USER_SELECTED_OUTPUT_NAME
                output_path = state.USER_SELECTED_OUTPUT_PATH
                if auto_suffix and output_name and output_path:
                    for lang in auto_langs:
                        orig_file = Path(output_path) / f"{output_name}.{lang}.{sub_format}"
                        new_file = Path(output_path) / f"{output_name}.{lang}.auto.{sub_format}"
                        if orig_file.exists():
                            try:
                                if new_file.exists():
                                    new_file.unlink()
                                    log_debug(f"Удалён прежний {new_file.name} перед переименованием (докачка)")
                                orig_file.rename(new_file)
                                print(Fore.YELLOW + f"Файл автоматических субтитров переименован: {new_file.name}" + Style.RESET_ALL)
                                log_debug(f"Переименован файл автоматических субтитров: {orig_file} -> {new_file}")
                            except Exception as e:
                                print(Fore.RED + f"Ошибка при переименовании субтитров: {e}" + Style.RESET_ALL)
                                log_debug(f"Ошибка при переименовании субтитров: {e}")
        else:
            print(Fore.RED + "\nОшибка при скачивании видео." + Style.RESET_ALL)
            state.SESSION_FAILED_DOWNLOAD = True

        if output_format.lower() == 'mkv' and (integrate_subs or integrate_chapters):
            if downloaded_file and Path(downloaded_file).is_file():
                mux_mkv_with_subs_and_chapters(
                    downloaded_file, output_name, output_path,
                    subs_to_integrate_langs, subtitle_download_options,
                    integrate_subs, keep_sub_files,
                    integrate_chapters, keep_chapter_file, chapter_filename,
                    comment_url=url if state.USER_SAVE_SOURCE_URL else None
                )
            else:
                print(Fore.RED + "Ошибка: итоговый файл для интеграции не найден." + Style.RESET_ALL)
                log_debug("Ошибка: итоговый файл для интеграции не найден.")

    # --- Блок финальной проверки итогового файла ---
    final_file = None
    if 'downloaded_file' in locals() and downloaded_file and Path(downloaded_file).is_file():
        final_file = downloaded_file
    # Для плейлистов можно добавить аналогично, если нужно

    if final_file and output_format.lower() == 'mkv':
        log_debug(f"Финальная проверка MKV-файла: {final_file}")
        ok = check_mkv_integrity(
            final_file,
            expected_video_codec=state.USER_SELECTED_VIDEO_CODEC,
            expected_audio_codec=state.USER_SELECTED_AUDIO_CODEC,
            expected_sub_langs=state.USER_SELECTED_SUB_LANGS if state.USER_INTEGRATE_SUBS else [],
            expected_chapters=state.USER_INTEGRATE_CHAPTERS
        )
        if not ok:
            log_debug("Файл MKV не соответствует выбранным опциям — запускаем принудительную интеграцию.")
            print(Fore.YELLOW + "Файл MKV не содержит все выбранные дорожки. Запускается повторная интеграция..." + Style.RESET_ALL)
            if downloaded_file and Path(downloaded_file).is_file():
                mux_mkv_with_subs_and_chapters(
                    downloaded_file, output_name, output_path,
                    subs_to_integrate_langs, subtitle_download_options,
                    integrate_subs, keep_sub_files,
                    integrate_chapters, keep_chapter_file, chapter_filename,
                    comment_url=url if state.USER_SAVE_SOURCE_URL else None
                )
            else:
                print(Fore.RED + "Ошибка: итоговый файл для интеграции не найден." + Style.RESET_ALL)
                log_debug("Ошибка: итоговый файл для интеграции не найден.")
        else:
            log_debug("Файл MKV успешно прошёл финальную проверку по всем выбранным опциям.")

    # Журнал докачки (1.11.3): успех — запись закрывается только после
    # финальной проверки: обрыв на постобработке тоже должен предлагать докачку
    if journal_rec and 'downloaded_file' in locals() and downloaded_file \
            and Path(downloaded_file).is_file():
        journal.finish(journal_rec['id'])


# Запуск модулем "python -m vdllib.main" - запасной путь, если консольная
# команда vdl не нашлась в PATH после установки (актуально для mac/linux,
# где pip кладёт скрипты в пользовательский bin).
if __name__ == '__main__':
    main()

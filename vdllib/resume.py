# -*- coding: utf-8 -*-
# Докачка незавершённых закачек (1.11.3). Предложение при старте (до запроса
# ссылки), ключ -r для скриптов и удалённого сеанса PS (WinRM), выполнение
# скачивания с сохранёнными параметрами без повторных вопросов
# (репорт 2027-01-01: после фатальной ошибки оставались .part-файлы, а
# пользователю приходилось вводить ссылку и все параметры заново).

import os
import re
import shutil
from pathlib import Path

from . import journal, state
from .config import COOKIES_FB, COOKIES_RT, COOKIES_TG, COOKIES_VI, COOKIES_VK, COOKIES_YT
from .cookies import CookieAuthFatalError, get_platform_cookies
from .deps import DownloadError, Fore, Style
from .downloader import download_video
from .logger import log_debug
from .muxing import check_mkv_integrity, mux_mkv_with_subs_and_chapters, save_chapters_to_file

# Та же карта «платформа -> канонический куки-файл», что в main.py (1.11.6:
# только канонические имена - сам поиск кук универсален и для остальных
# платформ, см. cookies.get_platform_cookies)
COOKIE_MAP = {
    "youtube":  COOKIES_YT,
    "facebook": COOKIES_FB,
    "vimeo":    COOKIES_VI,
    "rutube":   COOKIES_RT,
    "vk":       COOKIES_VK,
    "telegram": COOKIES_TG,
}


def _last_dir():
    """Последняя папка загрузок (для поиска осиротевших временных файлов)."""
    try:
        from .output import _read_last_dir
        return _read_last_dir()
    except Exception:
        return None


def _entry_size(p: Path) -> int:
    """Размер файла или суммарный размер папки (для сводки)."""
    try:
        if p.is_dir():
            return sum(f.stat().st_size for f in p.glob('*') if f.is_file())
        return p.stat().st_size
    except OSError:
        return 0


def _describe_record(rec) -> str:
    """Сводка записи для меню докачки (название, потоки, субтитры, папка,
    объём недокачанных временных файлов)."""
    parts = journal.parts_info(rec)
    so = rec.get('subtitle_options') or {}
    sub_langs = so.get('subtitleslangs') or []
    streams = str(rec.get('video_id') or '?')
    if rec.get('audio_id'):
        streams += f"+{rec.get('audio_id')}"
    txt = (f"«{rec.get('title') or rec.get('output_name')}» — начата {rec.get('started')}\n"
           f"      платформа: {rec.get('platform')}, потоки: {streams}, "
           f"субтитры: {', '.join(sub_langs) if sub_langs else 'нет'}, "
           f"формат: {rec.get('output_format') or 'mkv'}\n"
           f"      папка: {rec.get('output_path')}")
    if parts:
        total = sum(_entry_size(p) for p in parts)
        txt += f"\n      недокачанные временные файлы: {len(parts)} ({journal.format_size(total)})"
    return txt


def _ask_resume_action(rec) -> int:
    """Вопрос по выбранной записи: 1 — докачать (Enter), 2 — удалить
    временные файлы и запись, 0 — ничего. EOF/Ctrl+C = 0 (не мешаем)."""
    try:
        ans = input(
            Fore.CYAN
            + "\nЧто сделать с этой закачкой?\n"
            + "  1 — продолжить скачивание с теми же параметрами (Enter)\n"
            + "  2 — удалить недокачанные временные файлы и запись о ней\n"
            + "  0 — ничего: ввести новую ссылку\n"
            + "Выбор: "
            + Style.RESET_ALL
        ).strip().lower()
    except (EOFError, KeyboardInterrupt, OSError):
        return 0
    if ans in ('2', 'd', 'del', 'удалить', 'удалить файлы'):
        return 2
    if ans in ('', '1', 'y', 'yes', 'д', 'да', 'докачать', 'продолжить'):
        return 1
    return 0


def _delete_record_and_parts(rec) -> None:
    """Удаляет временные файлы записи и саму запись (по выбору пользователя)."""
    parts = journal.parts_info(rec)
    removed = 0
    for p in parts:
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
            removed += 1
        except Exception as e:
            log_debug(f"Докачка: не удалось удалить {p}: {e}")
    journal.finish(rec.get('id'))
    print(Fore.YELLOW + f"Временные файлы удалены ({removed}), запись о закачке закрыта." + Style.RESET_ALL)
    log_debug(f"Докачка: пользователь удалил временные файлы записи {rec.get('id')} ({removed} шт.)")


def _rename_auto_subtitles(rec, output_path, output_name) -> None:
    """Переименование файлов автоматических субтитров
    <имя>.<lang>.<fmt> -> <имя>.<lang>.auto.<fmt> — то же, что main.py после
    скачивания. Цель при наличии заменяется: при докачке .auto-файл мог
    остаться с прошлого запуска, а Path.rename на Windows не перезаписывает
    существующее имя."""
    so = rec.get('subtitle_options') or {}
    if not so:
        return
    auto_suffix = so.get('add_auto_suffix', True)
    auto_langs = so.get('automatic_subtitles_langs', [])
    sub_format = so.get('subtitlesformat', 'srt')
    if not (auto_suffix and output_name and output_path):
        return
    for lang in auto_langs:
        orig_file = Path(output_path) / f"{output_name}.{lang}.{sub_format}"
        new_file = Path(output_path) / f"{output_name}.{lang}.auto.{sub_format}"
        if not orig_file.exists():
            continue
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


def run_resume(rec, auto_mode=False) -> bool:
    """Выполняет докачку с сохранёнными параметрами. True — успешно
    завершено (запись закрыта), False — не вышло (запись сохранена для
    следующего предложения). KeyboardInterrupt пробрасывается наверх —
    обычный возврат к вводу ссылки (запись тоже сохранена)."""
    url = rec.get('url')
    platform = rec.get('platform') or 'youtube'
    output_path = str(rec.get('output_path') or '.')
    output_name = str(rec.get('output_name') or 'video')
    output_format = str(rec.get('output_format') or 'mkv')

    print(Fore.CYAN + f"\nПродолжаю закачку с прежними параметрами:\n"
          f"  «{rec.get('title') or output_name}»\n"
          f"  папка: {output_path}" + Style.RESET_ALL)
    log_debug(f"Докачка: возобновление «{output_name}» (запись {rec.get('id')}, "
              f"начата {rec.get('started')})")

    # Куки — как при обычном сеансе: проверенный файл для платформы.
    # 1.11.6: любой платформы, вплоть до generic (поиск по домену ссылки)
    cookie_file = None
    try:
        cookie_file = get_platform_cookies(platform, url,
                                            canonical=COOKIE_MAP.get(platform))
    except CookieAuthFatalError:
        raise

    # Файл глав мог не дожить до сбоя — воссоздаём из записи
    chapter_filename = None
    if (rec.get('integrate_chapters') or rec.get('save_chapter_file')) and rec.get('chapters'):
        chapter_filename = Path(output_path) / f"{output_name}.ffmeta"
        try:
            save_chapters_to_file(rec.get('chapters'), str(chapter_filename))
        except Exception as e:
            log_debug(f"Докачка: не удалось воссоздать файл глав: {e}")

    # Состояние для финальной проверки (то же, что main.py перед ней)
    state.USER_SELECTED_VIDEO_CODEC = rec.get('video_codec')
    state.USER_SELECTED_AUDIO_CODEC = rec.get('audio_codec')
    state.USER_SELECTED_SUB_LANGS = list(rec.get('subs_to_integrate_langs') or [])
    state.USER_INTEGRATE_SUBS = bool(rec.get('integrate_subs'))
    state.USER_INTEGRATE_CHAPTERS = bool(rec.get('integrate_chapters'))
    state.USER_SELECTED_OUTPUT_PATH = output_path
    state.USER_SELECTED_OUTPUT_NAME = output_name
    state.USER_SELECTED_OUTPUT_FORMAT = output_format

    try:
        downloaded_file = download_video(
            url, rec.get('video_id'), rec.get('audio_id'),
            output_path, output_name, output_format, platform, cookie_file,
            subtitle_options=rec.get('subtitle_options'),
            comment_url=rec.get('comment_url'),
        )
    except CookieAuthFatalError:
        raise
    except DownloadError as e:
        log_debug(f"Докачка: download_video упал: {e}")
        print(Fore.RED + f"Докачка не удалась: {str(e)[:300]}" + Style.RESET_ALL)
        print(Fore.YELLOW + "Запись сохранена: при следующем запуске докачка будет предложена снова." + Style.RESET_ALL)
        return False

    if not downloaded_file:
        print(Fore.RED + "Докачка не удалась (итоговый файл не создан)." + Style.RESET_ALL)
        print(Fore.YELLOW + "Запись сохранена: при следующем запуске докачка будет предложена снова." + Style.RESET_ALL)
        return False

    state.COMPLETED_OUTPUTS.append(output_path)

    # --- Переименование автоматических субтитров (.auto) ---
    _rename_auto_subtitles(rec, output_path, output_name)

    # --- Интеграция субтитров/глав в MKV (если была выбрана) ---
    if output_format.lower() == 'mkv' and (rec.get('integrate_subs') or rec.get('integrate_chapters')) \
            and Path(downloaded_file).is_file():
        mux_mkv_with_subs_and_chapters(
            downloaded_file, output_name, output_path,
            rec.get('subs_to_integrate_langs') or [],
            rec.get('subtitle_options'),
            bool(rec.get('integrate_subs')), bool(rec.get('keep_sub_files', True)),
            bool(rec.get('integrate_chapters')), bool(rec.get('keep_chapter_file')),
            chapter_filename,
            comment_url=rec.get('comment_url'),
        )

    # --- Финальная проверка итогового MKV (как в main.py) ---
    final_file = downloaded_file if Path(downloaded_file).is_file() else None
    if final_file and output_format.lower() == 'mkv':
        log_debug(f"Финальная проверка MKV-файла: {final_file}")
        ok = check_mkv_integrity(
            final_file,
            expected_video_codec=state.USER_SELECTED_VIDEO_CODEC,
            expected_audio_codec=state.USER_SELECTED_AUDIO_CODEC,
            expected_sub_langs=state.USER_SELECTED_SUB_LANGS if state.USER_INTEGRATE_SUBS else [],
            expected_chapters=state.USER_INTEGRATE_CHAPTERS,
        )
        if not ok:
            log_debug("Файл MKV не соответствует выбранным опциям — принудительная интеграция.")
            print(Fore.YELLOW + "Файл MKV не содержит все выбранные дорожки. Запускается повторная интеграция..." + Style.RESET_ALL)
            mux_mkv_with_subs_and_chapters(
                downloaded_file, output_name, output_path,
                rec.get('subs_to_integrate_langs') or [],
                rec.get('subtitle_options'),
                bool(rec.get('integrate_subs')), bool(rec.get('keep_sub_files', True)),
                bool(rec.get('integrate_chapters')), bool(rec.get('keep_chapter_file')),
                chapter_filename,
                comment_url=rec.get('comment_url'),
            )
        else:
            log_debug("Файл MKV успешно прошёл финальную проверку по всем выбранным опциям.")

    journal.finish(rec.get('id'))
    print(Fore.GREEN + f"\nДокачка завершена: {downloaded_file}" + Style.RESET_ALL)
    return True


def offer_startup(args, auto_mode=False) -> bool:
    """Предложение докачки при старте (1.11.3), до запроса ссылки.
    Показывается только в интерактивном сеансе: без --auto, без ссылки
    аргументом и не в PS Remoting (WinRM — stdin закрыт; там подсказка
    про vdl -r печатается отдельно). Возвращает True, если закачка была
    возобновлена и успешно завершена (сеанс считается отработавшим)."""
    if auto_mode or state.PS_REMOTING or getattr(args, 'url', None):
        return False
    records = journal.cleanup_stale()
    if records:
        if len(records) == 1:
            rec = records[0]
            print(Fore.YELLOW + "\nНайдена незавершённая закачка:" + Style.RESET_ALL)
            print(f"  {_describe_record(rec)}")
            action = _ask_resume_action(rec)
        else:
            print(Fore.YELLOW + f"\nНайдено незавершённых закачек: {len(records)}:" + Style.RESET_ALL)
            for i, r in enumerate(records, 1):
                print(f"  {i}: {_describe_record(r)}")
            try:
                sel = input(Fore.CYAN + "Введите номер для докачки "
                            f"(1-{len(records)}), Enter — ввести новую ссылку: "
                            + Style.RESET_ALL).strip()
            except (EOFError, KeyboardInterrupt, OSError):
                sel = ''
            if not sel.isdigit() or not (1 <= int(sel) <= len(records)):
                _offer_orphan_cleanup()
                return False
            rec = records[int(sel) - 1]
            action = _ask_resume_action(rec)
        if action == 1:
            return run_resume(rec, auto_mode)
        if action == 2:
            _delete_record_and_parts(rec)
    _offer_orphan_cleanup()
    return False


def _offer_orphan_cleanup() -> None:
    """Осиротевшие временные файлы (.part, .part-Frag<N>, .ytdl, скачанные
    до склейки потоки .f<id>.<ext>, папки _frags) в последней папке загрузок,
    на которые нет записи в журнале докачки (закачки старых версий скрипта):
    показываем список и предлагаем удалить. Файлы могли остаться и от других
    программ — по умолчанию ничего не трогаем."""
    last = _last_dir()
    if not last or not Path(last).is_dir():
        return
    covered = []
    for r in journal.load():
        try:
            if os.path.normcase(str(Path(last))) == os.path.normcase(str(r.get('output_path') or '')) \
                    and r.get('output_name'):
                covered.append(os.path.normcase(str(r.get('output_name'))).lower() + '.')
        except Exception:
            pass
    orphans = []
    try:
        entries = list(Path(last).iterdir())
    except OSError:
        return
    for e in entries:
        low = e.name.lower()
        # Полный набор имён временных/промежуточных файлов yt-dlp (1.11.4,
        # репорт 2027-01-01); языковые суффиксы .en.srt под маску потока
        # .f<цифры> не попадают
        if (low.endswith('.part') or '.part-frag' in low or low.endswith('.ytdl')
                or re.search(r'\.f\d+\.[a-z0-9]{1,5}$', low)
                or (e.is_dir() and low.endswith('_frags'))):
            if any(low.startswith(c) for c in covered):
                continue
            orphans.append(e)
    if not orphans:
        return
    total = sum(_entry_size(p) for p in orphans)
    print(Fore.YELLOW + f"\nВ последней папке загрузок есть недокачанные временные файлы "
          f"без записи о докачке: {len(orphans)} шт. ({journal.format_size(total)}):" + Style.RESET_ALL)
    for o in orphans[:10]:
        print(f"  {o}")
    if len(orphans) > 10:
        print(f"  … и ещё {len(orphans) - 10}")
    try:
        ans = input(Fore.CYAN + "Удалить их? (1 — да, Enter — оставить): " + Style.RESET_ALL).strip()
    except (EOFError, KeyboardInterrupt, OSError):
        return
    if ans == '1':
        removed = 0
        for o in orphans:
            try:
                if o.is_dir():
                    shutil.rmtree(o, ignore_errors=True)
                else:
                    o.unlink()
                removed += 1
            except Exception as e:
                log_debug(f"Докачка: не удалось удалить {o}: {e}")
        print(Fore.YELLOW + f"Удалено временных файлов: {removed}." + Style.RESET_ALL)
        log_debug(f"Докачка: удалены осиротевшие временные файлы ({removed} шт. из {len(orphans)})")


def resume_latest(auto_mode=False) -> bool:
    """Ключ -r: докачать самую свежую незавершённую закачку без вопросов
    (для скриптов и удалённого сеанса PS, где интерактивный выбор невозможен).
    При нескольких записях возобновляется последняя начатая."""
    records = journal.cleanup_stale()
    if not records:
        print("Незавершённых закачек нет.")
        log_debug("Докачка (-r): незавершённых закачек нет")
        return False
    rec = records[0]
    print(Fore.CYAN + "Возобновляю последнюю незавершённую закачку:\n  "
          + _describe_record(rec) + Style.RESET_ALL)
    return run_resume(rec, auto_mode)


# Команды докачки на запросе ссылки (1.11.5): стартовое меню показывается
# один раз за сеанс, а вернуться к недокачанной задаче можно и позже. Сценарий
# «в один поток»: пользователь прервал большое видео ради срочного маленького
# и вернулся к вводу ссылки — мягкая подсказка над запросом напомнит, что
# недокачанное ждёт, и «r» продолжит его без перезапуска скрипта.
RESUME_PROMPT_TOKENS = ('r', 'resume', 'докачка')


def resumable_hint():
    """Однострочная подсказка для запроса ссылки (1.11.5): None, если
    незавершённых закачек нет. Лёгкое напоминание вместо повторного
    стартового меню — не перебивает ввод, только информирует."""
    records = journal.resumable()
    if not records:
        return None
    rec = records[0]
    name = rec.get('title') or rec.get('output_name') or 'video'
    if len(records) == 1:
        return f"незавершённая закачка «{name}» — r продолжит её, или введите новую ссылку"
    return (f"незавершённых закачек {len(records)} (последняя — «{name}»): "
            f"r продолжит последнюю, или введите новую ссылку")


def run_prompt_command(token, auto_mode=False) -> bool:
    """Команда «r»/«resume»/«докачка» на запросе ссылки (1.11.5): докачка
    последней незавершённой закачки прямо в текущем сеансе, без перезапуска.
    True — команда распознана (даже если докачывать оказалось нечего).
    CookieAuthFatalError пробрасывается наверх — вызывающий решает, гасить
    ли сеанс (в _session_loop гасится: пользователь может ввести другую
    ссылку)."""
    records = journal.cleanup_stale()
    if not records:
        print(Fore.YELLOW + "Незавершённых закачек нет — введите ссылку." + Style.RESET_ALL)
        log_debug("Докачка (команда на запросе ссылки): незавершённых закачек нет")
        return True
    rec = records[0]
    print(Fore.CYAN + "Возобновляю последнюю незавершённую закачку:\n  "
          + _describe_record(rec) + Style.RESET_ALL)
    log_debug(f"Докачка (команда на запросе ссылки, {token!r}): запись {rec.get('id')}")
    run_resume(rec, auto_mode)
    return True

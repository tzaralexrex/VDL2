# -*- coding: utf-8 -*-
# Сборка MKV (субтитры/главы) и проверка целостности
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 1872-2422)

import re
import subprocess
import traceback
from pathlib import Path

from .deps import Fore, Style, ffmpeg
from .ffmpeg_utils import ffmpeg_exec, ffprobe_exec
from .logger import log_debug

def save_chapters_to_file(chapters, path):
    """
    Сохраняет главы видео в файл ffmetadata для интеграции в MKV.
    """
    try:
        path = str(Path(path).resolve())
        with open(path, "w", encoding="utf-8") as f:
            f.write(";FFMETADATA1\n")
            for i, ch in enumerate(chapters, 1):
                start = int(ch.get("start_time", 0) * 1000)
                end = int(ch.get("end_time", ch.get("start_time", 0) + 1) * 1000)
                title = ch.get("title", f"Chapter {i}")
                f.write("[CHAPTER]\n")
                f.write("TIMEBASE=1/1000\n")
                f.write(f"START={start}\n")
                f.write(f"END={end}\n")
                f.write(f"TITLE={title}\n")
        log_debug(f"Файл глав сохранён в формате ffmetadata: {path}")
        return True
    except Exception as e:
        print(Fore.RED + f"Ошибка при сохранении файла глав (ffmetadata): {e}" + Style.RESET_ALL)
        log_debug(f"Ошибка сохранения файла глав (ffmetadata): {e}")
        return False

def set_comment_tag(filepath, comment):
    """
    Записывает произвольный текст в поле «Комментарий» метаданных файла
    (для MKV это тег COMMENT, для MP4 атом ©cmt - отображается как
    «Комментарий» в свойствах Проводника Windows). Потоки копируются без
    перекодирования. Не менять файл, если комментарий пустой.
    """
    comment = (comment or "").strip()
    if not comment:
        return True
    try:
        src = Path(filepath)
        if not src.is_file():
            log_debug(f"set_comment_tag: файл не найден: {filepath}")
            return False
        tmp = src.with_name(src.stem + ".__tagged__" + src.suffix)
        log_debug(f"set_comment_tag: записываю «Комментарий» в {src.name} "
                  f"({src.stat().st_size} байт, потоки копируются без перекодирования)")
        # -nostdin: ffmpeg не слушает консоль (на Windows перехват нажатий
        # и блокировки в медленном окружении, репорт 2026-12-29)
        ffmpeg_cmd = [ffmpeg_exec(), '-nostdin', '-y', '-loglevel', 'error', '-i', str(src),
                      '-c', 'copy', '-map', '0',
                      '-metadata', f'comment={comment}',
                      str(tmp)]
        subprocess.run(ffmpeg_cmd, check=True)
        tmp.replace(src)
        print(Fore.GREEN + f"Исходная ссылка записана в «Комментарий» файла: {src.name}" + Style.RESET_ALL)
        log_debug(f"set_comment_tag: «Комментарий» = {comment}")
        return True
    except Exception as e:
        # Сбой записи тега не должен портить скачанный файл
        log_debug(f"set_comment_tag: ошибка записи «Комментария»: {e}\n{traceback.format_exc()}")
        print(Fore.YELLOW + f"Не удалось записать «Комментарий» (файл не тронут): {e}" + Style.RESET_ALL)
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return False

def mux_mkv_with_subs_and_chapters(
    downloaded_file, output_name, output_path,
    subs_to_integrate_langs, subtitle_download_options,
    integrate_subs, keep_sub_files,
    integrate_chapters, keep_chapter_file, chapter_filename,
    comment_url=None
):
    """
    Объединяет видео, субтитры и главы в итоговый MKV-файл.
    comment_url записывается в тег «Комментарий» (COMMENT) итогового MKV.
    Защищено от передачи None в операции с путями и от path-injection.
    """
    try:
        # Проверка и нормализация output_path
        output_path_abs = Path(output_path).resolve()
    except Exception as e:
        log_debug(f"mux_mkv: неверный output_path: {e}")
        print(Fore.RED + "Ошибка: некорректный путь для сохранения." + Style.RESET_ALL)
        return False

    # downloaded_file обязателен и должен существовать
    if not downloaded_file:
        log_debug("mux_mkv: downloaded_file is None")
        print(Fore.RED + "Ошибка: путь к загруженному файлу не задан." + Style.RESET_ALL)
        return False
    try:
        dl_path = Path(downloaded_file)
        if not dl_path.is_absolute():
            dl_path = (output_path_abs / downloaded_file).resolve()
    except Exception:
        dl_path = Path(downloaded_file)
    if not dl_path.exists():
        log_debug(f"mux_mkv: загруженный файл не найден: {downloaded_file}")
        print(Fore.RED + "Ошибка: загруженный файл не найден." + Style.RESET_ALL)
        return False

    # Защита имени: убираем запрещённые символы, не трогаем расширение
    safe_output_name = re.sub(r'[\\/:"*?<>|]+', '', str(output_name)).strip()
    safe_output_name = safe_output_name.lstrip('.').rstrip('.')
    if not safe_output_name:
        log_debug("mux_mkv: некорректное имя файла после очистки")
        print(Fore.RED + "Ошибка: некорректное имя итогового файла." + Style.RESET_ALL)
        return False

    # Формируем список входных файлов для ffmpeg корректно (без лишних кавычек)
    ffmpeg_cmd = [ffmpeg_exec(), '-nostdin', '-y', '-loglevel', 'error']
    input_paths = []

    # основной входной файл (видео или уже собранный yt-dlp mkv/mp4)
    input_paths.append(str(dl_path))

    # субтитры (если интегрируем)
    sub_paths = []
    if integrate_subs and subtitle_download_options:
        sub_fmt = subtitle_download_options.get('subtitlesformat', 'srt')
        for lang in (subs_to_integrate_langs or []):
            cand = output_path_abs / f"{safe_output_name}.{lang}.{sub_fmt}"
            if cand.exists():
                sub_paths.append(cand)

    # главы (ffmetadata) — chapter_filename может быть None, Path или str
    chap_path = None
    if integrate_chapters and chapter_filename:
        try:
            if isinstance(chapter_filename, (str,)):
                maybe = Path(chapter_filename)
                if not maybe.is_absolute():
                    maybe = (output_path_abs / chapter_filename).resolve()
                chap_path = maybe
            elif isinstance(chapter_filename, Path):
                chap_path = chapter_filename if chapter_filename.is_absolute() else (output_path_abs / chapter_filename).resolve()
            if not chap_path.exists():
                chap_path = None
        except Exception as e:
            log_debug(f"mux_mkv: ошибка с chapter_filename: {e}")
            chap_path = None

    # Добавляем все входные файлы в команду ffmpeg: для каждого подаём '-i', path
    for p in [input_paths[0]] + [str(p) for p in sub_paths] + ([str(chap_path)] if chap_path else []):
        ffmpeg_cmd += ['-i', p]

    # Если есть субтитры — выставляем language метаданные для каждой субтитровой дорожки
    if sub_paths and subtitle_download_options:
        for sub_idx, lang in enumerate([p.name.split('.')[-2] if p.name.count('.')>=2 else '' for p in sub_paths]):
            # metadata для субтитровых дорожек
            ffmpeg_cmd += [f'-metadata:s:s:{sub_idx}', f'language={lang}']

    # Если есть файл глав (поместим его последним входом), берём из него
    # и глобальные метаданные, и главы (иначе главы могут взяться из входа 0)
    if chap_path:
        metadata_input_index = len([input_paths[0]] + sub_paths)  # индекс входа с метаданными
        ffmpeg_cmd += ['-map_metadata', str(metadata_input_index)]
        ffmpeg_cmd += ['-map_chapters', str(metadata_input_index)]

    # Карта дорожек: основной поток — map 0, субтитры — последующие индексы
    ffmpeg_cmd += ['-map', '0']
    for idx in range(1, 1 + len(sub_paths)):
        ffmpeg_cmd += ['-map', str(idx)]

    # Тег «Комментарий» с исходной ссылкой (ставится до map_metadata из ffmeta,
    # чтобы не был затёрт глобальными метаданными входа с главами)
    if comment_url:
        ffmpeg_cmd += ['-metadata', f'comment={comment_url}']

    # Копирование кодеков
    final_mkv = output_path_abs / f"{safe_output_name}_muxed.mkv"
    ffmpeg_cmd += ['-c', 'copy', str(final_mkv)]

    print(Fore.YELLOW + "\nВыполняется объединение дорожек и глав в MKV..." + Style.RESET_ALL)
    try:
        subprocess.run(ffmpeg_cmd, check=True)
        print(Fore.GREEN + f"Файл успешно собран: {final_mkv}" + Style.RESET_ALL)
    except Exception as e:
        log_debug(f"mux_mkv: ошибка при сборке ffmpeg: {e}\n{traceback.format_exc()}")
        print(Fore.RED + f"Ошибка при muxing: {e}" + Style.RESET_ALL)
        return False

    # После успешного создания final_mkv — выполняем замену / очистку
    try:
        # определяем orig_file_path — куда должен быть переименован final_mkv
        # если dl_path внутри output_path_abs — используем его имя; иначе указываем dl_path
        try:
            if Path(dl_path).resolve().parent == output_path_abs:
                orig_file_path = dl_path.resolve()
            else:
                # если dl_path вне целевой папки — формируем целевой путь с именем safe_output_name + исходное расширение
                orig_file_path = output_path_abs / dl_path.name
        except Exception:
            orig_file_path = dl_path

        # удаляем существующий итоговый файл, если он есть и это не тот же файл
        try:
            if orig_file_path.exists() and orig_file_path.resolve() != final_mkv.resolve():
                orig_file_path.unlink()
        except Exception as e:
            log_debug(f"mux_mkv: не удалось удалить старый итоговый файл {orig_file_path}: {e}")

        # заменяем (перемещаем) final_mkv в orig_file_path
        try:
            Path(final_mkv).replace(orig_file_path)
            print(Fore.GREEN + f"Файл сохранён как: {orig_file_path}" + Style.RESET_ALL)
            log_debug(f"mux_mkv: {final_mkv} -> {orig_file_path}")
        except Exception as e:
            log_debug(f"mux_mkv: ошибка при переименовании {final_mkv} -> {orig_file_path}: {e}\n{traceback.format_exc()}")
            print(Fore.RED + f"Ошибка при замене итогового файла: {e}" + Style.RESET_ALL)
            return False

        # Удаляем файлы субтитров, если нужно
        if integrate_subs and not keep_sub_files:
            for p in sub_paths:
                try:
                    if p.exists():
                        p.unlink()
                        print(Fore.YELLOW + f"Удалён файл субтитров: {p}" + Style.RESET_ALL)
                except Exception as e:
                    log_debug(f"mux_mkv: не удалось удалить субтитр {p}: {e}")

        # Удаляем файл глав, если нужно
        if integrate_chapters and chap_path and not keep_chapter_file:
            try:
                if chap_path.exists():
                    chap_path.unlink()
                    print(Fore.YELLOW + f"Удалён файл глав: {chap_path.name}" + Style.RESET_ALL)
            except Exception as e:
                log_debug(f"mux_mkv: не удалось удалить файл глав {chap_path}: {e}")

    except Exception as final_err:
        log_debug(f"mux_mkv: финальная обработка завершилась с ошибкой: {final_err}\n{traceback.format_exc()}")
        print(Fore.RED + f"Ошибка при финальной обработке файла: {final_err}" + Style.RESET_ALL)
        return False

    return True

# Теги кодеков из yt-dlp/mp4 (codec_tag_string) -> codec_name из ffprobe.
# Без сопоставления проверка всегда ложно проваливалась: метка avc1.4D400C
# никогда не входит в codec_name 'h264', а mp4a.40.5 - в 'aac'.
_CODEC_FAMILY = {
    'avc1': 'h264', 'avc3': 'h264', 'h264': 'h264', 'x264': 'h264',
    'hvc1': 'hevc', 'hev1': 'hevc', 'hevc': 'hevc',
    'vp09': 'vp9', 'vp9': 'vp9',
    'vp08': 'vp8', 'vp8': 'vp8',
    'av01': 'av1', 'av1': 'av1',
    'mp4v': 'mpeg4', 'mpeg4': 'mpeg4',
    'mp4a': 'aac', 'aac': 'aac',
    'opus': 'opus',
    'vorbis': 'vorbis',
    'ec-3': 'eac3', 'eac3': 'eac3',
    'ac-3': 'ac3', 'ac3': 'ac3',
    'flac': 'flac',
    'alac': 'alac',
}


def _codec_matches(expected, stream):
    """Сравнивает метку кодека yt-dlp (avc1.4D400C, mp4a.40.5) с codec_name из ffprobe (h264, aac)."""
    if not expected:
        return True
    exp = str(expected).strip().lower()
    name = (stream.get('codec_name') or '').strip().lower()
    if not name:
        return False
    if exp == name:
        return True
    base = exp.split('.')[0]  # avc1.4D400C -> avc1; mp4a.40.5 -> mp4a
    family = _CODEC_FAMILY.get(base) or _CODEC_FAMILY.get(exp)
    if family:
        return family == name
    # Неизвестный тег - прежняя эвристика по подстроке
    return exp in name or base in name


def check_mkv_integrity(filepath, expected_video_codec=None, expected_audio_codec=None, expected_sub_langs=None, expected_chapters=False):
    """
    Проверяет, что в MKV-файле присутствуют нужные дорожки (видео, аудио, субтитры, главы).
    expected_sub_langs — список языков субтитров (['ru', 'en'] и т.д.)
    expected_chapters — True/False (ожидаются ли главы)
    Возвращает True, если всё соответствует, иначе False.
    """
    try:
        # show_chapters=None ffmpeg-python превращает в флаг -show-chapters:
        # без него probe вообще не возвращает ключ 'chapters', и проверка глав
        # ложно проваливалась после каждой сборки (двойная интеграция в логах)
        # cmd=ffprobe_exec(): если ffmpeg найден рядом со скриптом, ffprobe
        # лежит там же и в PATH его может не быть
        probe = ffmpeg.probe(filepath, show_chapters=None, cmd=ffprobe_exec())
        streams = probe.get('streams', [])
        video_ok = audio_ok = subs_ok = chaps_ok = True

        # Проверка видео
        if expected_video_codec:
            video_ok = any(s.get('codec_type') == 'video' and _codec_matches(expected_video_codec, s) for s in streams)
        # Проверка аудио
        if expected_audio_codec:
            audio_ok = any(s.get('codec_type') == 'audio' and _codec_matches(expected_audio_codec, s) for s in streams)
        # Проверка субтитров
        if expected_sub_langs:
            found_langs = [s.get('tags', {}).get('language', '').lower() for s in streams if s['codec_type'] == 'subtitle']
            subs_ok = all(lang.lower() in found_langs for lang in expected_sub_langs)
        # Проверка глав
        chaps_ok = True
        if expected_chapters:
            chaps_ok = 'chapters' in probe and len(probe['chapters']) > 0

        return video_ok and audio_ok and subs_ok and chaps_ok
    except Exception as e:
        log_debug(f"Ошибка при проверке MKV: {e}")
        return False

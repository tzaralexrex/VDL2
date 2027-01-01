# -*- coding: utf-8 -*-
# Журнал незавершённых закачек (1.11.3). Параметры скачивания сохраняются
# ДО запуска yt-dlp и удаляются после успешного завершения. После сбоя
# (фатальная ошибка, Ctrl+C, выключение) при следующем запуске скрипт
# находит запись и недокачанные .part-файлы и предлагает продолжить
# скачивание с теми же параметрами (репорт 2027-01-01: обрывы интернета
# оставляли временные файлы, а повторный ввод ссылки и всех параметров
# вручную был долгим и ошибкоопасен).
#
# Журнал — маленький JSON в папке данных (TECH_DIR), а не разбор debug.log:
# журнал отладки может быть отключён (DEBUG=0) или ротирован по лимиту
# LOG_MAX_SIZE, а из структурированной записи восстанавливаются точные
# параметры (строка форматов, имя файла, субтитры, интеграция).

import json
import os
import time
from pathlib import Path

from .logger import log_debug
from .modes import TECH_DIR

JOURNAL_FILE = 'unfinished.json'
MAX_RECORDS = 15    # потолок записей: старейшие вытесняются


def journal_path() -> Path:
    """Путь к файлу журнала (папка данных rex.vdl)."""
    return Path(TECH_DIR) / JOURNAL_FILE


def load() -> list:
    """Записи журнала; повреждённый/отсутствующий файл = пустой список."""
    try:
        with open(journal_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict) and r.get('url')]
    except FileNotFoundError:
        pass
    except Exception as e:
        log_debug(f"Журнал докачки не прочитан ({e}) — начинаю с пустого")
    return []


def save(records: list) -> None:
    """Атомарная запись журнала (tmp + replace): обрыв питания посреди
    записи не должен лишать записей о незавершённых закачках."""
    try:
        journal_path().parent.mkdir(parents=True, exist_ok=True)
        tmp = journal_path().parent / (JOURNAL_FILE + '.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(records, f, ensure_ascii=False, indent=1)
        os.replace(tmp, journal_path())
    except Exception as e:
        log_debug(f"Журнал докачки не записан: {e}")


def _target_key(record) -> tuple:
    """Ключ цели закачки (папка+имя+формат): новая закачка в ту же цель
    перекрывает старую запись — не плодим дубликаты."""
    return (os.path.normcase(str(record.get('output_path') or '')),
            os.path.normcase(str(record.get('output_name') or '')),
            str(record.get('output_format') or '').lower())


def start(fields: dict) -> dict:
    """Создаёт запись «скачивание начато» и возвращает её (с id)."""
    record = dict(fields)
    record['id'] = time.strftime('%Y%m%d-%H%M%S') + f"-{int(time.time() * 1000) % 1000:03d}"
    record['started'] = time.strftime('%Y-%m-%d %H:%M:%S')
    records = [r for r in load() if _target_key(r) != _target_key(record)]
    records.insert(0, record)
    del records[MAX_RECORDS:]
    save(records)
    log_debug(f"Журнал докачки: записана незавершённая закачка "
              f"«{record.get('title') or record.get('output_name')}» "
              f"-> {record.get('output_path')}")
    return record


def finish(rec_id) -> None:
    """Убирает запись: скачивание успешно завершено (или пользователь
    отказался от докачки / удалил временные файлы)."""
    if not rec_id:
        return
    records = load()
    rest = [r for r in records if r.get('id') != rec_id]
    if len(rest) != len(records):
        save(rest)
        log_debug(f"Журнал докачки: запись {rec_id} закрыта")


def final_target(record) -> Path:
    """Ожидаемый путь итогового файла записи."""
    return Path(record.get('output_path') or '.') / \
        f"{record.get('output_name') or 'video'}.{record.get('output_format') or 'mkv'}"


def parts_info(record) -> list:
    """Недокачанные временные файлы yt-dlp этой записи (1.11.4 — полный
    набор имён; репорт 2027-01-01: файлы звались не только .part):
      <имя>*.part          — незавершённая закачка потока;
      <имя>*.part-Frag<N>  — недокачанный фрагмент HLS/DASH;
      <имя>*.ytdl          — файл состояния фрагментов;
      <имя>.f<id>.<ext>    — скачанный поток до склейки (остался при обрыве
                             на мерджере; до 1.11.4 мог быть битым — пропуск
                             фрагментов, см. _drop_truncated_stream_files);
      папка <имя>_frags    — фрагменты ручной HLS-закачки.
    Языковые суффиксы (.en.srt, .fr.srt) под шаблон не попадают: маска
    потока — .f + цифра. Имя экранируется: названия видео могут содержать
    [ ] — для glob это спецсимволы."""
    out_dir = record.get('output_path')
    name = str(record.get('output_name') or '')
    if not out_dir or not name:
        return []
    try:
        import glob as _glob
        base = Path(out_dir)
        esc = _glob.escape(name)
        patterns = [esc + '*.part*',          # .part и .part-Frag<N>
                    esc + '*.ytdl',
                    esc + '.f[0-9]*']        # потоки .f270.mp4 и т.п.
        found = {}
        for pat in patterns:
            for p in base.glob(pat):
                found[p] = p
        frags = base / f"{name}_frags"
        if frags.is_dir():
            found[frags] = frags
        return sorted(found.values(), key=lambda p: p.name)
    except Exception:
        return []


def cleanup_stale() -> list:
    """Убирает записи, чей итоговый файл уже существует (закачка на самом
    деле завершилась, обрыв случился после скачивания — на финальной
    проверке или записи). Возвращает оставшиеся записи."""
    records = load()
    rest = []
    for r in records:
        try:
            if final_target(r).is_file():
                log_debug(f"Журнал докачки: запись «{r.get('title') or r.get('output_name')}» "
                          f"устарела — итоговый файл уже существует")
                continue
        except Exception:
            pass
        rest.append(r)
    if len(rest) != len(records):
        save(rest)
    return rest


def resumable() -> list:
    """Записи, у которых итоговый файл ещё не создан (можно докачивать)."""
    return [r for r in load() if not final_target(r).is_file()]


def format_size(n) -> str:
    """Человекочитаемый размер для сводки закачки."""
    size = float(n or 0)
    for unit in ('Б', 'КБ', 'МБ', 'ГБ'):
        if size < 1024:
            return f"{int(size)} {unit}" if unit == 'Б' else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} ТБ"

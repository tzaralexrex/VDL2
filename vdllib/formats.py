# -*- coding: utf-8 -*-
# Выбор и поиск видео/аудио форматов
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 830-2057)
# 2026-12: приоритет оригинальной аудиодорожки перед автопереводом (YouTube-дубляж)

from .deps import Fore, Style
from .logger import log_debug

import re

def _is_duplicate_id(fmt_id):
    """yt-dlp помечает дубликаты itag (одинаковый id от разных клиентов YouTube)
    суффиксом «-2». Обычный id стабилен при повторном извлечении, дубликат — нет,
    поэтому в меню и в дефолте такие форматы идут после обычных."""
    return bool(re.match(r'^\d+-\d+$', str(fmt_id)))


def _itag_base(fmt_id):
    """Базовый itag без клиентского суффикса: '140-2' → '140', '140-drc' → '140'."""
    m = re.match(r'^(\d+)', str(fmt_id))
    return m.group(1) if m else str(fmt_id)


def _codec_family(vcodec):
    """Префикс для фильтра селектора vcodec^=…: 'avc1.640028' → 'avc1',
    'vp09.00.40.08'/'vp9' → 'vp', 'av01.0.08M.08' → 'av01'; None — фильтра нет."""
    vc = (vcodec or "").lower()
    if vc.startswith("avc1"):
        return "avc1"
    if vc.startswith("h264"):
        return "h264"
    if vc.startswith(("hev1", "hvc1", "h265")):
        return "hev1"
    if vc.startswith("vp9") or vc.startswith("vp09"):
        return "vp"          # 'vp09…' не начинается с 'vp9', берём общий префикс
    if vc.startswith("av01") or vc.startswith("av1"):
        return "av01"
    return None


def _same_base_variants(all_formats, chosen):
    """Форматы того же базового itag и того же типа (аудио/видео), что выбранный:
    у аудио дополнительно совпадает язык дорожки (переводы и аудиоописания
    исключаются), у видео язык не совпадает по определению. Сам выбранный
    формат не включается; сортировка: тот же контейнер → без drc → по abr."""
    base = _itag_base(chosen.get("format_id"))
    chosen_id = str(chosen.get("format_id"))
    lang = chosen.get("language") or None
    is_audio = chosen.get("vcodec") == "none"
    chosen_ext = str(chosen.get("ext") or "").lower()
    out = []
    for f in all_formats:
        fid = str(f.get("format_id") or "")
        if not fid or fid == chosen_id or _itag_base(fid) != base:
            continue
        if is_audio:
            if f.get("vcodec") != "none" or f.get("acodec") == "none":
                continue
            if (f.get("language") or None) != lang:
                continue
        else:
            if f.get("vcodec") in (None, "none"):
                continue
        out.append(f)
    out.sort(key=lambda f: (
        str(f.get("ext") or "").lower() != chosen_ext,
        "-drc" in str(f.get("format_id") or ""),
        -(f.get("abr") or 0),
    ))
    return out

# --- Классификация аудиодорожек: оригинал vs перевод (автодубляж YouTube) ---
# yt-dlp помечает дорожки YouTube полями:
#   language             - код языка дорожки (например 'ru', 'en-US')
#   language_preference  - 10 = оригинал, 5 = региональный default (обычно автоперевод),
#                          -10 = аудиоописание, -1 = прочий перевод
#   format_note          - 'Original'/'(original)' у HLS-дорожек (из EXT-X-MEDIA
#                          мастер-манифеста, всегда по-английски) и у DASH-дорожек,
#                          когда displayName в playerResponse латинский
# Язык оригинала берётся у дорожек с меткой original; остальные дорожки того же
# языка тоже считаются оригиналом (см. classify_audio_tracks). Маркировка
# включается только если в списке найден такой якорь: без него отличить перевод
# от оригинала нельзя (обычные сайты без мультидорожек).
ORIGINAL_LANG_PREFERENCE = 10
_AUDIO_KIND_RANK = {"orig": 0, None: 1, "dub": 2, "desc": 3}


def _audio_kind(f):
    """Тип аудиодорожки: 'orig' | 'dub' | 'desc' | None."""
    low = f.get("format_note") or ""
    if f.get("audio_track_name"):
        low += " " + f["audio_track_name"]
    low = low.lower()
    pref = f.get("language_preference")
    if "original" in low or pref == ORIGINAL_LANG_PREFERENCE:
        return "orig"
    if "descriptive" in low or pref == -10:
        return "desc"
    if f.get("language"):
        return "dub"
    return None


def classify_audio_tracks(audio_formats):
    """Возвращает {format_id: тип} дорожек; {} если оригинал не найден.

    Распространяет язык оригинала: DASH-копии той же дорожки в других
    битрейтах/контейнерах имеют тот же language, но yt-dlp ставит им
    language_preference=10 только если displayName в playerResponse латинский.
    При локализованном запросе (hl=ru) displayName «Оригинал» латинскую
    проверку проваливает, и 'orig' остаются лишь HLS-дорожки 233/234 с
    неизвестным битрейтом - тогда дефолт предлагал худшую дорожку вместо
    140/251 с известным abr. Язык якоря чинит метки у всей семьи дорожек.
    Аудиоописания ('desc') не повышаются: они бывают и на языке оригинала.
    """
    kinds = {f.get("format_id"): _audio_kind(f) for f in audio_formats}
    if "orig" not in kinds.values():
        return {}
    orig_langs = {f.get("language") for f in audio_formats
                  if kinds.get(f.get("format_id")) == "orig" and f.get("language")}
    for f in audio_formats:
        fid = f.get("format_id")
        if kinds.get(fid) == "dub" and f.get("language") in orig_langs:
            kinds[fid] = "orig"
    return kinds


def _track_label(f, kind):
    """Подпись дорожки для таблицы: 'ru (оригинал)', 'en-US (перевод)'…"""
    lang = f.get("language") or ""
    if kind == "orig":
        text = "оригинал"
    elif kind == "dub":
        text = "перевод"
    elif kind == "desc":
        text = "аудиоописание"
    else:
        return lang
    return f"{lang} ({text})" if lang else f"({text})"


def choose_format(formats, auto_mode=False, bestvideo=False, bestaudio=False):
    """
    Позволяет выбрать видео- и аудиоформат из списка доступных.
    Поддержка: Windows, MacOS, Linux.
    Возвращает кортеж с параметрами формата:
        (video_id, audio_id|None,
         desired_ext, video_ext, audio_ext,
         video_codec, audio_codec)
    """
    # --- Автоматический выбор для трансляций ---
    # Проверяем, есть ли признак live
    is_live = any(f.get('protocol') == 'm3u8' or f.get('ext') == 'm3u8' for f in formats)
    if is_live:
        live_formats = [f for f in formats if f.get('ext') == 'm3u8']
        if live_formats:
            best_live = live_formats[-1]
            print(Fore.YELLOW + "\nЭто трансляция! Доступны только потоковые форматы (m3u8)." + Style.RESET_ALL)
            log_debug("Автоматический выбор m3u8 для трансляции.")
            return (
                best_live["format_id"],
                None,
                "mp4",           # итоговый контейнер
                "m3u8", "",      # video_ext, audio_ext
                best_live.get("vcodec", ""),
                ""
            )
        else:
            print(Fore.RED + "\nДля трансляции не найден ни один потоковый формат m3u8!" + Style.RESET_ALL)
            log_debug("Нет доступных m3u8 форматов для трансляции.")
            return (None, None, "mp4", "", "", "", "")
    # --------------------------- сортировка ---------------------------
    video_formats = [f for f in formats if f.get("vcodec") != "none"]
    audio_formats = [f for f in formats if f.get("acodec") != "none"
                     and f.get("vcodec") == "none"]

    video_formats.sort(key=lambda f: (f.get("height") or 0,
                                      f.get("format_id", "")))
    # --- Логируем список форматов для отладки ---
    log_debug("Список видеоформатов после сортировки:")
    for idx, f in enumerate(video_formats):
        log_debug(f"{idx}: id={f.get('format_id')} ext={f.get('ext')} height={f.get('height')}")

    # --- Ищем лучший mp4 по высоте ---
    mp4_indexes = [i for i, f in enumerate(video_formats) if f.get("ext", "").lower() == "mp4"]
    if mp4_indexes:
        best_mp4_index = max(mp4_indexes, key=lambda i: video_formats[i].get("height") or 0)
        default_video = best_mp4_index
        log_debug(f"Лучший mp4: индекс={best_mp4_index}, height={video_formats[best_mp4_index].get('height')}")
    else:
        default_video = len(video_formats) - 1
        log_debug(f"mp4 не найден, default_video={default_video}")   

    kinds = classify_audio_tracks(audio_formats)
    # Сначала оригинальные дорожки, потом переводы (внутри групп - по abr);
    # дубликаты itag ("-2") - в самом конце, после обычных id с тем же abr
    audio_formats.sort(key=lambda f: (
        _AUDIO_KIND_RANK.get(kinds.get(f.get("format_id")), 1),
        f.get("abr") or 0,
        '-drc' in f.get("format_id", ""),
        _is_duplicate_id(f.get("format_id"))
    ))
    # --- Логируем и аудиоформаты: раньше в debug.log попадали только видео,
    # и при сдвиге itag между меню и скачиванием было нечего сравнивать ---
    log_debug("Список аудиоформатов после сортировки:")
    for idx, f in enumerate(audio_formats):
        log_debug(f"{idx}: id={f.get('format_id')} ext={f.get('ext')} "
                  f"abr={f.get('abr')} acodec={f.get('acodec')} "
                  f"language={f.get('language')} "
                  f"метка={_track_label(f, kinds.get(f.get('format_id'))) or '—'}")

    # --------------------------------------------------------
    # 1. Потоки-манифесты (DASH / HLS / Smooth Streaming …)
    # --------------------------------------------------------
    manifest_exts = {"mpd", "m3u8", "ism", "f4m"}
    if any(v.get("ext") in manifest_exts for v in video_formats):
        best_vid = video_formats[-1]            # уже самый «толстый»
        print(
            Fore.YELLOW
            + f"\nОбнаружен поток-манифест ({best_vid['ext']}). "
              "По умолчанию будет скачан bestvideo+bestaudio (или best),"
              " а объединение выполнит сам yt-dlp."
            + Style.RESET_ALL
        )
        log_debug("Manifest stream detected → bestvideo+bestaudio/best")

        return (
            "bestvideo+bestaudio/best",      # video_id – спецстрока
            None,                            # audio_id не нужен
            "mp4",                           # желаемый контейнер
            best_vid["ext"], "", "", ""      # остальное – служебно
        )

    # --------------------------------------------------------
    # 2. Выводим пользователю таблицу форматов
    # --------------------------------------------------------
    print("\n" + Fore.MAGENTA + "Доступные видеоформаты:" + Style.RESET_ALL)
    for i, f in enumerate(video_formats):
        fmt_id = f.get("format_id", "?")
        ext    = f.get("ext", "?")
        height = f.get("height")
        note   = f.get("format_note", "")
        vcodec = f.get("vcodec", "?")
        rez    = f"{height}p" if height else note or "?p"
        print(f"{i}: {fmt_id}  –  {ext}  –  {rez}  –  {vcodec}")

    if auto_mode:
        v_choice = default_video
    else:
        v_choice = input(
            Fore.CYAN + f"Выберите видеоформат (Enter = {default_video}): "
            + Style.RESET_ALL
        ).strip()
        v_choice = (int(v_choice) if v_choice.isdigit()
                    and 0 <= int(v_choice) < len(video_formats)
                    else default_video)

    video_fmt = video_formats[v_choice]
    log_debug(
        f"Выбран видеоформат: id={video_fmt['format_id']}, "
        f"ext={video_fmt['ext']}, vcodec={video_fmt.get('vcodec','')}"
    )

    # --------------------------------------------------------
    # 3. Аудио
    # --------------------------------------------------------
    audio_fmt = None
    if not audio_formats:
        print(
            Fore.YELLOW + "\nОтдельных аудиопотоков нет – "
            "будет использован звук, встроенный в видео."
            + Style.RESET_ALL
        )
        if not auto_mode:
            input(Fore.CYAN + "Enter для продолжения…" + Style.RESET_ALL)
    else:
        print("\n" + Fore.MAGENTA + "Доступные аудиоформаты:" + Style.RESET_ALL)
        for i, f in enumerate(audio_formats):
            fmt_id = f.get("format_id", "?")
            ext    = f.get("ext", "?")
            abr    = f.get("abr") or "?"
            acodec = f.get("acodec", "?")
            label  = _track_label(f, kinds.get(f.get("format_id")))
            suffix = f"  –  {label}" if label else ""
            print(f"{i}: {fmt_id}  –  {ext}  –  {abr} kbps  –  {acodec}{suffix}")

        if any(k == "dub" for k in kinds.values()):
            print(
                Fore.YELLOW
                + "\nОбнаружены переведённые аудиодорожки (отмечены «перевод»). "
                  "По умолчанию предлагается оригинал; чтобы скачать автоперевод, "
                  "укажите его номер в списке."
                + Style.RESET_ALL
            )

        # --- таблица совместимости контейнер/аудио-расширения ---
        compat = {
            "mp4":  {"m4a", "mp3", "aac", "mp4"},
            "webm": {"webm", "opus", "ogg"},
            "mkv":  {"m4a", "mp3", "aac", "webm", "mp4"},
            "avi":  {"mp3", "aac"},
        }
        video_ext = video_fmt["ext"].lower()
        allowed   = compat.get(video_ext,
                               {af["ext"] for af in audio_formats})

        # выбираем первый совместимый по умолчанию
        # --- Новый способ выбора лучшего совместимого аудиоформата ---
        allowed = compat.get(video_ext, {af["ext"] for af in audio_formats})
        compatible_audios = [
            (i, f) for i, f in enumerate(audio_formats)
            if f.get("ext", "").lower() in allowed
        ]
        if compatible_audios:
            # Сначала оригинал (если есть), потом без drc, затем по убыванию abr;
            # дубликаты itag ("-2") — после обычных id с теми же характеристиками
            compatible_audios.sort(key=lambda x: (
                _AUDIO_KIND_RANK.get(kinds.get(x[1].get("format_id")), 1),
                '-drc' in x[1].get("format_id", ""),  # сначала без drc
                -(x[1].get("abr") or 0),              # потом по убыванию abr
                _is_duplicate_id(x[1].get("format_id"))
            ))
            default_audio = compatible_audios[0][0]
        else:
            default_audio = len(audio_formats) - 1

        while True:
            if auto_mode:
                a_choice = default_audio
            else:
                a_choice = input(
                    Fore.CYAN + f"Выберите аудио (Enter = {default_audio}): "
                    + Style.RESET_ALL
                ).strip()
                a_choice = (int(a_choice) if a_choice.isdigit()
                            and 0 <= int(a_choice) < len(audio_formats)
                            else default_audio)

            audio_fmt = audio_formats[a_choice]
            audio_ext = audio_fmt.get("ext", "").lower()

            if audio_ext in allowed:
                break

            print(
                Fore.RED + f"Несовместимо: видео {video_ext} ≠ аудио {audio_ext}."
                " Выберите другой формат." + Style.RESET_ALL
            )

        log_debug(
            f"Выбран аудио: id={audio_fmt['format_id']}, "
            f"ext={audio_ext}, acodec={audio_fmt.get('acodec','')}"
        )

    # --------------------------------------------------------
    # 4. Возвращаем выбор
    # --------------------------------------------------------
    return (
        video_fmt["format_id"],
        audio_fmt["format_id"] if audio_fmt else None,
        video_fmt["ext"],
        video_fmt["ext"],
        audio_fmt.get("ext", "") if audio_fmt else "",
        video_fmt.get("vcodec", ""),
        audio_fmt.get("acodec", "") if audio_fmt else ""
    )

def find_by_format_id(formats, fmt_id, is_video=True):
    """
    Ищет формат по format_id среди доступных.
    Поддержка: Windows, MacOS, Linux.
    """
    for f in formats:
        if f.get('format_id') == fmt_id:
            if is_video and f.get('vcodec') != 'none':
                return f
            if not is_video and f.get('acodec') != 'none' and f.get('vcodec') == 'none':
                return f
    return None

def get_compatible_exts(ext):
    """
    Возвращает совместимые расширения для контейнера.
    Поддержка: Windows, MacOS, Linux.
    """
    compat = {
        'mp4':  {'mp4', 'm4a'},
        'm4a':  {'mp4', 'm4a'},
        'webm': {'webm'},
        'mkv':  {'mp4', 'm4a', 'webm'},
        'avi':  {'avi', 'mp3', 'aac'},
    }
    return compat.get(ext, {ext})

def find_best_video(formats, ref_ext):
    """
    Ищет лучший видеоформат по расширению.
    Поддержка: Windows, MacOS, Linux.
    """
    # Сначала ищем лучший mp4
    mp4_candidates = [f for f in formats if f.get('vcodec') != 'none' and f.get('ext', '').lower() == 'mp4']
    if mp4_candidates:
        return max(mp4_candidates, key=lambda f: (f.get('height') or 0, f.get('tbr') or 0))
    # Потом ищем совместимые с ref_ext
    compatible_exts = get_compatible_exts(ref_ext)
    candidates = [f for f in formats if f.get('vcodec') != 'none' and f.get('ext') in compatible_exts]
    if candidates:
        return max(candidates, key=lambda f: (f.get('height') or 0, f.get('tbr') or 0))
    candidates = [f for f in formats if f.get('vcodec') != 'none']
    if candidates:
        return max(candidates, key=lambda f: (f.get('height') or 0, f.get('tbr') or 0))
    return None

def find_best_audio(formats, ref_ext):
    """
    Ищет лучший аудиоформат по расширению.
    При наличии оригинальной дорожки предпочитает её переводам.
    Поддержка: Windows, MacOS, Linux.
    """
    audio_pool = [f for f in formats if f.get('acodec') != 'none' and f.get('vcodec') == 'none']
    kinds = classify_audio_tracks(audio_pool)

    def pick_best(candidates):
        if not candidates:
            return None
        originals = [f for f in candidates if kinds.get(f.get("format_id")) == "orig"]
        return max(originals or candidates, key=lambda f: (f.get('abr') or 0))

    compatible_exts = get_compatible_exts(ref_ext)
    candidates = [f for f in audio_pool if f.get('ext') in compatible_exts]
    if candidates:
        return pick_best(candidates)
    return pick_best(audio_pool)


def build_fallback_chain(video_fmt, audio_fmt=None, all_formats=None):
    """
    Строит строку --format с запасными вариантами для выбранной пары
    (или одного) форматов из словарей info['formats'] меню.

    Зачем: при скачивании yt-dlp извлекает информацию ЗАНОВО, и состав
    format_id меняется. Дубликаты itag («140-2», «140-drc»…) зависят от
    клиентов, ответивших на конкретный запрос: в меню аудио может не быть
    обычного «140» вовсе, а при скачивании не быть «140-2» — цепочка
    «140-2/140» не покрывает такой сдвиг (журнал 2026-12-21 22:27: видео 1
    «135+140-2/135+140» и видео 3 «137+140-2/137+140» упали с «Requested
    format is not available», видео 2 с обычным «140» скачался).

    Цепочка для пары видео+аудио (первая сработавшая альтернатива побеждает):
      1. точная пара «V+A»;
      2. «V+» варианты того же itag и того же языка (без переводов, ≤4);
      3. «V+» обычный базовый itag, если его нет в меню (для оригинала);
      4. «V+» универсальные селекторы аудио с фильтрами контейнера и языка:
         ba[ext=…][language^=…] → ba[language^=…] → ba[ext=…] → ba;
      5. запасные видео-селекторы с той же аудио-логикой:
         bv[height<=H][vcodec^=семейство] → bv[height<=H];
      6. сеть-спасатель: b[height<=H] → b.
    Порядок фильтров аудио: язык важнее контейнера после комбинированного
    фильтра — лучше правильная дорожка в другом контейнере, чем перевод.
    Поддержка: Windows, MacOS, Linux.
    """
    all_formats = list(all_formats or [])
    combos = []

    def add(x):
        if x and x not in combos:
            combos.append(x)

    v_id = str(video_fmt.get("format_id"))
    height = video_fmt.get("height")
    fam = _codec_family(video_fmt.get("vcodec"))
    h_filter = f"[height<={int(height)}]" if height else ""
    fam_filter = f"[vcodec^={fam}]" if fam else ""

    audio_alts, generic_audio = [], []
    if audio_fmt is not None:
        a_id = str(audio_fmt.get("format_id"))
        a_ext = str(audio_fmt.get("ext") or "").lower()
        a_lang = audio_fmt.get("language")
        audio_alts.append(a_id)
        # 1-2: варианты того же itag и языка (переводы не подмешиваются)
        for f in _same_base_variants(all_formats, audio_fmt)[:4]:
            fid = str(f.get("format_id"))
            if fid not in audio_alts:
                audio_alts.append(fid)
        # 3: обычный базовый itag — только если его нет в меню и выбран не
        # перевод/аудиоописание (язык обычного itag при повторном извлечении
        # неизвестен, для перевода рискованно)
        base = _itag_base(a_id)
        if base != a_id:
            base_known = any(str(f.get("format_id")) == base for f in all_formats)
            audio_pool = [f for f in all_formats
                          if f.get("vcodec") == "none" and f.get("acodec") != "none"]
            kind = classify_audio_tracks(audio_pool).get(a_id) if audio_pool else None
            if not base_known and kind in (None, "orig"):
                audio_alts.append(base)
        # 4: универсальные селекторы с фильтрами контейнера/языка
        if a_ext and a_lang:
            generic_audio.append(f"ba[ext={a_ext}][language^={a_lang}]")
        if a_lang:
            generic_audio.append(f"ba[language^={a_lang}]")
        if a_ext:
            generic_audio.append(f"ba[ext={a_ext}]")
        generic_audio.append("ba")

    if audio_fmt is not None:
        # 1-4: точное видео × все аудио-альтернативы
        for a in audio_alts:
            add(f"{v_id}+{a}")
        for g in generic_audio:
            add(f"{v_id}+{g}")
        # 5: видео тоже может сменить id — повторяем логику с bv-селекторами
        if h_filter:
            video_nets = [f"bv{h_filter}{fam_filter}"] if fam_filter else []
            video_nets.append(f"bv{h_filter}")
            for vnet in video_nets:
                add(f"{vnet}+{audio_alts[0]}")
                for g in generic_audio[:1] + ["ba"]:
                    add(f"{vnet}+{g}")
        # 6: сеть-спасатель
        add(f"b{h_filter}" if h_filter else "b")
        add("b")
    else:
        # одиночный поток: точный id → варианты того же itag → обычный itag → bv/b-сети
        video_alts = [v_id]
        for f in _same_base_variants(all_formats, video_fmt):
            fid = str(f.get("format_id"))
            if fid not in video_alts:
                video_alts.append(fid)
        base = _itag_base(v_id)
        if base != v_id and base not in video_alts \
                and not any(str(f.get("format_id")) == base for f in all_formats):
            video_alts.append(base)
        for v in video_alts:
            add(v)
        if h_filter:
            if fam_filter:
                add(f"bv{h_filter}{fam_filter}")
            add(f"bv{h_filter}")
        add(f"b{h_filter}" if h_filter else "b")
        add("b")

    return "/".join(combos)

# -*- coding: utf-8 -*-
# Константы и настройки (перенос без изменений)
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 35-60)



# --- Глобальные настройки и константы ---
DEBUG = 1  # Включение/выключение отладки
DEBUG_APPEND = 1 # 0 = перезаписывать лог, 1 = дописывать к существующему
DEBUG_FILE = 'debug.log' # Имя файла журнала отладки
InitialDir = "Video"  # Папка для автоматического выбора сохранения
LAST_DIR_FILE = 'last_dir.txt'  # Файл-памятка последней папки сохранения (для --terminal)

# --- Настройки вывода плейлистов ---
PAGE_SIZE = 20    # Количество видео на одной странице при выводе плейлиста
PAGE_TIMEOUT = 10 # Таймаут ожидания между страницами плейлиста

# --- Пути к cookie-файлам для разных платформ ---
COOKIES_FB = 'cookies_fb.txt'      # Facebook
COOKIES_YT = 'cookies_yt.txt'      # YouTube
COOKIES_VI = 'cookies_vi.txt'      # Vimeo
COOKIES_RT = 'cookies_rt.txt'      # Rutube
COOKIES_VK = 'cookies_vk.txt'      # VK
COOKIES_GOOGLE = "cookies_google.txt" # Google
COOKIES_TG = 'cookies_tg.txt'       # Telegram

MAX_RETRIES = 15  # Максимум попыток повторной загрузки при обрывах

CHECK_VER = 1  # Проверять версии зависимостей (1) или только наличие модулей (0)

# --- Настройки нормализации субтитров ---
MIN_DISPLAY_MS = 200           # Минимальная длительность блока субтитров, ms
INTER_CAPTION_GAP_MS = 0       # Межтитровый интервал, ms

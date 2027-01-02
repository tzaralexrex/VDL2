# -*- coding: utf-8 -*-
# Изменяемое общее состояние (доступ через state.X)
# Источник: vdl.py, бейзлайн коммит 5d487b5 (строки 26-90)

import platform

system = platform.system().lower()

# --- Глобальные переменные для хранения пользовательских настроек ---
USER_SELECTED_SUB_LANGS = []           # Языки субтитров для интеграции
USER_SELECTED_SUB_FORMAT = None        # Формат субтитров
USER_INTEGRATE_SUBS = False           # Интегрировать субтитры в итоговый файл
USER_KEEP_SUB_FILES = True             # Сохранять отдельные файлы субтитров
USER_INTEGRATE_CHAPTERS = False        # Интегрировать главы
USER_KEEP_CHAPTER_FILE = False         # Сохранять файл глав отдельно
USER_SELECTED_VIDEO_CODEC = None       # Выбранный видеокодек
USER_SELECTED_AUDIO_CODEC = None       # Выбранный аудиокодек
USER_SELECTED_OUTPUT_FORMAT = None     # Итоговый формат файла
USER_SELECTED_CHAPTER_FILENAME = None  # Имя файла глав
USER_SELECTED_OUTPUT_NAME = None       # Имя итогового файла
USER_SELECTED_OUTPUT_PATH = None       # Путь для сохранения
USER_SAVE_SOURCE_URL = None           # Сохранять исходную ссылку в «Комментарий» файла (None = ещё не спрошено)
USER_TERMINAL_MODE = False             # Все запросы в терминале (ключ -t/--terminal)
PS_REMOTING = False                    # Запуск внутри PS Remoting (WinRM): stdin для
                                       # нативных программ закрыт, интерактивный ввод
                                       # невозможен (репорт 2026-12-29, удалённый сервер)
USER_VERBOSE = False                   # Расширенный вывод (ключ --verbose, 1.4.0)
STDIN_DEAD = False                     # Ввод недоступен (EOF на input — WinRM без psutil,
                                       # перенаправленный ввод, исчерпавшийся пайп; 1.11.8):
                                       # вопросы не задаются, применяются ответы по
                                       # умолчанию — см. ui.ask()
SESSION_FAILED_DOWNLOAD = False       # В сеансе была фатальная ошибка скачивания (1.11.3):
                                       # main() вместо выхода вернёт к вводу ссылки — параметры
                                       # недокачанного видео уже в журнале докачки
COMPLETED_OUTPUTS = []                 # Папки успешно скачанных видео за сеанс (1.6.0:
                                        # по этому списку при выходе задаётся вопрос
                                        # об открытии папки - см. main._offer_open_outputs)

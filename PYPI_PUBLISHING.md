# Инструкция: публикация VDL на PyPI (дистрибутив rex.vdl)

Проект подготовлен к публикации: `pyproject.toml`, лицензия MIT, версия в
`vdllib/__init__.py` (`__version__ = '1.0.1'`), entry points `vdl` и `nys`,
зависимости объявлены, wheel собирается и проходит `twine check`. Ниже -
полный цикл выпуска: от сборки до загрузки в PyPI и выпуска обновлений.

Аккаунт: https://pypi.org/user/tzaralexrex/ (регистрация уже выполнена).

---

## 1. Одноразовая подготовка окружения

```bash
python -m pip install --upgrade build twine
```

`build` - сборка дистрибутивов, `twine` - проверка и загрузка (twine
загружает по HTTPS и не отправляет ничего лишнего, в отличие от прямой
`setup.py upload`).

## 2. API-токен (одноразово, настоятельно рекомендуется)

Загрузка по логину/паролю PyPI отключена - нужен токен.

1. Войдите на https://pypi.org под аккаунтом tzaralexrex.
2. Account settings -> API tokens -> «Add API token».
3. Scope: «Entire account» (для первого релиза; потом можно сузить до
   проекта rex.vdl - «Add token» уже из страницы проекта).
4. Скопируйте токен (начинается с `pypi-`) - он показывается один раз.

Сохраните токен в `~/.pypirc` (домашняя папка, НЕ в папку проекта):

```ini
[pypi]
username = __token__
password = pypi-XXXXXXXXXXXXXXXXXXXXX
```

Файл должен иметь права только для чтения (`chmod 600 ~/.pypirc` на
Linux/Mac; на Windows достаточно, что файл вне проекта и не в git).
`.pypirc` уже попадает в .gitignore-логику проекта - но убедитесь, что
не коммитите его никогда: в репозитории его быть не должно.

## 3. Предрелизная проверка на TestPyPI (рекомендуется)

TestPyPI - отдельный сервер (https://test.pypi.org), регистрация там
отдельная (можно тем же именем). Имя rex.vdl там свободно/занято
независимо от основного PyPI.

```bash
# сборка (см. шаг 4), затем загрузка на TestPyPI
twine upload --repository testpypi dist/*
```

Проверка установки из TestPyPI (в чистом venv, зависимости тянутся уже с
основного PyPI):

```bash
python -m venv venv-test && venv-test/Scripts/activate   # Windows
python -m venv venv-test && source venv-test/bin/activate  # Linux/Mac
pip install --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple rex.vdl
vdl --version        # должно напечатать: rex.vdl 1.0.1 - режим: pip-установка
nys                  # usage нормализатора
```

## 4. Сборка дистрибутивов

Из корня репозитория (рядом с pyproject.toml):

```bash
python -m build
```

Создаст `dist/rex_vdl-1.0.1.tar.gz` (sdist) и
`dist/rex_vdl-1.0.1-py3-none-any.whl` (wheel). Перед загрузкой:

```bash
twine check dist/*
```

Оба файла должны пройти проверку (PASSED). Загружайте ОБА файла (wheel +
sdist) - sdist нужен для установки на платформах без wheel и для
упаковщиков дистрибутивов.

Проверка содержимого wheel (vdl.py внутри быть НЕ должно - это маркер
legacy-режима, см. vdllib/modes.py):

```bash
python -m zipfile -l dist/rex_vdl-1.0.1-py3-none-any.whl
```

Внутри: `vdllib/...`, `nys.py`, метаданные `rex_vdl-1.0.1.dist-info/`.
Если vdl.py попал внутрь - pip-установка ошибочно определит себя как
legacy и включит автоустановку зависимостей.

## 5. Загрузка на PyPI

```bash
twine upload dist/*
```

(или с явным токеном, если нет .pypirc: `twine upload -u __token__ -p pypi-... dist/*`)

После загрузки страница https://pypi.org/project/rex.vdl/ появится через
1-2 минуты. Проверьте на странице: описание (рендерится README.md),
классификаторы, зависимости, ссылки на GitHub.

Проверка «как у пользователя»:

```bash
python -m venv venv-real && venv-real/Scripts/activate   # Windows
pip install rex.vdl
vdl --version
```

## 6. Выпуск обновлений (регламент)

1. Внесите изменения, прогоните регрессию (заглушки в scripts/ песочницы,
   все должны остаться зелёными).
2. Поднимите версию в `vdllib/__init__.py` (единственное место, pyproject
   читает её оттуда автоматически, дублировать не нужно):
   - патч (фикс без смены поведения): 1.0.0 -> 1.0.1;
   - минор (новая функциональность): 1.0.0 -> 1.1.0;
   - мажор (несовместимые изменения): 1.0.0 -> 2.0.0.
3. Обновите README.md, если изменилось пользовательское поведение.
4. `python -m build` (СТАРЫЕ файлы из dist/ удалите: `rm -rf dist/` на
   Linux/Mac или очистите папку на Windows - twine не даст загрузить файл
   с уже существующим именем, переименование «по кругу» версий запрещено).
5. `twine check dist/*` -> `twine upload dist/*`.
6. Закоммитьте и запушьте в GitHub с обычным длинным сообщением, упомянув
   новую версию.

Важно: версия на PyPI необратима - «перезалить» 1.0.0 нельзя, только
выпустить 1.0.1. Поэтому перед upload всегда twine check и тест в venv.

Пользователь обновляется командой `pip install -U rex.vdl`; yt-dlp
обновляется независимо (`pip install -U yt-dlp`) и чаще пакета - это
нормально: зависимость в pyproject не запинена.

## 7. Что делает сборка (для понимания)

- `pyproject.toml` (setuptools backend): имя rex.vdl, версия динамически из
  `vdllib.__version__`, зависимости (yt-dlp, browser_cookie3, colorama,
  psutil, ffmpeg-python, requests, packaging), entry points:
  `vdl = vdllib.main:main`, `nys = nys:main`;
- `py-modules = ["nys"]` - только nys.py; vdl.py сознательно не включается
  в wheel (см. выше), legacy-запуск возможен только из исходников;
- `MANIFEST.in` добавляет README/LICENSE/vdl.py/nys.py в sdist;
- лицензия MIT (файл LICENSE, автор tzaralexrex) - если хотите другое имя
  правообладателя, поправьте LICENSE и `authors` в pyproject.toml до
  первого релиза.

## 8. Типовые проблемы

- **«400 Client Error: File already exists»** - эта версия уже загружена.
  Поднимите версию и пересоберите.
- **«Invalid or non-existent authentication information»** - не заполнен
  .pypirc или забыт префикс `pypi-` у токена / забыт username `__token__`.
- **twine не видит dist** - сборка выполнялась не из корня репозитория.
- **На странице нет описания** - проверьте, что README.md в корне и в
  wheel попал (pyproject: `readme = "README.md"`).
- **Установщик тянет половину интернета** - это зависимости из pyproject
  (yt-dlp ~3 МБ, browser_cookie3, colorama, psutil, ffmpeg-python,
  requests, packaging). Это штатно и только в первый раз.

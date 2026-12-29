# Job Radar — персональный радар вакансий (Ташкент + удалёнка)

Асинхронный Python-бот (Python 3.12+), который:
- В реальном времени слушает Telegram-папку `jobs 21` через Telethon MTProto (**строго read-only**: никаких исходящих сообщений, реакций, пометок о прочтении или изменений с личного аккаунта).
- Каждые 15 минут опрашивает публичный `https://api.hh.ru/vacancies` (без авторизации, с `User-Agent`) по Ташкенту (`area=2759`) и удалёнке (`schedule=remote`) для опыта `noExperience` и `between1And3`. Если API возвращает `400`/`403`, автоматически переключается на HTML-парсинг `https://tashkent.hh.uz/search/vacancy` (`httpx` + `BeautifulSoup`).
- Фильтрует вакансии по `filters.yaml` с проверкой границ слов, учётом регистра `Go` в тексте описания, исключениями только по заголовку и проверкой требуемого опыта.
- Генерирует короткое персонализированное сопроводительное письмо (3–5 предложений на языке вакансии — RU или EN) через Gemini, OpenAI-совместимый API или умный шаблон, если ключ не задан.
- Отправляет карточки в личку через отдельного Telegram-бота (`aiogram 3`) с inline-кнопками:
  - `🚀 Откликнуться на hh` (только для `hh.uz` без `has_test` и при наличии `hh_state.json`, созданного через Playwright)
  - `🔄 Перегенерировать письмо`
  - `❌ Пропустить`
  - `🔗 Открыть`

## Структура проекта

```text
job_seeker/
├── .env.example          # Шаблон переменных окружения
├── .gitignore            # Игнорирует .env, *.session*, *.db, hh_state.json
├── filters.yaml          # Ключевые слова и стоп-слова (правится без кода)
├── profile.md            # Профиль кандидата для генератора писем
├── pyproject.toml        # Конфиг проекта и pytest
├── requirements.txt      # Зависимости
├── scripts/
│   ├── auth_tg.py        # Первый логин в Telethon и проверка папки jobs 21
│   └── login_hh.py       # Ручной вход на tashkent.hh.uz (Playwright) -> hh_state.json
├── src/
│   ├── config.py         # Валидация .env и пути (pydantic-settings)
│   ├── models.py         # Общие dataclass-модели и enum-статусы
│   ├── db.py             # SQLite (aiosqlite): таблица vacancies
│   ├── filters.py        # Фильтрация вакансий под стек и уровень
│   ├── cover_letter.py   # LLM-абстракция (Gemini / OpenAI) + шаблонный fallback
│   ├── pipeline.py       # Дедупликация -> фильтр -> письмо -> БД -> карточка
│   ├── bot.py            # Telegram-бот (aiogram 3), команды и callback-и
│   ├── main.py           # Точка входа с graceful shutdown
│   ├── appliers/
│   │   └── hh_playwright.py  # Опциональный автоотклик на hh.uz через Playwright
│   └── sources/
│       ├── tg_folder.py  # Read-only слушатель Telegram-папки
│       └── hh_poller.py  # Публичный api.hh.ru + HTML-фолбэк tashkent.hh.uz
└── tests/
    ├── test_filters.py   # Юнит-тесты фильтрации
    ├── test_db.py        # Юнит-тесты SQLite-слоя
    └── test_hh_poller.py # Юнит-тесты HTML-фолбэка hh.uz и кнопок Playwright
```

## Установка и запуск на macOS

### 1. Создание виртуального окружения

```bash
cd /Users/artempak/Desktop/job_seeker
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Настройка `.env`

```bash
cp .env.example .env
```

Заполните в `.env`:
- `BOT_TOKEN` — токен бота из `@BotFather`.
- `MY_CHAT_ID` — ваш Telegram user/chat ID (можно узнать через `@userinfobot` или отправив `/start` вашему боту, если поле пока пустое).
- `TG_API_ID` и `TG_API_HASH` — с https://my.telegram.org (`API development tools`).
- `HH_USER_AGENT` — укажите свой контакт, например `JobRadar/1.0 (personal-job-assistant; you@example.com)`.
- `GEMINI_API_KEY` (или `LLM_PROVIDER=openai` + `OPENAI_API_KEY`, либо `LLM_PROVIDER=none` для работы по шаблонам).

### 3. Первый вход в Telegram (read-only userbot)

```bash
python scripts/auth_tg.py
```

Скрипт запросит номер телефона, код подтверждения (и 2FA-пароль при наличии), создаст локальный файл `tg_userbot.session` (добавлен в `.gitignore`), выведет список всех папок Telegram и покажет каналы/чаты внутри папки `jobs 21`.

### 4. Вход на hh.uz для автоотклика через Playwright (опционально)

Официальный OAuth API hh.ru для соискателей закрыт с декабря 2025 года, поэтому автоотклик работает через Playwright по сохранённой сессии `hh_state.json`.

Если `hh_state.json` отсутствует — мониторинг и карточки `hh.uz` работают штатно, кнопка `🚀 Откликнуться на hh` просто скрыта (режим «скопировал письмо в 1 тап + открыл ссылку»).

1. Установите Chromium для Playwright:

```bash
playwright install chromium
```

2. Запустите ручной вход:

```bash
python scripts/login_hh.py
```

Откроется окно браузера (`headless=False`) на `https://tashkent.hh.uz/account/login`. Войдите вручную, вернитесь в терминал и нажмите `Enter` — скрипт сохранит состояние в `hh_state.json` (добавлен в `.gitignore`) и выведет названия ваших резюме.

3. При желании укажите название резюме в `.env`:

```env
HH_RESUME_TITLE=Java Backend разработчик
```

При нажатии `🚀 Откликнуться на hh` бот откроет вакансию, выберет резюме по `HH_RESUME_TITLE`, вставит сопроводительное и отправит отклик. Если hh.uz покажет вопросы теста или капчу, отклик автоматически отменяется и бот присылает уведомление в чат.

### 5. Запуск бота

```bash
python -m src.main
```

Остановка выполняется безопасно по `Ctrl+C` (корректно завершаются `aiogram`, `Telethon`, `httpx` и `aiosqlite`).

## Команды Telegram-бота

- `/start`, `/help` — проверка работы и ваш `chat_id`.
- `/status` — количество отслеживаемых каналов в папке, время последнего опроса `hh.uz`, статус автоотклика, активный LLM-провайдер и статистика по вакансиям (`new`, `applied`, `skipped`, `tg`, `hh`).
- `/sync_folder` — перечитать состав папки `jobs 21` без перезапуска бота.

## Настройка фильтров и профиля

- Ключевые слова и стоп-слова: [filters.yaml](filters.yaml) (поддерживаются `include`, `case_sensitive_in_body`, `exclude_title`, `exclude_body`, `allowed_hh_experience`, `max_required_years`).
- Ваш опыт и стек для писем: [profile.md](profile.md).

## Гарантия read-only для личного аккаунта

Модуль [src/sources/tg_folder.py](src/sources/tg_folder.py) использует Telethon **исключительно для чтения**:
- `GetDialogFiltersRequest` — чтение списка папок;
- `get_entity` — получение названия и `@username` каналов/чатов;
- `events.NewMessage(incoming=True)` — получение входящих сообщений.

В коде нет вызовов отправки сообщений, реакций, пометок прочитанного, удаления, редактирования или вступления в чаты.

## Тестирование

```bash
pytest -v
```
# Job-Hunter

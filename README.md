# Job Hunter

A single-user Python 3.12+ job assistant for Java and Go backend roles. Import authorized job alerts, rank vacancies against a reviewed profile, draft English or Russian letters, and track applications in private Telegram chat. Scores estimate alignment. **All platform applications are manual.** The browser clicker has been retired.

## HeadHunter и LinkedIn

[Подключение HH, LinkedIn через iCloud или Apple Mail и фоновый запуск на Mac](docs/CONNECT_RU.md). Создай папку JobHunter в iCloud Mail, настрой доставку LinkedIn Jobs в эту папку и выполни `uv run --locked python -m scripts.connect_sources --icloud`. Используй отдельный пароль приложения Apple. Хостинг не подключается автоматически.

## Azure for Students

[Запуск из терминала на Mac, контроль кредита и восстановление](docs/AZURE.md). Начни с `uv run --locked python -m scripts.azure_deploy --plan` после входа в Azure CLI. Только `--deploy` создаёт ресурсы. Постоянная работа может расходовать студенческий кредит.

## Local development

Install [uv](https://docs.astral.sh/uv/) and use SQLite 3.38 or newer with JSON support. Run from the checkout on macOS or Linux.

```sh
uv sync --locked --python 3.12
uv run --locked pytest -q
uv run --locked bash scripts/smoke.sh
test -e .env || (umask 077 && cp .env.example .env)
uv run --locked python -m src.main
```

Stop with Ctrl+C. Use `uv run --locked python -m src.health` in another terminal. The default worker runs without credentials and with every live integration off. Test import and restart with the smoke script. To process your own mail, set ALERT_DIR to an absolute directory of authorized .eml files and restart. Review profile.md, filters.yaml, CANDIDATE_COUNTRIES and CANDIDATE_CITIES first. For technical claims use a dedicated ## Skills or ## Технический стек section containing verified skills only. Keep personal changes in an ignored profile.private.md and set PROFILE_PATH.

## Как пользоваться ботом

Укажи BOT_TOKEN и MY_CHAT_ID в локальном .env. Начни личный чат с /start или /menu. Приложение в режиме assist присылает подходящие вакансии. Работодателю пишешь только ты. Если раньше включал паузу, отправь /resume. Менять DRY_RUN или подключать автоматические отклики не нужно.

- /today показывает подходящие вакансии, добавленные сегодня. /vacancies открывает ленту. Нажимай на заголовки и листай кнопками. В /search доступны быстрые фильтры. Пример поиска по названию или компании — `/search Java`.
- Открой карточку кнопкой или командой `/card 12`. В разделе «Для отклика» ищи Telegram, email или телефон из объявления. Нажатие на @имя открывает профиль или чат. Сверь получателя с оригиналом перед отправкой резюме. В «Описании» над исходным текстом есть прямые ссылки на пост Telegram, HH и LinkedIn, если они известны. Для закрытого канала потребуется доступ.
- Нажми «📋 Получить письмо» и вставь текст в поле отклика. В чате не появится новое сообщение. Новые письма помещаются в одну кнопку. Если для старого или своего письма есть несколько кнопок, **вставляй каждую часть сразу**. Следующее нажатие заменит буфер. Команда `/letter 12` по явному запросу покажет полный текст в чате.
- Можно запросить другой вариант или заменить письмо целиком командой `/edit 12 1 Новый текст`, где 1 — номер версии. Копируй из сообщения об обновлении или свежей карточки `/card 12`. Ранее полученные кнопки копируют свою версию. На старой карточке с прежней кнопкой бот попробует обновить клавиатуру при первом нажатии. Тогда нажми ещё раз для копирования.
- После самостоятельной отправки нажми «Я откликнулся» и подтверди запись или отправь `/track 12 submitted`. Дальше можно отмечать viewed, interview, rejected, offer или withdrawn. Для UNKNOWN сначала проверь сайт. Только при подтверждённой неотправке используй `/track 12 not_sent`.
- /saved открывает избранное, /applications — черновики и отклики, /history 12 — историю, /stats — статистику, /export — CSV. Команда /channels показывает последнюю проверку каждого канала и ошибки чтения. Команды /sources, /settings, /status и /sync_folder помогают проверить подключения. /pause приостанавливает рекомендации при работающем сборе.
- Текущий порог — 60 баллов. В подбор не входят распознанные объявления соискателей, подборки и вакансии с обязательным переездом. Для поиска с переездом задай ALLOW_RELOCATION=true. Старые ожидающие рекомендации проходят повторную оценку один раз. Существующие письма и отправленные сообщения не переписываются.
- Для узбекских сообщений бот запрашивает перевод у Telegram. В карточке виден отрывок, полный текст открывается кнопкой «Перевод» или командой `/translate 12`. Для вакансий HH и LinkedIn и запасного перевода Telegram можно включить передачу текста модели. Прочитай [условия подключения](docs/INTEGRATIONS.md) перед включением.

See [integrations](docs/INTEGRATIONS.md), [deployment](docs/DEPLOYMENT.md), [security](docs/SECURITY.md), [architecture](docs/ARCHITECTURE.md), [recovery](docs/RUNBOOK.md) and [release evidence](docs/RELEASE_READINESS.md).

## Локальная доска вакансий

В каталоге проекта запустите `uv run --locked python -m scripts.board job_radar.db ~/vacancies.html` с путём к своей рабочей базе. Откройте файл в браузере. Это приватный снимок последних 300 вакансий с поиском, сортировкой и фильтрами. Лимит задаётся через `--limit` от 1 до 1000. Оценка отражает совпадение с профилем. Чтобы увидеть подробности, скопируйте команду /card из строки и отправьте её своему боту в личном чате.

Экспорт работает без сервера, не меняет базу и не отправляет отклики. Для обновления выберите новое имя файла. Не публикуйте снимок и не добавляйте его в Git. В нём остаются названия вакансий, компаний, статусы и навыки.

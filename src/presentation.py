"""Russian Telegram interface. Only validated source URLs become buttons."""

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from aiogram.types import (
    CopyTextButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiogram.types import InlineKeyboardButton as Button

from src.contacts import contacts
from src.cover_letter import COPY_LIMIT
from src.matching import canonical
from src.models import RawVacancy

SOURCES = {
    "tg": "Telegram",
    "hh": "HeadHunter",
    "linkedin": "LinkedIn",
    "linkedin_eml": "LinkedIn (.eml)",
    "bot": "Бот",
    "digest": "Сводка",
    "worker": "Обработка",
}
STAGES = {
    "PENDING_APPROVAL": "Письмо готово",
    "APPROVED": "Письмо проверено",
    "SUBMITTED": "Отклик отправлен",
    "REQUIRES_MANUAL_ACTION": "Проверь отклик на сайте",
    "UNKNOWN": "Статус отправки неизвестен",
    "ALREADY_APPLIED": "Уже откликался",
    "SUBMITTING": "Проверяется отправка",
    "FAILED": "Ошибка",
    "CANCELLED": "Закрыто",
    "viewed": "Просмотр",
    "interview": "Собеседование",
    "rejected": "Отказ",
    "offer": "Оффер",
    "withdrawn": "Отозван",
    "saved": "Сохранено",
    "skipped": "Пропущено",
    "DISCOVERED": "Найдена",
}
WARNINGS = {
    "Check availability": "проверь актуальность",
    "Screening required": "есть отборочное задание",
    "Invalid publication date": "проверь дату",
    "Publication date unknown": "дата неизвестна",
    "Future publication date": "дата в будущем",
    "Profile missing. Review manually": "профиль не найден",
    "no_include_keywords": "нет целевых технологий",
    "missing_dev_title_indicator": "нет признаков разработки",
    "closed": "вакансия закрыта",
    "expired": "срок истёк",
    "level excluded": "уровень не подходит",
    "location excluded": "регион не подходит",
}
COMMANDS = {
    "menu": "Главное меню",
    "today": "Свежие вакансии за сегодня",
    "vacancies": "Подходящие вакансии",
    "search": "Поиск по должности или компании",
    "saved": "Сохранённые вакансии",
    "applications": "Мои отклики и черновики",
    "card": "Вакансия по номеру",
    "letter": "Письмо отдельным сообщением",
    "translate": "Перевод вакансии на русский",
    "edit": "Изменить текст письма",
    "track": "Отметить результат отклика",
    "history": "История вакансии",
    "stats": "Статистика",
    "status": "Состояние бота",
    "sources": "Источники",
    "settings": "Мои настройки",
    "channels": "Проверка каждого канала",
    "sync_folder": "Обновить список каналов",
    "pause": "Приостановить рекомендации",
    "resume": "Продолжить рекомендации",
    "export": "Выгрузить историю в CSV",
    "help": "Как пользоваться ботом",
}
MENU = {
    "💼 Вакансии": "/vacancies",
    "☀️ Сегодня": "/today",
    "⭐ Сохранённые": "/saved",
    "📬 Мои отклики": "/applications",
    "🔎 Поиск": "/search",
    "📊 Статистика": "/stats",
    "⚙️ Настройки": "/settings",
    "❓ Помощь": "/help",
}
WELCOME = """👋 Job Hunter

Присылаю подходящие вакансии и готовлю письмо. Открой оригинал, проверь условия и отправь отклик самостоятельно. Я не пишу работодателям.

Нажми «Я откликнулся» только после отправки. Открой /today или выбери раздел ниже."""
HELP = """💼 Поиск вакансий
/today — за сегодня
/vacancies — вся лента
/search Java — поиск по должности или компании
/card 12 — открыть карточку
/saved — избранное

✉️ Отклики
«Получить письмо» копирует текст без сообщения. Длинное письмо вставляй по частям. После правок копируй новую версию.
/letter 12 — показать весь текст в чате
/translate 12 — перевод на русский
/edit 12 1 Новый текст — заменить версию 1
/applications — отклики и черновики
/history 12 — история
/track 12 submitted — уже отправил вручную
Дальше укажи viewed, interview, rejected, offer или withdrawn. Для отмены — cancelled. Для неизвестного результата используй not_sent только после проверки на сайте.

⚙️ Управление
/status · /stats · /settings · /sources
/channels — проверка каждого канала
/sync_folder — обновить каналы
/pause · /resume — приостановить или вернуть рекомендации
/export — история в CSV
/menu — открыть меню"""


def main_menu() -> ReplyKeyboardMarkup:
    keys = [KeyboardButton(text=x) for x in MENU]
    return ReplyKeyboardMarkup(
        keyboard=[keys[i : i + 2] for i in range(0, len(keys), 2)],
        resize_keyboard=True,
        is_persistent=True,
    )


def clip(value: str | None, limit: int) -> str:
    clean = " ".join((value or "").split())
    return clean[: limit - 1].rstrip() + "…" if len(clean) > limit else clean


def local_time(value: str | None, zone: str) -> str:
    if value:
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                return stamp.astimezone(ZoneInfo(zone)).strftime("%d.%m.%Y · %H:%M")
        except (ValueError, OverflowError):
            pass
    return "дата неизвестна"


def reason(value: str) -> str:
    for prefix, label in {
        "excluded_title:": "исключение в заголовке",
        "excluded_experience:": "опыт вне диапазона",
        "excluded_body:": "исключение в описании",
        "experience_too_high:": "требуется больший опыт",
    }.items():
        if value.startswith(prefix):
            return f"{label} · {value.removeprefix(prefix)}"
    if value.startswith("Verify eligibility"):
        return "уточни доступность из своей страны"
    return WARNINGS.get(value, value)


def explanation(m: dict) -> str:
    labels = {
        "Stack": "Стек",
        "Level": "Уровень",
        "Location": "Локация",
        "Backend": "Бэкенд",
        "Skills": "Навыки",
    }
    lines = ["🎯 Совпадение с профилем, баллы"]
    lines.extend(
        f"{labels.get(k, k)} · {v}" for k, v in m.get("components", {}).items()
    )
    for key, label in [
        ("matched", "Совпали"),
        ("missing", "Нет в профиле"),
        ("missing_preferred", "Желательные"),
    ]:
        if m.get(key):
            lines.append(label + " · " + ", ".join(m[key]))
    lines.extend("⚠️ " + reason(x) for x in m.get("reject", []) + m.get("warnings", []))
    return "\n".join(lines)


def chunks(text: str, limit: int = 4000):
    """Conservatively count Telegram UTF-16 units, keeping all text."""
    start = units = 0
    for index, char in enumerate(text):
        size = 2 if ord(char) > 0xFFFF else 1
        if units + size > limit:
            yield text[start:index]
            start = index
            units = 0
        units += size
    if start < len(text):
        yield text[start:]


def letter_buttons(letter: str) -> list[list[Button]]:
    parts = list(chunks(letter, COPY_LIMIT))
    return [
        [
            Button(
                text="📋 Получить письмо"
                if len(parts) == 1
                else f"📋 Копировать часть {i}/{len(parts)}",
                copy_text=CopyTextButton(text=part),
            )
        ]
        for i, part in enumerate(parts, 1)
    ]


def source_buttons(urls) -> list[Button]:
    links: dict[str, str] = {}
    for url in urls:
        key = canonical(url)
        if key:
            name = (
                "Пост в Telegram"
                if key.startswith("https://t.me/")
                else "LinkedIn"
                if key.startswith("https://www.linkedin.com/")
                else "HH"
            )
            links.setdefault(
                name, url.partition("?")[0].partition("#")[0] if name == "HH" else key
            )
    return [Button(text="↗ " + name, url=link) for name, link in links.items()]


def description(raw: RawVacancy, urls) -> str:
    # Keep the original text plain even when a listing contains HTML-like tags.
    lines = [f"{button.text} · {button.url}" for button in source_buttons(urls)]
    recipients = contacts(raw)
    if recipients:
        lines.append("📨 Для отклика · " + " · ".join(recipients))
    body = raw.raw_text or raw.title or "Описание не указано"
    return "\n".join(lines) + "\n\n" + body if lines else body


def build_vacancy_keyboard(
    vacancy,
    can_auto_apply=False,
    revision=0,
    link=None,
    *,
    editable=True,
    urls=(),
    show_translation=False,
    letter="",
    can_track=False,
):
    rows = []
    buttons = source_buttons([vacancy.url, link, *urls])
    if buttons:
        rows.append(buttons)

    def action(name: str, label: str) -> Button:
        return Button(text=label, callback_data=f"{name}:{vacancy.id}:{revision}")

    description = [action("description", "📄 Описание")]
    if show_translation:
        description.append(action("translate", "🇷🇺 Перевод"))
    rows.append(description)
    if revision:
        if letter:
            rows.extend(letter_buttons(letter))
        if editable:
            rows.extend(
                [
                    [
                        action("regenerate", "🔄 Другое письмо"),
                        action("edit", "✏️ Изменить"),
                    ],
                    [action("save", "⭐ Сохранить"), action("skip", "Пропустить")],
                ]
            )
        more = [action("explain", "🎯 Разбор оценки")]
        if can_track:
            more.append(action("confirm", "✅ Я откликнулся"))
        rows.append(more)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def local_label(label: str) -> str:
    local = {
        "toshkent": "Ташкент",
        "tashkent": "Ташкент",
        "masofaviy": "удалённо",
        "масофавий": "удалённо",
        "remote": "удалённо",
        "office": "офис",
        "on-site": "офис",
        "ofis": "офис",
        "gibrid": "гибрид",
        "hybrid": "гибрид",
    }
    return local.get(label.casefold(), label)


def card(v, raw, m, row, zone: str, translation: str | None, linked: bool) -> str:
    def field(value, limit=65):
        return escape(clip(value, limit), quote=False)

    source = SOURCES.get(raw.source, raw.source)
    if raw.source_name:
        source += " · " + raw.source_name
    title = raw.title
    if (
        translation
        and title in raw.raw_text.splitlines()[:1]
        and len(translation.splitlines()[0]) < 110
    ):
        title = translation.splitlines()[0]
    lines = [f"💼 <b>{field(title, 105)}</b>  ·  #{v.id}"]
    if raw.company:
        lines.append("🏢 " + field(raw.company))
    location = raw.location or "город не указан"
    mode = raw.work_format or "формат не указан"
    lines.extend(
        [
            "📍 " + field(local_label(location)) + " · " + field(local_label(mode), 45),
            "💰 " + field(raw.salary or "зарплата не указана"),
            "🗓 " + local_time(raw.published, zone),
            "📢 " + field(source, 84),
        ]
    )
    recipients = contacts(raw)
    if recipients:
        routes = [
            f'<a href="https://t.me/{value[1:]}">{value}</a>'
            if value.startswith("@")
            else escape(value)
            for value in recipients
        ]
        lines.append("📨 <b>Для отклика</b> · " + " · ".join(routes))
    elif not linked:
        lines.append("Контакт и ссылка не найдены · см. описание")
    if m:
        category = {
            "Excellent": "Отличное",
            "Strong": "Хорошее",
            "Potential": "Возможное",
            "Low": "Низкое",
        }.get(m.get("category"), "")
        lines.append(f"\n🎯 <b>{m.get('score', 0)}/100</b> · {category} совпадение")
        for key, label in [("matched", "✅"), ("missing", "🔎 Нет в профиле ·")]:
            if m.get(key):
                lines.append(label + " " + field(", ".join(m[key]), 115))
        warnings = m.get("reject", []) + m.get("warnings", [])
        if warnings:
            lines.append("⚠️ " + field(" · ".join(map(reason, warnings)), 150))
    if row["error"] in {"changed_after_handoff", "identity_conflict"}:
        lines.append("⚠️ Условия изменились. Проверь историю.")
    if translation is not None:
        lines.append(
            "\n🇷🇺 <b>Перевод с узбекского</b>\n"
            + (
                field(translation, 320)
                if translation
                else "Сейчас недоступен. Повтори кнопкой «Перевод»."
            )
        )
    if row["content"]:
        kind = {"template": "шаблон", "owner": "твой текст"}.get(
            row["provider"], row["provider"]
        )
        lines.append(
            f"\n✉️ <b>Сопроводительное письмо</b> · {field(kind)} · v{row['revision']}"
        )
        lines.append("<blockquote>" + field(row["content"], 480) + "</blockquote>")
        if len(row["content"].encode("utf-16-le")) > COPY_LIMIT * 2:
            lines.append(
                "Вставляй части по очереди. Полный текст в чате — /letter " + str(v.id)
            )
    stage = row["stage"] or row["status"] or v.status
    lines.append("📌 " + field(STAGES.get(stage, "Просмотр")))
    return "\n".join(lines)
